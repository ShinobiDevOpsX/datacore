"""Read-only PostgreSQL catalog and monitoring queries (Phase 4a). Works on 14 and 17.

Every query is fixed text with bound parameters: object names are never formatted into
SQL. Sessions are READ ONLY with a statement timeout, and every list is row-limited."""

# S608: the f-strings below only interpolate module constants (LIMIT, SYSTEM_SCHEMAS);
# every user-supplied value is a bound %s parameter.
# ruff: noqa: S608

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.adapters.base import ProbeError, Target, scrub

LIMIT = 1000
QUERY_TEXT_LIMIT = 2000
NAME_MAX = 63  # NAMEDATALEN - 1


@dataclass(frozen=True)
class Op:
    sql: str
    params: tuple[str, ...]  # bound SQL params, in order (`database` is implied by per_database)
    permission: str
    per_database: bool  # connect to params["database"] instead of the endpoint default
    single: bool = False  # one row (or none) rather than a list


@contextmanager
def connect(
    t: Target,
    database: str | None,
    *,
    read_only: bool = True,
    statement_timeout_ms: int | None = None,
    application_name: str = "datacore",
    row_factory: Any = dict_row,
) -> Iterator[psycopg.Connection[Any]]:
    sslmode = {"disable": "disable", "require": "require", "verify-full": "verify-full"}[t.tls_mode]
    kwargs: dict[str, Any] = {
        "host": t.host,
        "port": t.port,
        "dbname": database or t.database or "postgres",
        "user": t.username,
        "password": t.password,
        "sslmode": sslmode,
        "connect_timeout": max(1, int(t.timeout)),
        "application_name": application_name,
        "options": f"-c statement_timeout={statement_timeout_ms or int(t.timeout * 2000)}"
        " -c lock_timeout=2000",
    }
    if t.address != t.host:
        kwargs["hostaddr"] = t.address
    if t.verify:
        kwargs["sslrootcert"] = "system"
    try:
        conn = psycopg.connect(
            **{k: v for k, v in kwargs.items() if v is not None},
            **({"row_factory": row_factory} if row_factory is not None else {}),
        )
    except psycopg.Error as exc:
        raise ProbeError(scrub(f"PostgreSQL connection failed: {exc}", t.password)) from None
    try:
        conn.read_only = read_only
        yield conn
    finally:
        conn.close()


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, timedelta):
        return v.total_seconds()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (bytes, memoryview)):
        return None
    return v


SYSTEM_SCHEMAS = "('pg_catalog', 'information_schema', 'pg_toast')"

OPS: dict[str, Op] = {
    "databases": Op(
        f"""
        SELECT d.datname AS name, pg_get_userbyid(d.datdba) AS owner,
               pg_encoding_to_char(d.encoding) AS encoding, d.datcollate AS collation,
               d.datallowconn AS allow_connections, d.datconnlimit AS connection_limit,
               CASE WHEN has_database_privilege(d.oid, 'CONNECT')
                    THEN pg_database_size(d.oid) END AS size_bytes,
               has_database_privilege(d.oid, 'CONNECT') AS can_connect
        FROM pg_database d WHERE NOT d.datistemplate ORDER BY d.datname LIMIT {LIMIT}""",
        (),
        "postgres.read",
        per_database=False,
    ),
    "schemas": Op(
        f"""
        SELECT n.nspname AS name, pg_get_userbyid(n.nspowner) AS owner,
               n.nspname IN {SYSTEM_SCHEMAS} AS system,
               (SELECT count(*) FROM pg_class c WHERE c.relnamespace = n.oid
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')) AS relations
        FROM pg_namespace n
        WHERE n.nspname NOT LIKE 'pg\\_temp\\_%%' AND n.nspname NOT LIKE 'pg\\_toast\\_temp\\_%%'
          AND n.nspname <> 'pg_toast'
        ORDER BY n.nspname IN {SYSTEM_SCHEMAS}, n.nspname LIMIT {LIMIT}""",
        (),
        "postgres.read",
        per_database=True,
    ),
    "tables": Op(
        f"""
        SELECT c.relname AS name,
               CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'partitioned table'
                    WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view'
                    WHEN 'f' THEN 'foreign table' END AS kind,
               pg_get_userbyid(c.relowner) AS owner, c.relispartition AS is_partition,
               GREATEST(c.reltuples, 0)::bigint AS estimated_rows,
               CASE WHEN c.relkind IN ('r', 'p', 'm') THEN pg_total_relation_size(c.oid) END
                 AS total_bytes,
               CASE WHEN c.relkind IN ('r', 'p', 'm') THEN pg_indexes_size(c.oid) END
                 AS index_bytes
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
        ORDER BY c.relname LIMIT {LIMIT}""",
        ("schema",),
        "postgres.read",
        per_database=True,
    ),
    "columns": Op(
        f"""
        SELECT a.attnum AS position, a.attname AS name,
               format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull AS not_null,
               pg_get_expr(ad.adbin, ad.adrelid) AS default,
               NULLIF(a.attidentity, '') AS identity, NULLIF(a.attgenerated, '') AS generated,
               col_description(a.attrelid, a.attnum) AS comment
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
        WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum LIMIT {LIMIT}""",
        ("schema", "table"),
        "postgres.read",
        per_database=True,
    ),
    "indexes": Op(
        f"""
        SELECT i.relname AS name, x.indisprimary AS primary, x.indisunique AS unique,
               x.indisvalid AS valid, pg_get_indexdef(x.indexrelid) AS definition,
               pg_relation_size(x.indexrelid) AS size_bytes,
               s.idx_scan AS scans
        FROM pg_index x
        JOIN pg_class c ON c.oid = x.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class i ON i.oid = x.indexrelid
        LEFT JOIN pg_stat_all_indexes s ON s.indexrelid = x.indexrelid
        WHERE n.nspname = %s AND c.relname = %s ORDER BY i.relname LIMIT {LIMIT}""",
        ("schema", "table"),
        "postgres.read",
        per_database=True,
    ),
    "constraints": Op(
        f"""
        SELECT k.conname AS name,
               CASE k.contype WHEN 'p' THEN 'primary key' WHEN 'f' THEN 'foreign key'
                    WHEN 'u' THEN 'unique' WHEN 'c' THEN 'check' WHEN 'x' THEN 'exclusion'
                    ELSE k.contype::text END AS type,
               pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint k
        JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s ORDER BY k.contype, k.conname LIMIT {LIMIT}""",
        ("schema", "table"),
        "postgres.read",
        per_database=True,
    ),
    "table_stats": Op(
        """
        SELECT s.seq_scan, s.idx_scan, s.n_live_tup AS live_rows, s.n_dead_tup AS dead_rows,
               s.n_tup_ins AS inserted, s.n_tup_upd AS updated, s.n_tup_del AS deleted,
               s.last_vacuum, s.last_autovacuum, s.last_analyze, s.last_autoanalyze,
               pg_total_relation_size(s.relid) AS total_bytes,
               pg_relation_size(s.relid) AS table_bytes,
               pg_indexes_size(s.relid) AS index_bytes
        FROM pg_stat_all_tables s WHERE s.schemaname = %s AND s.relname = %s""",
        ("schema", "table"),
        "postgres.read",
        per_database=True,
        single=True,
    ),
    "table_privileges": Op(
        f"""
        SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END
                 AS grantee,
               pg_get_userbyid(a.grantor) AS grantor, a.privilege_type AS privilege,
               a.is_grantable AS grantable
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
             aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
        WHERE n.nspname = %s AND c.relname = %s ORDER BY 1, 3 LIMIT {LIMIT}""",
        ("schema", "table"),
        "postgres.read",
        per_database=True,
    ),
    "sequences": Op(
        f"""
        SELECT s.sequencename AS name, pg_get_userbyid(c.relowner) AS owner,
               s.data_type::text AS data_type, s.start_value, s.increment_by AS increment,
               s.min_value, s.max_value, s.cycle,
               CASE WHEN has_sequence_privilege(c.oid, 'SELECT') THEN s.last_value END
                 AS last_value
        FROM pg_sequences s
        JOIN pg_namespace n ON n.nspname = s.schemaname
        JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = s.sequencename
        WHERE s.schemaname = %s ORDER BY s.sequencename LIMIT {LIMIT}""",
        ("schema",),
        "postgres.read",
        per_database=True,
    ),
    "functions": Op(
        f"""
        SELECT p.proname AS name, pg_get_function_identity_arguments(p.oid) AS arguments,
               pg_get_function_result(p.oid) AS result,
               CASE p.prokind WHEN 'f' THEN 'function' WHEN 'p' THEN 'procedure'
                    WHEN 'a' THEN 'aggregate' WHEN 'w' THEN 'window' END AS kind,
               l.lanname AS language, p.prosecdef AS security_definer,
               pg_get_userbyid(p.proowner) AS owner
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        JOIN pg_language l ON l.oid = p.prolang
        WHERE n.nspname = %s ORDER BY p.proname, 2 LIMIT {LIMIT}""",
        ("schema",),
        "postgres.read",
        per_database=True,
    ),
    "schema_privileges": Op(
        f"""
        SELECT 'schema' AS object_type, n.nspname AS object,
               CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END
                 AS grantee,
               a.privilege_type AS privilege, a.is_grantable AS grantable
        FROM pg_namespace n, aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) a
        WHERE n.nspname = %s
        UNION ALL
        SELECT CASE c.relkind WHEN 'S' THEN 'sequence' ELSE 'table' END, c.relname,
               CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
               a.privilege_type, a.is_grantable
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
             aclexplode(COALESCE(c.relacl, acldefault(
               CASE c.relkind WHEN 'S' THEN 's' ELSE 'r' END::"char", c.relowner))) a
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
        ORDER BY 1, 2, 3, 4 LIMIT {LIMIT}""",
        ("schema", "schema"),
        "postgres.read",
        per_database=True,
    ),
    "database_privileges": Op(
        f"""
        SELECT d.datname AS database,
               CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END
                 AS grantee,
               a.privilege_type AS privilege, a.is_grantable AS grantable
        FROM pg_database d, aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a
        WHERE NOT d.datistemplate ORDER BY 1, 2, 3 LIMIT {LIMIT}""",
        (),
        "postgres.read",
        per_database=False,
    ),
    "roles": Op(
        f"""
        SELECT r.rolname AS name, r.rolcanlogin AS can_login, r.rolsuper AS superuser,
               r.rolcreaterole AS create_role, r.rolcreatedb AS create_db,
               r.rolreplication AS replication, r.rolbypassrls AS bypass_rls,
               r.rolinherit AS inherit, r.rolconnlimit AS connection_limit,
               r.rolvaliduntil AS valid_until, r.rolname LIKE 'pg\\_%%' AS builtin,
               ARRAY(SELECT b.rolname FROM pg_auth_members m JOIN pg_roles b ON b.oid = m.roleid
                     WHERE m.member = r.oid ORDER BY b.rolname) AS member_of
        FROM pg_roles r ORDER BY r.rolname LIKE 'pg\\_%%', r.rolname LIMIT {LIMIT}""",
        (),
        "postgres.read",
        per_database=False,
    ),
    "sessions": Op(
        f"""
        SELECT a.pid, a.usename AS username, a.datname AS database,
               a.application_name, host(a.client_addr) AS client_addr, a.backend_type,
               a.state, a.wait_event_type, a.wait_event, a.backend_start, a.xact_start,
               a.query_start, EXTRACT(EPOCH FROM now() - a.query_start) AS query_seconds,
               left(a.query, {QUERY_TEXT_LIMIT}) AS query,
               pg_blocking_pids(a.pid) AS blocked_by
        FROM pg_stat_activity a
        WHERE a.pid <> pg_backend_pid()
        ORDER BY a.state = 'active' DESC, a.query_start NULLS LAST LIMIT {LIMIT}""",
        (),
        "postgres.monitor",
        per_database=False,
    ),
    "locks": Op(
        f"""
        SELECT l.pid, a.usename AS username, a.datname AS database, l.locktype,
               l.mode, l.granted, l.relation::regclass::text AS relation,
               pg_blocking_pids(l.pid) AS blocked_by,
               EXTRACT(EPOCH FROM now() - a.query_start) AS query_seconds,
               left(a.query, {QUERY_TEXT_LIMIT}) AS query
        FROM pg_locks l LEFT JOIN pg_stat_activity a ON a.pid = l.pid
        WHERE l.pid <> pg_backend_pid()
          AND (NOT l.granted OR cardinality(pg_blocking_pids(l.pid)) > 0
               OR l.pid IN (SELECT unnest(pg_blocking_pids(w.pid)) FROM pg_locks w
                            WHERE NOT w.granted))
        ORDER BY l.granted, l.pid LIMIT {LIMIT}""",
        (),
        "postgres.monitor",
        per_database=False,
    ),
    "database_stats": Op(
        f"""
        SELECT s.datname AS database, s.numbackends AS connections,
               s.xact_commit AS commits, s.xact_rollback AS rollbacks,
               s.blks_read AS blocks_read, s.blks_hit AS blocks_hit,
               CASE WHEN s.blks_read + s.blks_hit > 0
                    THEN round(100.0 * s.blks_hit / (s.blks_read + s.blks_hit), 2) END
                 AS cache_hit_percent,
               s.tup_returned AS rows_returned, s.tup_fetched AS rows_fetched,
               s.tup_inserted AS rows_inserted, s.tup_updated AS rows_updated,
               s.tup_deleted AS rows_deleted, s.conflicts, s.temp_files, s.temp_bytes,
               s.deadlocks, s.stats_reset,
               CASE WHEN has_database_privilege(s.datid, 'CONNECT')
                    THEN pg_database_size(s.datid) END AS size_bytes
        FROM pg_stat_database s JOIN pg_database d ON d.oid = s.datid
        WHERE NOT d.datistemplate ORDER BY s.datname LIMIT {LIMIT}""",
        (),
        "postgres.read",
        per_database=False,
    ),
    "table_sizes": Op(
        """
        SELECT n.nspname AS schema, c.relname AS name,
               pg_total_relation_size(c.oid) AS total_bytes,
               pg_relation_size(c.oid) AS table_bytes, pg_indexes_size(c.oid) AS index_bytes,
               GREATEST(c.reltuples, 0)::bigint AS estimated_rows
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname NOT IN ('pg_catalog',
              'information_schema', 'pg_toast') AND NOT c.relispartition
        ORDER BY pg_total_relation_size(c.oid) DESC LIMIT 100""",
        (),
        "postgres.read",
        per_database=True,
    ),
}


def check_params(op: Op, params: dict[str, str]) -> None:
    needed = set(op.params) | ({"database"} if op.per_database else set())
    if set(params) != needed:
        raise ProbeError("Missing or unexpected parameters.")
    for v in params.values():
        if not isinstance(v, str) or not 1 <= len(v) <= NAME_MAX or "\x00" in v:
            raise ProbeError("Object names must be 1 to 63 characters.")


def run(t: Target, name: str, params: dict[str, str]) -> dict[str, Any]:
    op = OPS.get(name)
    if op is None:
        raise ProbeError("Unknown operation.")
    check_params(op, params)
    database = params["database"] if op.per_database else None
    with connect(t, database) as conn:
        try:
            cur = conn.execute(op.sql, tuple(params[p] for p in op.params))
            rows = [{k: _jsonable(v) for k, v in r.items()} for r in cur.fetchall()]
            version = conn.info.server_version
        except psycopg.Error as exc:
            raise ProbeError(scrub(f"PostgreSQL query failed: {exc}", t.password)) from None
    if op.single:
        return {"row": rows[0] if rows else None, "server_version": version}
    return {"rows": rows, "truncated": len(rows) >= LIMIT, "server_version": version}


OpRunner = Callable[[Target, str, dict[str, str]], dict[str, Any]]
