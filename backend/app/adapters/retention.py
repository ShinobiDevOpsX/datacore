"""Partition lifecycle for retention (Phase 11a, D-086).

PostgreSQL: tables RANGE-partitioned on one date/timestamp column. A partition is eligible
when its whole range ends on or before the cutoff. ClickHouse: MergeTree partitions whose
parts record a date or time range (min/max_date, min/max_time); eligible when everything in
them is before the cutoff. Never the default partition, never the newest one, at most
MAX_PARTITIONS per change. Archive means DETACH: the data stays on the server.

Plans are recomputed for every change: only requested partitions that are still eligible
are touched, so a preview can't be replayed against a database that moved on."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.adapters.base import ProbeError, Target

MAX_PARTITIONS = 50
MAX_TABLES = 500
MAX_LIST = 2000
CREATE_MAX = 24
LOCK_TIMEOUT_MS = 5000
STATEMENT_MS = 120_000
TIME_TYPES = ("date", "timestamp without time zone", "timestamp with time zone")
INTERVALS = ("day", "week", "month")

# ---------------------------------------------------------------- shared


def parse_cutoff(value: str) -> date:
    try:
        cutoff = date.fromisoformat(value)
    except ValueError:
        raise ProbeError("The cutoff must be a date (YYYY-MM-DD).") from None
    if cutoff > datetime.now(UTC).date():
        raise ProbeError("The cutoff can't be in the future.")
    return cutoff


def _as_utc(v: date | datetime) -> datetime:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    return datetime(v.year, v.month, v.day, tzinfo=UTC)


def _before(upper: date | datetime, cutoff: date) -> bool:
    """True when a range ending (exclusively) at `upper` lies wholly before the cutoff."""
    return _as_utc(upper) <= _as_utc(cutoff)


def _iso(v: date | datetime | None) -> str | None:
    return None if v is None else v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()


# ---------------------------------------------------------------- PostgreSQL


@dataclass
class PgPartition:
    schema: str
    name: str
    bound: str
    lower: date | datetime | None
    upper: date | datetime | None  # None: MAXVALUE or not parseable
    upper_text: str | None
    is_default: bool
    rows: int
    bytes: int

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}"

    def public(self, eligible: bool = False, reason: str | None = None) -> dict[str, Any]:
        return {
            "name": self.qualified,
            "bound": self.bound,
            "from": _iso(self.lower),
            "to": _iso(self.upper),
            "is_default": self.is_default,
            "rows": self.rows,
            "bytes": self.bytes,
            "eligible": eligible,
            "reason": reason,
        }


_RANGE = re.compile(r"^FOR VALUES FROM \((.+)\) TO \((.+)\)$", re.DOTALL)


def _bound_value(text: str) -> tuple[date | datetime | None, str | None]:
    """One single-column bound: a quoted literal, or MINVALUE/MAXVALUE (None)."""
    text = text.strip()
    if text in ("MINVALUE", "MAXVALUE") or not (text.startswith("'") and text.endswith("'")):
        return None, None
    raw = text[1:-1]
    if "'" in raw:
        return None, None
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw), raw
        return datetime.fromisoformat(raw), raw
    except ValueError:
        return None, None


def _pg_tables(conn: Any) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname,
               pg_get_partkeydef(p.partrelid),
               p.partstrat::text, p.partnatts,
               a.attname, format_type(a.atttypid, a.atttypmod),
               (SELECT count(*) FROM pg_inherits i WHERE i.inhparent = c.oid),
               EXISTS (SELECT 1 FROM pg_inherits i JOIN pg_class d ON d.oid = i.inhrelid
                       WHERE i.inhparent = c.oid AND d.relpartbound IS NOT NULL
                       AND pg_get_expr(d.relpartbound, d.oid) = 'DEFAULT')
        FROM pg_partitioned_table p
        JOIN pg_class c ON c.oid = p.partrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attribute a ON a.attrelid = p.partrelid AND a.attnum = p.partattrs[0]
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND NOT c.relispartition
        ORDER BY 1, 2
        LIMIT %s
        """,
        (MAX_TABLES,),
    ).fetchall()
    out = []
    for schema, name, key, strat, natts, column, ctype, count, has_default in rows:
        supported = strat == "r" and natts == 1 and column is not None and ctype in TIME_TYPES
        out.append(
            {
                "schema": schema,
                "name": name,
                "key": key,
                "column": column,
                "column_type": ctype,
                "partitions": int(count),
                "has_default": bool(has_default),
                "supported": supported,
                "why_not": None
                if supported
                else "Only RANGE partitioning on one date or timestamp column is managed.",
            }
        )
    return out


def _pg_table(conn: Any, schema: str, name: str) -> dict[str, Any]:
    for t in _pg_tables(conn):
        if t["schema"] == schema and t["name"] == name:
            return t
    raise ProbeError("That partitioned table doesn't exist (or isn't partitioned).")


def _pg_partitions(conn: Any, schema: str, name: str) -> list[PgPartition]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, pg_get_expr(c.relpartbound, c.oid),
               greatest(c.reltuples, 0)::bigint, pg_total_relation_size(c.oid)
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE i.inhparent = (
            SELECT c2.oid FROM pg_class c2 JOIN pg_namespace n2 ON n2.oid = c2.relnamespace
            WHERE n2.nspname = %s AND c2.relname = %s)
        ORDER BY 2
        LIMIT %s
        """,
        (schema, name, MAX_LIST),
    ).fetchall()
    out = []
    for pschema, pname, bound, nrows, size in rows:
        bound = bound or ""
        lower = upper = upper_text = None
        m = _RANGE.match(bound)
        if m:
            lower, _ = _bound_value(m.group(1))
            upper, upper_text = _bound_value(m.group(2))
        out.append(
            PgPartition(
                pschema,
                pname,
                bound,
                lower,
                upper,
                upper_text,
                bound == "DEFAULT",
                int(nrows),
                int(size),
            )
        )
    return out


def _pg_assess(
    table: dict[str, Any], parts: list[PgPartition], cutoff: date | None
) -> list[dict[str, Any]]:
    """Each partition with whether it may be archived or dropped for this cutoff."""
    newest = max((p.upper for p in parts if p.upper is not None), key=_as_utc, default=None)
    out = []
    for p in parts:
        reason: str | None = None
        if not table["supported"]:
            reason = table["why_not"]
        elif p.is_default:
            reason = "The default partition is never touched."
        elif p.upper is None:
            reason = "Its range has no fixed end."
        elif newest is not None and p.upper == newest:
            reason = "The newest partition is never touched."
        elif cutoff is None:
            reason = "Choose a cutoff."
        elif not _before(p.upper, cutoff):
            reason = "Holds data on or after the cutoff."
        out.append(p.public(eligible=reason is None, reason=reason))
    return out


def _add(v: date | datetime, interval: str, n: int = 1) -> date | datetime:
    if interval == "day":
        return v + timedelta(days=n)
    if interval == "week":
        return v + timedelta(weeks=n)
    month = v.month - 1 + n
    year, month = v.year + month // 12, month % 12 + 1
    return v.replace(year=year, month=month, day=min(v.day, 28) if v.day > 28 else v.day)


def _pg_upcoming(
    table: dict[str, Any], parts: list[PgPartition], interval: str, count: int
) -> list[dict[str, Any]]:
    if not table["supported"]:
        raise ProbeError(table["why_not"])
    if interval not in INTERVALS:
        raise ProbeError("Interval must be day, week or month.")
    if not 1 <= count <= CREATE_MAX:
        raise ProbeError(f"Create between 1 and {CREATE_MAX} partitions at a time.")
    ranged = [p for p in parts if not p.is_default and p.bound.startswith("FOR VALUES FROM")]
    if not ranged:
        raise ProbeError("The table needs at least one range partition to continue from.")
    if any(p.upper is None for p in ranged):
        raise ProbeError("A partition already runs to MAXVALUE: there's nothing to add after it.")
    start = max((p.upper for p in ranged if p.upper is not None), key=_as_utc)
    out = []
    for i in range(count):
        lo, hi = _add(start, interval, i), _add(start, interval, i + 1)
        stamp = lo.strftime("%Y%m" if interval == "month" else "%Y%m%d")
        name = f"{table['name'][: 63 - len(stamp) - 2]}_p{stamp}"
        out.append(
            {"name": f"{table['schema']}.{name}", "from": _iso(lo), "to": _iso(hi), "_name": name}
        )
    return out


def _pg_connect(t: Target, database: str, app_name: str, read_only: bool) -> Any:
    from app.adapters import postgres_catalog

    return postgres_catalog.connect(
        t, database, read_only=read_only, statement_timeout_ms=STATEMENT_MS,
        application_name=app_name, row_factory=None,
    )  # fmt: skip


def pg_list(t: Target, database: str) -> dict[str, Any]:
    with _pg_connect(t, database, "datacore-retention", True) as conn:
        return {"tables": _pg_tables(conn)}


def pg_preview(
    t: Target, database: str, schema: str, name: str, cutoff: str | None
) -> dict[str, Any]:
    cut = parse_cutoff(cutoff) if cutoff else None
    with _pg_connect(t, database, "datacore-retention", True) as conn:
        table = _pg_table(conn, schema, name)
        parts = _pg_assess(table, _pg_partitions(conn, schema, name), cut)
    return {"table": table, "partitions": parts, "max_partitions": MAX_PARTITIONS}


def _check_request(assessed: list[dict[str, Any]], requested: list[str]) -> list[dict[str, Any]]:
    if not requested:
        raise ProbeError("Choose at least one partition.")
    if len(requested) > MAX_PARTITIONS:
        raise ProbeError(f"At most {MAX_PARTITIONS} partitions per change.")
    by_name = {p["name"]: p for p in assessed}
    chosen = []
    for r in dict.fromkeys(requested):
        p = by_name.get(r)
        if p is None:
            raise ProbeError(f"Partition {r} no longer exists.")
        if not p["eligible"]:
            raise ProbeError(f"Partition {r} can't be changed now: {p['reason']}")
        chosen.append(p)
    return chosen


def pg_apply(
    t: Target, database: str, schema: str, name: str, cutoff: str, action: str,
    partitions: list[str], app_name: str,
) -> dict[str, Any]:  # fmt: skip
    """Archives (DETACH) or drops the requested partitions, one transaction each; stops at
    the first failure. Returns per-partition results."""
    import psycopg
    from psycopg import sql

    from app.adapters.sql_workspace import _pg_error

    if action not in ("archive", "drop"):
        raise ProbeError("Action must be archive or drop.")
    cut = parse_cutoff(cutoff)
    results: list[dict[str, Any]] = []
    with _pg_connect(t, database, app_name, False) as conn:
        conn.autocommit = True
        conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT_MS)))
        table = _pg_table(conn, schema, name)
        chosen = _check_request(
            _pg_assess(table, _pg_partitions(conn, schema, name), cut), partitions
        )
        parent = sql.Identifier(schema, name)
        failed = False
        for p in chosen:
            if failed:
                results.append({"name": p["name"], "status": "not run", "error": None})
                continue
            pschema, pname = p["name"].split(".", 1)
            child = sql.Identifier(pschema, pname)
            stmt = (
                sql.SQL("ALTER TABLE {} DETACH PARTITION {}").format(parent, child)
                if action == "archive"
                else sql.SQL("DROP TABLE {}").format(child)
            )
            started = time.monotonic()
            try:
                conn.execute(stmt)
                status, error = "done", None
            except psycopg.Error as exc:
                failed = True
                status = "failed"
                error = (
                    "Waited too long for a lock: the table is busy."
                    if isinstance(exc, psycopg.errors.LockNotAvailable)
                    else _pg_error(exc)
                )
            results.append(
                {
                    "name": p["name"], "status": status, "error": error, "rows": p["rows"],
                    "bytes": p["bytes"], "ms": int((time.monotonic() - started) * 1000),
                }
            )  # fmt: skip
    return _summary(action, results)


def pg_create(
    t: Target, database: str, schema: str, name: str, interval: str, count: int,
    dry: bool, app_name: str,
) -> dict[str, Any]:  # fmt: skip
    """Creates the next `count` range partitions after the newest one (or only lists them)."""
    import psycopg
    from psycopg import sql

    from app.adapters.sql_workspace import _pg_error

    with _pg_connect(t, database, app_name, dry) as conn:
        conn.autocommit = True
        table = _pg_table(conn, schema, name)
        planned = _pg_upcoming(table, _pg_partitions(conn, schema, name), interval, count)
        if dry:
            return {"planned": [{k: v for k, v in p.items() if k != "_name"} for p in planned]}
        conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT_MS)))
        results = []
        failed = False
        for p in planned:
            if failed:
                results.append({"name": p["name"], "status": "not run", "error": None})
                continue
            try:
                conn.execute(
                    sql.SQL("CREATE TABLE {} PARTITION OF {} FOR VALUES FROM ({}) TO ({})").format(
                        sql.Identifier(schema, p["_name"]),
                        sql.Identifier(schema, name),
                        sql.Literal(p["from"]),
                        sql.Literal(p["to"]),
                    )
                )
                results.append(
                    {
                        "name": p["name"],
                        "status": "done",
                        "error": None,
                        "from": p["from"],
                        "to": p["to"],
                    }
                )
            except psycopg.Error as exc:
                failed = True
                results.append({"name": p["name"], "status": "failed", "error": _pg_error(exc)})
    return _summary("create", results)


def _summary(action: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    failed = next((r for r in results if r["status"] == "failed"), None)
    return {
        "action": action,
        "results": results,
        "done": sum(r["status"] == "done" for r in results),
        "error": failed["error"] if failed else None,
    }


# ---------------------------------------------------------------- ClickHouse

_PARTITION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_EPOCH_DATE = date(1970, 1, 1)


def _ch_client(t: Target, database: str, readonly: bool) -> Any:
    from app.adapters import clickhouse_catalog

    return clickhouse_catalog.connect(replace(t, database=database), readonly=readonly)


def ch_list(t: Target, database: str) -> dict[str, Any]:
    from app.adapters.clickhouse_catalog import table_ttl

    with _ch_client(t, database, True) as client:
        rows = client.query(
            "SELECT name, engine, partition_key, sorting_key, create_table_query,"
            " total_rows, total_bytes FROM system.tables"
            " WHERE database = {db:String} AND engine LIKE '%MergeTree%' AND NOT is_temporary"
            " ORDER BY name LIMIT 500",
            parameters={"db": database},
        ).result_rows
    return {
        "tables": [
            {
                "name": name,
                "engine": engine,
                "partition_key": pkey or None,
                "sorting_key": skey or None,
                "ttl": table_ttl(create),
                "rows": int(trows or 0),
                "bytes": int(tbytes or 0),
                "supported": bool(pkey),
                "why_not": None if pkey else "The table isn't partitioned.",
            }
            for name, engine, pkey, skey, create, trows, tbytes in rows
        ]
    }


def _ch_partitions(client: Any, database: str, table: str) -> list[dict[str, Any]]:
    rows = client.query(
        "SELECT partition_id, any(partition), min(min_date), max(max_date), min(min_time),"
        " max(max_time), sum(rows), sum(bytes_on_disk), count() FROM system.parts"
        " WHERE active AND database = {db:String} AND table = {t:String}"
        " GROUP BY partition_id ORDER BY partition_id LIMIT 2000",
        parameters={"db": database, "t": table},
    ).result_rows
    out = []
    for pid, partition, dmin, dmax, tmin, tmax, nrows, nbytes, nparts in rows:
        lower: date | datetime | None = None
        upper: date | datetime | None = None  # exclusive end of the data in the partition
        if dmax and dmax > _EPOCH_DATE:
            lower, upper = dmin, dmax + timedelta(days=1)
        elif tmax and tmax.replace(tzinfo=None) > datetime(1970, 1, 1, 0, 0, 1):
            lower, upper = tmin, tmax + timedelta(seconds=1)
        out.append(
            {
                "id": pid, "partition": str(partition), "lower": lower, "upper": upper,
                "rows": int(nrows), "bytes": int(nbytes), "parts": int(nparts),
            }
        )  # fmt: skip
    return out


def _ch_assess(parts: list[dict[str, Any]], cutoff: date | None) -> list[dict[str, Any]]:
    newest = max((p["upper"] for p in parts if p["upper"] is not None), key=_as_utc, default=None)
    out = []
    for p in parts:
        reason: str | None = None
        if p["upper"] is None:
            reason = "Its parts record no date or time range, so its age is unknown."
        elif newest is not None and p["upper"] == newest:
            reason = "The newest partition is never touched."
        elif cutoff is None:
            reason = "Choose a cutoff."
        elif not _before(p["upper"], cutoff):
            reason = "Holds data on or after the cutoff."
        out.append(
            {
                "name": p["id"], "partition": p["partition"], "from": _iso(p["lower"]),
                "to": _iso(p["upper"]), "rows": p["rows"], "bytes": p["bytes"],
                "parts": p["parts"], "eligible": reason is None, "reason": reason,
            }
        )  # fmt: skip
    return out


def _ch_table(client: Any, database: str, table: str) -> None:
    n = client.query(
        "SELECT count() FROM system.tables WHERE database = {db:String} AND name = {t:String}"
        " AND engine LIKE '%MergeTree%' AND partition_key != ''",
        parameters={"db": database, "t": table},
    ).result_rows[0][0]
    if not n:
        raise ProbeError("That partitioned MergeTree table doesn't exist.")


def ch_preview(t: Target, database: str, table: str, cutoff: str | None) -> dict[str, Any]:
    cut = parse_cutoff(cutoff) if cutoff else None
    with _ch_client(t, database, True) as client:
        _ch_table(client, database, table)
        parts = _ch_assess(_ch_partitions(client, database, table), cut)
    return {"partitions": parts, "max_partitions": MAX_PARTITIONS}


def ch_apply(
    t: Target, database: str, table: str, cutoff: str, action: str, partitions: list[str]
) -> dict[str, Any]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    from app.adapters.clickhouse_admin import quote_ident, quote_str
    from app.adapters.sql_workspace import _ch_error

    if action not in ("archive", "drop"):
        raise ProbeError("Action must be archive or drop.")
    cut = parse_cutoff(cutoff)
    results: list[dict[str, Any]] = []
    with _ch_client(t, database, False) as client:
        _ch_table(client, database, table)
        chosen = _check_request(
            _ch_assess(_ch_partitions(client, database, table), cut), partitions
        )
        verb = "DETACH" if action == "archive" else "DROP"
        failed = False
        for p in chosen:
            if failed:
                results.append({"name": p["name"], "status": "not run", "error": None})
                continue
            if not _PARTITION_ID.match(p["name"]):
                raise ProbeError("Unexpected partition id.")
            started = time.monotonic()
            try:
                client.command(
                    f"ALTER TABLE {quote_ident(database)}.{quote_ident(table)}"
                    f" {verb} PARTITION ID {quote_str(p['name'])}",
                    settings={"max_execution_time": 300},
                )
                status, error = "done", None
            except ClickHouseError as exc:
                failed, status, error = True, "failed", _ch_error(str(exc))
            results.append(
                {
                    "name": p["name"], "status": status, "error": error, "rows": p["rows"],
                    "bytes": p["bytes"], "ms": int((time.monotonic() - started) * 1000),
                }
            )  # fmt: skip
    return _summary(action, results)
