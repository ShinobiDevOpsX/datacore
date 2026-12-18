"""Schema migration checks (Phase 10a, D-082): statement analysis, dry runs, schema
snapshots and comparison.

- `analyze` splits a script into statements and checks each with the SQL workspace's write
  rules (privilege changes, DO blocks, transaction control, external ClickHouse functions
  refused), flags destructive changes and PostgreSQL statements that can't run inside a
  transaction. Nothing connects.
- `dry_run` (workers): PostgreSQL runs the script with the management login inside one
  transaction that is always rolled back, with short lock and statement timeouts;
  ClickHouse (no transactions) gets `EXPLAIN AST` per statement with the read-only login.
- `snapshot` / `diff` (workers / API): a read-only description of a database's tables and
  the differences between two of them. No SQL is generated."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import ProbeError, Target
from app.adapters.sql_workspace import Word, _pg_escape_string, _skip_quoted, check_write, words

MAX_SCRIPT = 200_000
MAX_STATEMENTS = 500
LOCK_TIMEOUT_MS = 3000
DRY_RUN_STATEMENT_MS = 60_000
MAX_TABLES = 2000


def checksum(script: str) -> str:
    return hashlib.sha256(normalize(script).encode()).hexdigest()


def normalize(script: str) -> str:
    """Line endings unified and trailing blank space removed: what is stored and checksummed."""
    return script.replace("\r\n", "\n").replace("\r", "\n").rstrip() + "\n"


def split_statements(sql: str, engine: str) -> list[str]:
    """Top-level statements separated by `;`, outside strings, quoted identifiers,
    dollar quotes and comments. Empty statements are dropped."""
    out, start, i, n = [], 0, 0, len(sql)
    pg = engine == "postgresql"
    while i < n:
        ch = sql[i]
        if sql.startswith("--", i) or (not pg and ch == "#"):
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
        elif ch == ";":
            out.append(sql[start:i])
            start = i = i + 1
        else:
            i += 1
    out.append(sql[start:])
    return [s.strip() for s in out if words(s, engine)]


@dataclass
class Statement:
    index: int
    sql: str
    kind: str = ""
    destructive: list[str] = field(default_factory=list)
    transactional: bool = True
    # A call whose effect outlasts a rollback (nextval, dblink, ...): not dry-run (KI-154).
    lasting: str | None = None
    error: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "preview": self.sql[:300],
            "kind": self.kind,
            "destructive": self.destructive,
            "transactional": self.transactional,
            "lasting": self.lasting,
            "error": self.error,
        }


@dataclass
class Analysis:
    statements: list[Statement]
    errors: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors and all(s.error is None for s in self.statements)

    @property
    def destructive(self) -> bool:
        return any(s.destructive for s in self.statements)

    @property
    def transactional(self) -> bool:
        return all(s.transactional for s in self.statements)

    def public(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "destructive": self.destructive,
            "transactional": self.transactional,
            "statements": [s.public() for s in self.statements],
        }


_MIGRATION_REFUSED = {"VACUUM", "ANALYZE", "CLUSTER", "CHECKPOINT", "REINDEX"}


def analyze(script: str, engine: str) -> Analysis:
    if len(script) > MAX_SCRIPT:
        return Analysis([], [f"The script is longer than {MAX_SCRIPT:,} characters."])
    try:
        parts = split_statements(script, engine)
    except ProbeError as exc:
        return Analysis([], [exc.message])
    if not parts:
        return Analysis([], ["The script has no statements."])
    if len(parts) > MAX_STATEMENTS:
        return Analysis([], [f"The script has more than {MAX_STATEMENTS} statements."])
    out = []
    for i, sql in enumerate(parts):
        st = Statement(i + 1, sql)
        try:
            plan = check_write(sql, engine)
        except ProbeError as exc:
            st.error = exc.message.replace("in the SQL workspace", "in a migration").replace(
                "SQL workspace", "migration"
            )
            st.kind = next((w.text for w in words(sql, engine)), "")
            out.append(st)
            continue
        st.kind = plan.statement
        st.destructive = list(plan.reasons) + _extra_destructive(sql, engine)
        texts = [w.text for w in words(sql, engine)]
        if texts[0] in _MIGRATION_REFUSED:
            st.error = (
                f"{texts[0]} is maintenance, not a schema change: run it from the SQL workspace."
            )
        elif engine == "postgresql":
            st.transactional = not _non_transactional(texts)
            st.lasting = _lasting_call(words(sql, engine))
        out.append(st)
    return Analysis(out, [])


def _extra_destructive(sql: str, engine: str) -> list[str]:
    ws = [w.text for w in words(sql, engine)]
    if not ws or ws[0] != "ALTER":
        return []
    out = []
    joined = " ".join(ws)
    if engine == "postgresql":
        if re.search(r"\bALTER (COLUMN )?\S+ (SET DATA )?TYPE\b", joined):
            out.append(
                "Changing a column's type rewrites the table and can fail on existing values."
            )
        if re.search(r"\bSET NOT NULL\b", joined):
            out.append("SET NOT NULL fails if existing rows hold NULL, and scans the table.")
    elif re.search(r"\bMODIFY COLUMN\b", joined):
        out.append("MODIFY COLUMN converts existing data and can fail or lose precision.")
    if "RENAME" in ws:
        out.append("Renaming breaks queries and applications that use the old name.")
    return out


# Functions whose effects a rollback doesn't undo: sequences, other connections, files,
# locks held past the transaction and server signals.
PG_LASTING_CALLS = frozenset(
    {
        "NEXTVAL", "SETVAL", "DBLINK", "DBLINK_EXEC", "DBLINK_CONNECT", "DBLINK_CONNECT_U",
        "DBLINK_SEND_QUERY", "LO_IMPORT", "LO_EXPORT", "PG_ADVISORY_LOCK",
        "PG_ADVISORY_LOCK_SHARED", "PG_TRY_ADVISORY_LOCK", "PG_TERMINATE_BACKEND",
        "PG_CANCEL_BACKEND", "PG_RELOAD_CONF", "PG_ROTATE_LOGFILE", "PG_SWITCH_WAL",
        "PG_CREATE_RESTORE_POINT", "PG_LOGICAL_EMIT_MESSAGE", "PG_FILE_WRITE",
    }
)  # fmt: skip


def _lasting_call(ws: list[Word]) -> str | None:
    """The first lasting call; `DEFAULT nextval(...)` only names it, so it doesn't count."""
    for i, w in enumerate(ws):
        if w.next_char == "(" and w.text in PG_LASTING_CALLS:
            if i and ws[i - 1].text == "DEFAULT":
                continue
            return w.text.lower()
    return None


def _non_transactional(ws: list[str]) -> bool:
    if "CONCURRENTLY" in ws[:4]:
        return True
    head = " ".join(ws[:3])
    return head.startswith(
        ("CREATE DATABASE", "DROP DATABASE", "ALTER SYSTEM", "CREATE TABLESPACE", "DROP TABLESPACE")
    )


# ---------------------------------------------------------------- dry runs


def dry_run(t: Target, engine: str, database: str, script: str, app_name: str) -> dict[str, Any]:
    """Runs the checks a stage can give without changing it. Returns per-statement results;
    `passed` only when every statement passed (statements that can't run in a transaction
    are reported as not checked)."""
    a = analyze(script, engine)
    if not a.ok:
        return {
            "passed": False,
            "analysis": a.public(),
            "results": [],
            "error": "Fix the script's problems first.",
        }
    started = time.monotonic()
    results = (
        _dry_pg(t, database, a, app_name) if engine == "postgresql" else _dry_ch(t, database, a)
    )
    failed = next((r for r in results if r["status"] == "failed"), None)
    return {
        # Not "ok": the request/reply envelope uses that key.
        "passed": failed is None and all(r["status"] == "passed" for r in results),
        "analysis": a.public(),
        "results": results,
        "error": failed["error"] if failed else None,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


def _dry_pg(t: Target, database: str, a: Analysis, app_name: str) -> list[dict[str, Any]]:
    import psycopg
    from psycopg import sql

    from app.adapters import postgres_catalog
    from app.adapters.sql_workspace import _pg_error

    results: list[dict[str, Any]] = []
    with postgres_catalog.connect(
        t, database, read_only=False, statement_timeout_ms=DRY_RUN_STATEMENT_MS,
        application_name=app_name, row_factory=None,
    ) as conn:  # fmt: skip
        try:
            conn.execute(
                sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT_MS))
            )
            failed = False
            for st in a.statements:
                if failed:
                    results.append({"index": st.index, "status": "not checked", "error": None})
                    continue
                if not st.transactional:
                    results.append(
                        {
                            "index": st.index,
                            "status": "not checked",
                            "error": "Can't run inside a transaction, so it isn't dry-run.",
                        }
                    )
                    continue
                if st.lasting:
                    results.append(
                        {
                            "index": st.index,
                            "status": "not checked",
                            "error": f"Calls {st.lasting}(), whose effect a rollback doesn't"
                            " undo, so it isn't dry-run.",
                        }
                    )
                    continue
                try:
                    conn.execute(sql.SQL(st.sql))
                    results.append({"index": st.index, "status": "passed", "error": None})
                except psycopg.errors.LockNotAvailable:
                    failed = True
                    results.append(
                        {
                            "index": st.index,
                            "status": "failed",
                            "error": "Waited too long for a lock: the objects are busy."
                            " Try again later.",
                        }
                    )
                except psycopg.Error as exc:
                    failed = True
                    results.append({"index": st.index, "status": "failed", "error": _pg_error(exc)})
        finally:
            conn.rollback()  # always: a dry run never changes the database
    return results


def _dry_ch(t: Target, database: str, a: Analysis) -> list[dict[str, Any]]:
    from dataclasses import replace

    from clickhouse_connect.driver.exceptions import ClickHouseError

    from app.adapters import clickhouse_catalog
    from app.adapters.sql_workspace import _ch_error

    results: list[dict[str, Any]] = []
    with clickhouse_catalog.connect(replace(t, database=database)) as client:
        for st in a.statements:
            try:
                # Raw text: clickhouse-connect can't parse EXPLAIN's result as typed rows.
                client.raw_query(
                    f"EXPLAIN AST {st.sql}",
                    settings={"readonly": 2, "max_execution_time": 30},
                    fmt="TabSeparated",
                )
                results.append({"index": st.index, "status": "passed", "error": None})
            except ClickHouseError as exc:
                results.append(
                    {"index": st.index, "status": "failed", "error": _ch_error(str(exc))}
                )
    return results


# ---------------------------------------------------------------- execution (Phase 10b)

EXEC_STATEMENT_MS = 30 * 60 * 1000  # one statement may run up to 30 minutes
EXEC_LOCK_TIMEOUT_MS = 5000
ADVISORY_KEY = "datacore.migration"  # one DataCore migration per database at a time
LOCK_BUSY = "Waited too long for a lock: the objects are busy. Nothing more was run."


def execute(t: Target, engine: str, database: str, script: str, app_name: str) -> dict[str, Any]:
    """Runs a checked script for real. Returns {changed, results, error}:

    - PostgreSQL, every statement transactional: one transaction, committed only if every
      statement succeeds; on failure it is rolled back and `changed` is "none".
    - PostgreSQL with statements that can't run in a transaction, and ClickHouse: statement
      by statement; on failure the statements before it stay applied ("partial").
    Statements after a failure are "not run". Never retried automatically."""
    a = analyze(script, engine)
    if not a.ok:
        return {"changed": "none", "results": [], "error": "The script doesn't pass its checks."}
    if engine == "postgresql":
        return _exec_pg(t, database, a, app_name)
    return _exec_ch(t, database, a)


def _outcome(a: Analysis, results: list[dict[str, Any]], atomic: bool) -> dict[str, Any]:
    failed = next((r for r in results if r["status"] == "failed"), None)
    done = sum(r["status"] == "passed" for r in results)
    results += [
        {"index": st.index, "status": "not run", "ms": None, "error": None}
        for st in a.statements[len(results) :]
    ]
    if failed is None:
        return {"changed": "all", "results": results, "error": None}
    changed = "none" if atomic or done == 0 else "partial"
    return {"changed": changed, "results": results, "error": failed["error"]}


def _exec_pg(t: Target, database: str, a: Analysis, app_name: str) -> dict[str, Any]:
    import psycopg
    from psycopg import sql

    from app.adapters import postgres_catalog
    from app.adapters.sql_workspace import _pg_error

    atomic = a.transactional
    results: list[dict[str, Any]] = []
    with postgres_catalog.connect(
        t, database, read_only=False, statement_timeout_ms=EXEC_STATEMENT_MS,
        application_name=app_name, row_factory=None,
    ) as conn:  # fmt: skip
        conn.autocommit = True
        conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(EXEC_LOCK_TIMEOUT_MS)))
        got = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (ADVISORY_KEY,)).fetchone()
        if not got or not got[0]:
            return {
                "changed": "none",
                "results": [],
                "error": "Another DataCore migration is running on this database.",
            }
        try:
            if atomic:
                conn.autocommit = False
            for st in a.statements:
                started = time.monotonic()
                try:
                    conn.execute(sql.SQL(st.sql))  # checked by analyze(); never user-bound values
                    ms = int((time.monotonic() - started) * 1000)
                    results.append({"index": st.index, "status": "passed", "ms": ms, "error": None})
                except psycopg.Error as exc:
                    error = (
                        LOCK_BUSY
                        if isinstance(exc, psycopg.errors.LockNotAvailable)
                        else _pg_error(exc)
                    )
                    ms = int((time.monotonic() - started) * 1000)
                    results.append(
                        {"index": st.index, "status": "failed", "ms": ms, "error": error}
                    )
                    break
            if atomic:
                if any(r["status"] == "failed" for r in results):
                    conn.rollback()
                else:
                    conn.commit()
        finally:
            if not conn.closed and conn.info.transaction_status == 0:  # idle: unlock cleanly
                conn.autocommit = True
                conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (ADVISORY_KEY,))
    return _outcome(a, results, atomic)


def _exec_ch(t: Target, database: str, a: Analysis) -> dict[str, Any]:
    from dataclasses import replace

    from clickhouse_connect.driver.exceptions import ClickHouseError

    from app.adapters import clickhouse_catalog
    from app.adapters.sql_workspace import _ch_error

    results: list[dict[str, Any]] = []
    with clickhouse_catalog.connect(
        replace(t, database=database),
        readonly=False,
        send_receive_timeout=EXEC_STATEMENT_MS // 1000,
    ) as client:
        for st in a.statements:
            started = time.monotonic()
            try:
                client.command(st.sql, settings={"max_execution_time": EXEC_STATEMENT_MS // 1000})
                ms = int((time.monotonic() - started) * 1000)
                results.append({"index": st.index, "status": "passed", "ms": ms, "error": None})
            except ClickHouseError as exc:
                ms = int((time.monotonic() - started) * 1000)
                results.append(
                    {"index": st.index, "status": "failed", "ms": ms, "error": _ch_error(str(exc))}
                )
                break
    return _outcome(a, results, False)


# ---------------------------------------------------------------- schema snapshots


def snapshot(t: Target, engine: str, database: str) -> dict[str, Any]:
    """{table: {kind, columns: {name: {type, nullable, default}}, indexes: {name: def},
    constraints: {name: def}, engine}} for the database (PostgreSQL: every non-system
    schema)."""
    return _snap_pg(t, database) if engine == "postgresql" else _snap_ch(t, database)


def _snap_pg(t: Target, database: str) -> dict[str, Any]:
    from app.adapters import postgres_catalog

    with postgres_catalog.connect(t, database, row_factory=None) as conn:
        system = (
            "n.nspname NOT IN ('pg_catalog', 'information_schema')"
            " AND n.nspname NOT LIKE 'pg\\_toast%%' AND n.nspname NOT LIKE 'pg\\_temp%%'"
        )
        rels = conn.execute(
            "SELECT c.oid, n.nspname || '.' || c.relname, c.relkind FROM pg_class c"  # noqa: S608 (constant clauses)
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            f" WHERE c.relkind IN ('r', 'p', 'v', 'm') AND NOT c.relispartition AND {system}"
            f" ORDER BY 2 LIMIT {MAX_TABLES + 1}"
        ).fetchall()
        if len(rels) > MAX_TABLES:
            raise ProbeError(
                f"The database has more than {MAX_TABLES} tables and views to compare."
            )
        kinds = {"r": "table", "p": "partitioned table", "v": "view", "m": "materialized view"}
        out: dict[str, Any] = {
            name: {"kind": kinds[k], "columns": {}, "indexes": {}, "constraints": {}}
            for _, name, k in rels
        }
        by_oid = {oid: name for oid, name, _ in rels}
        oids = list(by_oid)
        for oid, col, type_, notnull, default in conn.execute(
            "SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,"
            " pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a"
            " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
            " WHERE a.attrelid = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped"
            " ORDER BY a.attrelid, a.attnum",
            (oids,),
        ).fetchall():
            out[by_oid[oid]]["columns"][col] = {
                "type": type_,
                "nullable": not notnull,
                "default": default,
            }
        for oid, name, ddl in conn.execute(
            "SELECT i.indrelid, c.relname, pg_get_indexdef(i.indexrelid) FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid WHERE i.indrelid = ANY(%s)",
            (oids,),
        ).fetchall():
            out[by_oid[oid]]["indexes"][name] = re.sub(r" ON (ONLY )?\S+ ", " ON … ", ddl)
        for oid, name, ddl in conn.execute(
            "SELECT conrelid, conname, pg_get_constraintdef(oid)"
            " FROM pg_constraint WHERE conrelid = ANY(%s)",
            (oids,),
        ).fetchall():
            out[by_oid[oid]]["constraints"][name] = ddl
    return out


def _snap_ch(t: Target, database: str) -> dict[str, Any]:
    from dataclasses import replace

    from app.adapters import clickhouse_catalog

    with clickhouse_catalog.connect(replace(t, database=database)) as client:
        rows = client.query(
            "SELECT name, engine, engine_full FROM system.tables WHERE database = {db:String}"  # noqa: S608 (constant limit)
            f" AND NOT is_temporary ORDER BY name LIMIT {MAX_TABLES + 1}",
            parameters={"db": database},
        ).result_rows
        if len(rows) > MAX_TABLES:
            raise ProbeError(f"The database has more than {MAX_TABLES} tables to compare.")
        out: dict[str, Any] = {
            n: {
                "kind": e,
                "engine": _strip_uuid(full),
                "columns": {},
                "indexes": {},
                "constraints": {},
            }
            for n, e, full in rows
        }
        for table, col, type_, kind, expr in client.query(
            "SELECT table, name, type, default_kind, default_expression FROM system.columns"
            " WHERE database = {db:String} ORDER BY table, position",
            parameters={"db": database},
        ).result_rows:
            if table in out:
                out[table]["columns"][col] = {
                    "type": type_,
                    "nullable": type_.startswith("Nullable("),
                    "default": f"{kind} {expr}" if kind else None,
                }
        for table, name, expr, type_ in client.query(
            "SELECT table, name, expr, type_full FROM system.data_skipping_indices"
            " WHERE database = {db:String}",
            parameters={"db": database},
        ).result_rows:
            if table in out:
                out[table]["indexes"][name] = f"{expr} TYPE {type_}"
    return out


def _strip_uuid(engine_full: str) -> str:
    return re.sub(r"'/clickhouse/tables/[^']*'", "'…'", engine_full or "")


def diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """What differs from A to B: tables only in one, and per-table changes."""
    only_a = sorted(set(a) - set(b))
    only_b = sorted(set(b) - set(a))
    changed = []
    for name in sorted(set(a) & set(b)):
        x, y, notes = a[name], b[name], []
        if x.get("kind") != y.get("kind"):
            notes.append(f"kind: {x.get('kind')} → {y.get('kind')}")
        if x.get("engine") != y.get("engine"):
            notes.append(f"engine: {x.get('engine')} → {y.get('engine')}")
        xc, yc = x["columns"], y["columns"]
        notes += [f"column {c} only in A ({xc[c]['type']})" for c in xc if c not in yc]
        notes += [f"column {c} only in B ({yc[c]['type']})" for c in yc if c not in xc]
        for c in xc:
            if c in yc:
                for attr in ("type", "nullable", "default"):
                    if xc[c][attr] != yc[c][attr]:
                        notes.append(f"column {c} {attr}: {xc[c][attr]} → {yc[c][attr]}")
        for part, word in (("indexes", "index"), ("constraints", "constraint")):
            xi, yi = x[part], y[part]
            notes += [f"{word} {k} only in A" for k in xi if k not in yi]
            notes += [f"{word} {k} only in B" for k in yi if k not in xi]
            notes += [
                f"{word} {k} differs: {xi[k]} → {yi[k]}" for k in xi if k in yi and xi[k] != yi[k]
            ]
        if notes:
            changed.append({"table": name, "changes": notes})
    return {
        "same": not (only_a or only_b or changed),
        "only_in_a": only_a,
        "only_in_b": only_b,
        "changed": changed,
        "tables_a": len(a),
        "tables_b": len(b),
    }
