"""SQL workspace queries (Phase 8a, D-071): one read-only statement, bounded rows, time and
size. Results are returned to the caller and never stored.

Read-only is enforced in layers:
- PostgreSQL runs the statement in a READ ONLY transaction; ClickHouse with `readonly=2`
  (settings DataCore sets may change, `readonly` itself may not).
- A lexer-level guard allows only reading statement types, and on ClickHouse refuses a
  query's own SETTINGS/FORMAT/INTO OUTFILE (which could lift DataCore's limits) and table
  functions that reach outside the server (url, s3, remote, file, ...).
- The endpoint's login is still the real boundary: functions with side effects that the
  login may call (e.g. pg_cancel_backend) work in read-only transactions too."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv6Address
from typing import Any
from uuid import UUID

from app.adapters.base import ProbeError, Target, scrub

DEFAULT_ROWS = 1000
MAX_ROWS = 10000
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 300
CELL_LIMIT = 4096
RESULT_BYTES = 5 * 1024 * 1024  # whole result, roughly, as JSON

PG_STATEMENTS = frozenset({"SELECT", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN"})
CH_STATEMENTS = frozenset({"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "EXISTS"})
CH_FORBIDDEN_WORDS = frozenset({"SETTINGS", "FORMAT", "OUTFILE"})
# Table functions that read from outside the ClickHouse server, or run programs.
CH_EXTERNAL_FUNCTIONS = frozenset(
    {
        "url",
        "urlcluster",
        "s3",
        "s3cluster",
        "gcs",
        "oss",
        "cosn",
        "azureblobstorage",
        "azureblobstoragecluster",
        "hdfs",
        "hdfscluster",
        "remote",
        "remotesecure",
        "cluster",
        "clusterallreplicas",
        "mysql",
        "postgresql",
        "mongodb",
        "redis",
        "sqlite",
        "jdbc",
        "odbc",
        "file",
        "filecluster",
        "input",
        "executable",
        "deltalake",
        "deltalakecluster",
        "hudi",
        "hudicluster",
        "iceberg",
        "icebergs3",
        "icebergazure",
        "iceberghdfs",
        "icebergcluster",
        "icebergs3cluster",
        "ytsaurus",
        "arrowflight",
        "prometheusquery",
    }
)


@dataclass(frozen=True)
class Word:
    text: str  # upper-cased bare word
    next_char: str  # the next non-space character after it ("" at the end)


def words(sql: str, engine: str) -> list[Word]:
    """Bare words outside strings, quoted identifiers and comments. Raises ProbeError on an
    unterminated string or comment (the server would refuse it anyway)."""
    out: list[tuple[str, int]] = []
    i, n = 0, len(sql)
    pg = engine == "postgresql"
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
        elif sql.startswith("--", i) or (not pg and ch == "#"):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
        elif sql.startswith("/*", i):
            depth, i = 1, i + 2
            while depth and i < n:
                if pg and sql.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif sql.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise ProbeError("Unterminated comment.")
        elif ch in "'\"`":
            i = _skip_quoted(sql, i, ch, backslash=not pg or _pg_escape_string(sql, i))
        elif pg and ch == "$":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            if j < n and sql[j] == "$" and not sql[i + 1 : j][:1].isdigit():
                tag = sql[i : j + 1]
                end = sql.find(tag, j + 1)
                if end < 0:
                    raise ProbeError("Unterminated dollar-quoted string.")
                i = end + len(tag)
            else:
                i = j
        elif ch.isalpha() or ch == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            out.append((sql[i:j], j))
            i = j
        else:
            i += 1
    result = []
    for text, end in out:
        k = end
        while k < n and sql[k].isspace():
            k += 1
        result.append(Word(text.upper(), sql[k] if k < n else ""))
    return result


def _pg_escape_string(sql: str, i: int) -> bool:
    return sql[i] == "'" and i > 0 and sql[i - 1] in "eE" and (i < 2 or not sql[i - 2].isalnum())


def _skip_quoted(sql: str, i: int, quote: str, *, backslash: bool) -> int:
    j, n = i + 1, len(sql)
    while j < n:
        c = sql[j]
        if backslash and c == "\\":
            j += 2
            continue
        if c == quote:
            if j + 1 < n and sql[j + 1] == quote:  # doubled quote
                j += 2
                continue
            return j + 1
        j += 1
    raise ProbeError("Unterminated quoted string or identifier.")


def check_query(sql: str, engine: str) -> str:
    """The statement type, if DataCore may run this query read-only; ProbeError otherwise."""
    ws = words(sql, engine)
    if not ws:
        raise ProbeError("The query is empty.")
    kind = ws[0].text
    allowed = PG_STATEMENTS if engine == "postgresql" else CH_STATEMENTS
    if kind not in allowed:
        raise ProbeError(
            f"Only reading queries can run here ({', '.join(sorted(allowed))}); {kind} can't."
        )
    if engine == "clickhouse":
        for w in ws:
            if w.text in CH_FORBIDDEN_WORDS:
                raise ProbeError(
                    f"{w.text} isn't allowed in the SQL workspace: DataCore sets the limits and"
                    " output format itself. Quote a column with that name."
                )
            if w.next_char == "(" and w.text.lower() in CH_EXTERNAL_FUNCTIONS:
                raise ProbeError(
                    f"The {w.text.lower()}() table function reaches outside the server and"
                    " isn't allowed in the SQL workspace."
                )
    return kind


# ---------------------------------------------------------------- results


def cell(v: Any) -> Any:
    """A JSON-safe value, at most CELL_LIMIT characters."""
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else str(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, timedelta):
        return str(v)
    if isinstance(v, (Decimal, UUID, IPv4Address, IPv6Address)):
        s = str(v)
    elif isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        try:
            s = b.decode()
        except UnicodeDecodeError:
            s = "base64:" + base64.b64encode(b[:CELL_LIMIT]).decode()
    elif isinstance(v, str):
        s = v
    else:
        try:
            s = json.dumps(v, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            s = str(v)
    return s if len(s) <= CELL_LIMIT else s[:CELL_LIMIT] + "…"


@dataclass
class Collected:
    rows: list[list[Any]]
    truncated: bool
    reason: str | None


def collect(it: Iterator[Any], limit: int) -> Collected:
    rows: list[list[Any]] = []
    size = 0
    for raw in it:
        if len(rows) >= limit:
            return Collected(rows, True, f"Showing the first {limit} rows.")
        row = [cell(v) for v in raw]
        size += len(json.dumps(row, ensure_ascii=False, default=str))
        if size > RESULT_BYTES:
            return Collected(rows, True, f"Showing the first {len(rows)} rows (about 5 MB).")
        rows.append(row)
    return Collected(rows, False, None)


# ---------------------------------------------------------------- engines


def app_name(job_id: UUID) -> str:
    return f"datacore-sql-{job_id.hex}"


def run(
    t: Target,
    engine: str,
    sql: str,
    *,
    job_id: UUID,
    database: str | None,
    row_limit: int,
    timeout: int,
) -> dict[str, Any]:
    check_query(sql, engine)
    started = time.monotonic()
    if engine == "postgresql":
        columns, got = _run_pg(t, sql, job_id, database, row_limit, timeout)
    else:
        columns, got = _run_ch(t, sql, job_id, database, row_limit, timeout)
    return {
        "columns": columns,
        "rows": got.rows,
        "row_count": len(got.rows),
        "truncated": got.truncated,
        "truncated_reason": got.reason,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


def _run_pg(
    t: Target, sql: str, job_id: UUID, database: str | None, limit: int, timeout: int
) -> tuple[list[dict[str, str]], Collected]:
    import psycopg

    from app.adapters.postgres_catalog import connect

    with connect(
        t,
        database,
        read_only=True,
        statement_timeout_ms=timeout * 1000,
        application_name=app_name(job_id),
        row_factory=None,
    ) as conn:
        try:
            cur = conn.cursor()
            stream = cur.stream(sql)  # extended protocol: one statement only
            first = next(stream, None)
            desc = cur.description or []
            types = conn.adapters.types
            columns = [{"name": d.name, "type": _pg_type(types, d.type_code)} for d in desc]

            def rows() -> Iterator[Any]:
                if first is not None:
                    yield first
                yield from stream

            got = collect(rows(), limit)
            if got.truncated:
                conn.cancel_safe(timeout=2)  # stop the server sending the rest
            return columns, got
        except psycopg.errors.QueryCanceled as exc:
            msg = str(exc).lower()
            if "statement timeout" in msg:
                raise ProbeError(
                    f"The query ran longer than {timeout} s and was stopped."
                ) from None
            raise ProbeError("The query was cancelled.") from None
        except psycopg.Error as exc:
            raise ProbeError(scrub(_pg_error(exc), t.password)) from None


def _pg_type(types: Any, oid: int) -> str:
    info = types.get(oid)
    return str(info.name) if info is not None else str(oid)


def _pg_error(exc: Any) -> str:
    diag = getattr(exc, "diag", None)
    msg = (getattr(diag, "message_primary", None) or str(exc)).strip()
    pos = getattr(diag, "statement_position", None)
    return f"PostgreSQL: {msg}" + (f" (at character {pos})" if pos else "")


def _run_ch(
    t: Target, sql: str, job_id: UUID, database: str | None, limit: int, timeout: int
) -> tuple[list[dict[str, str]], Collected]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    from app.adapters.clickhouse_catalog import connect

    settings = {
        "readonly": 2,
        "max_execution_time": timeout,
        "max_result_rows": limit + 1,
        "result_overflow_mode": "break",
        "max_result_bytes": RESULT_BYTES * 4,
        "query_id": str(job_id),  # how a cancel finds it
    }
    target = t if database is None else _with_db(t, database)
    with connect(target, send_receive_timeout=timeout + 10) as client:
        try:
            with client.query_rows_stream(sql, settings=settings) as s:
                columns = [
                    {"name": n, "type": getattr(ty, "name", str(ty))}
                    for n, ty in zip(s.source.column_names, s.source.column_types, strict=False)
                ]
                got = collect(iter(s), limit)
            return columns, got
        except ClickHouseError as exc:
            msg = str(exc)
            if "QUERY_WAS_CANCELLED" in msg or "Code: 394" in msg:
                raise ProbeError("The query was cancelled.") from None
            if "TIMEOUT_EXCEEDED" in msg or "Code: 159" in msg:
                raise ProbeError(
                    f"The query ran longer than {timeout} s and was stopped."
                ) from None
            raise ProbeError(scrub(_ch_error(msg), t.password)) from None
        except OSError:
            _ch_kill(target, job_id)
            raise ProbeError(f"The query ran longer than {timeout} s and was stopped.") from None


def _with_db(t: Target, database: str) -> Target:
    from dataclasses import replace

    return replace(t, database=database)


def _ch_error(msg: str) -> str:
    # "Received ClickHouse exception, code: 62, server response: Code: 62. DB::Exception: ..."
    i = msg.find("DB::Exception:")
    core = msg[i + len("DB::Exception:") :] if i >= 0 else msg
    j = core.find(" (version ")
    core = core[:j] if j >= 0 else core
    return "ClickHouse: " + core.strip().split("\n")[0][:1000]


def _ch_kill(t: Target, job_id: UUID) -> None:
    import contextlib

    from app.adapters.clickhouse_catalog import connect

    with contextlib.suppress(Exception), connect(t) as client:
        client.command(
            "KILL QUERY WHERE query_id = {q:String} ASYNC", parameters={"q": str(job_id)}
        )


def cancel(t: Target, engine: str, job_id: UUID, database: str | None) -> bool:
    """Cancels the query this job started, with the same login. True if one was found."""
    if engine == "postgresql":
        from app.adapters import postgres_catalog

        with postgres_catalog.connect(t, database, read_only=True) as conn:
            row = conn.execute(
                "SELECT count(*) FILTER (WHERE pg_cancel_backend(pid)) AS n FROM pg_stat_activity"
                " WHERE application_name = %s AND usename = current_user",
                (app_name(job_id),),
            ).fetchone()
            return bool(row and row["n"])
    from app.adapters import clickhouse_catalog

    with clickhouse_catalog.connect(t) as client:
        res = client.query(
            "KILL QUERY WHERE query_id = {q:String} SYNC", parameters={"q": str(job_id)}
        )
        return bool(res.result_rows)


# ---------------------------------------------------------------- writes (Phase 8b)

# Never through the workspace: transaction control (each run is its own transaction),
# server-side file/program access, and privilege changes (those go through the audited
# user/role screens of each engine).
PG_WRITE_REFUSED = frozenset(
    {
        "BEGIN",
        "START",
        "COMMIT",
        "END",
        "ROLLBACK",
        "ABORT",
        "SAVEPOINT",
        "RELEASE",
        "PREPARE",
        "COPY",
        "GRANT",
        "REVOKE",
        "LISTEN",
        "NOTIFY",
        "UNLISTEN",
        "LOAD",
        "SET",
        "RESET",
        "DISCARD",
    }
)
CH_WRITE_REFUSED = frozenset(
    {"GRANT", "REVOKE", "SYSTEM", "KILL", "SET", "USE", "BEGIN", "COMMIT", "ROLLBACK"}
)
# Second word of CREATE/ALTER/DROP that names a privilege object.
PRIVILEGE_OBJECTS = frozenset({"USER", "ROLE", "GROUP", "QUOTA", "POLICY", "PROFILE", "SETTINGS"})


@dataclass(frozen=True)
class WritePlan:
    statement: str  # e.g. "UPDATE", "ALTER TABLE"
    destructive: bool
    reasons: tuple[str, ...]


def check_write(sql: str, engine: str) -> WritePlan:
    """What a write statement does, if the workspace may run it; ProbeError otherwise."""
    ws = words(sql, engine)
    if not ws:
        raise ProbeError("The query is empty.")
    first = ws[0].text
    second = ws[1].text if len(ws) > 1 else ""
    refused = PG_WRITE_REFUSED if engine == "postgresql" else CH_WRITE_REFUSED
    if first in refused:
        raise ProbeError(f"{first} can't run in the SQL workspace.")
    if first in ("CREATE", "ALTER", "DROP") and (
        second in PRIVILEGE_OBJECTS or (second == "ROW" and engine == "clickhouse")
    ):
        raise ProbeError(
            f"{first} {second} changes privileges: use the users and roles screens instead."
        )
    if engine == "clickhouse":
        for w in ws:
            if w.text in CH_FORBIDDEN_WORDS:
                raise ProbeError(f"{w.text} isn't allowed in the SQL workspace.")
            if w.next_char == "(" and w.text.lower() in CH_EXTERNAL_FUNCTIONS:
                raise ProbeError(
                    f"The {w.text.lower()}() table function reaches outside the server and"
                    " isn't allowed in the SQL workspace."
                )
    if engine == "postgresql" and first == "DO":
        raise ProbeError("DO blocks can't run in the SQL workspace.")
    texts = [w.text for w in ws]
    reasons: list[str] = []
    if first in ("DROP", "TRUNCATE"):
        reasons.append(f"{first} removes data or objects permanently.")
    if first in ("DELETE", "UPDATE") and "WHERE" not in texts:
        reasons.append(f"{first} without WHERE affects every row.")
    if first == "ALTER" and any(t in ("DROP", "DELETE", "TRUNCATE") for t in texts[2:]):
        reasons.append("This ALTER drops or deletes data.")
    statement = f"{first} {second}" if first in ("CREATE", "ALTER", "DROP") and second else first
    return WritePlan(statement, bool(reasons), tuple(reasons))


def run_write(
    t: Target,
    engine: str,
    sql: str,
    *,
    job_id: UUID,
    database: str | None,
    row_limit: int,
    timeout: int,
) -> dict[str, Any]:
    """Runs one write statement with the management login and commits it. Rows a
    RETURNING clause gives back are shown (at most `row_limit`)."""
    plan = check_write(sql, engine)
    started = time.monotonic()
    if engine == "postgresql":
        out = _write_pg(t, sql, job_id, database, row_limit, timeout)
    else:
        out = _write_ch(t, sql, job_id, database, timeout)
    return {
        **out,
        "statement": plan.statement,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


def _write_pg(
    t: Target, sql: str, job_id: UUID, database: str | None, limit: int, timeout: int
) -> dict[str, Any]:
    import psycopg

    from app.adapters.postgres_catalog import connect

    with connect(
        t,
        database,
        read_only=False,
        statement_timeout_ms=timeout * 1000,
        application_name=app_name(job_id),
        row_factory=None,
    ) as conn:
        try:
            cur = conn.cursor()
            cur.execute(sql, prepare=False)  # extended protocol: one statement only
            columns: list[dict[str, str]] = []
            got = Collected([], False, None)
            if cur.description:
                types = conn.adapters.types
                columns = [
                    {"name": d.name, "type": _pg_type(types, d.type_code)} for d in cur.description
                ]
                got = collect(iter(cur.fetchmany(limit + 1)), limit)
            affected = cur.rowcount
            conn.commit()
        except psycopg.errors.QueryCanceled as exc:
            conn.rollback()
            if "statement timeout" in str(exc).lower():
                raise ProbeError(
                    f"The statement ran longer than {timeout} s and was rolled back."
                ) from None
            raise ProbeError("The statement was cancelled and rolled back.") from None
        except psycopg.Error as exc:
            conn.rollback()
            raise ProbeError(scrub(_pg_error(exc) + " Nothing was changed.", t.password)) from None
    return {
        "columns": columns,
        "rows": got.rows,
        "row_count": len(got.rows),
        "truncated": got.truncated,
        "truncated_reason": got.reason,
        "affected_rows": affected if affected >= 0 else None,
    }


def _write_ch(
    t: Target, sql: str, job_id: UUID, database: str | None, timeout: int
) -> dict[str, Any]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    from app.adapters.clickhouse_catalog import connect

    target = t if database is None else _with_db(t, database)
    settings = {"max_execution_time": timeout, "query_id": str(job_id)}
    with connect(target, readonly=False, send_receive_timeout=timeout + 10) as client:
        try:
            summary = client.command(sql, settings=settings)
        except ClickHouseError as exc:
            msg = str(exc)
            if "QUERY_WAS_CANCELLED" in msg or "Code: 394" in msg:
                raise ProbeError("The statement was cancelled; it may have partly run.") from None
            if "TIMEOUT_EXCEEDED" in msg or "Code: 159" in msg:
                raise ProbeError(
                    f"The statement ran longer than {timeout} s and was stopped; it may have"
                    " partly run (ClickHouse has no rollback)."
                ) from None
            raise ProbeError(scrub(_ch_error(msg), t.password)) from None
        except OSError:
            _ch_kill(target, job_id)
            raise ProbeError(
                f"The statement ran longer than {timeout} s and was stopped; it may have partly"
                " run (ClickHouse has no rollback)."
            ) from None
    written = None
    summ = getattr(summary, "summary", None)
    if isinstance(summ, dict) and "written_rows" in summ:
        written = int(summ["written_rows"])
    return {
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "truncated_reason": None,
        "affected_rows": written,
    }
