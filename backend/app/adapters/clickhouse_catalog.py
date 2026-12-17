"""Read-only ClickHouse catalog and monitoring queries (Phase 5a), from system tables.

Every query is fixed text; user values are passed with server-side binding
(`{name:Type}`), never formatted into SQL. Every list is row-limited."""

# S608: the f-strings below only interpolate module constants (LIMIT, QUERY_TEXT_LIMIT);
# every user-supplied value is a bound {name:Type} parameter.
# ruff: noqa: S608

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.adapters.base import ProbeError, Target, scrub

LIMIT = 1000
HISTORY_LIMIT = 500
QUERY_TEXT_LIMIT = 2000
NAME_MAX = 255
HISTORY_MAX_HOURS = 24


@dataclass(frozen=True)
class Op:
    sql: str
    params: tuple[str, ...]  # required request params
    permission: str
    single: bool = False
    optional: dict[str, str] = field(default_factory=dict)  # name -> default
    keep: tuple[str, ...] = ()  # SELECT * ops: the columns to return (tolerates versions)


@contextmanager
def connect(
    t: Target, *, readonly: bool = True, send_receive_timeout: float | None = None
) -> Iterator[Any]:
    import clickhouse_connect
    from clickhouse_connect.driver.exceptions import ClickHouseError

    try:
        client = clickhouse_connect.get_client(
            host=t.address,
            port=t.port,
            username=t.username or "default",
            password=t.password or "",
            database=t.database or "",
            secure=t.tls,
            verify=t.verify,
            server_host_name=t.host if t.verify else None,
            connect_timeout=t.timeout,
            send_receive_timeout=send_receive_timeout or t.timeout * 3,
            autogenerate_session_id=False,
        )
    except (ClickHouseError, OSError) as exc:
        raise ProbeError(scrub(f"ClickHouse connection failed: {exc}", t.password)) from None
    try:
        yield client
    finally:
        client.close()


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, timedelta):
        return v.total_seconds()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (UUID, ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (bytes, bytearray)):
        return None
    if isinstance(v, float) and v != v:  # NaN isn't valid JSON
        return None
    return v


_ACTIVE_PARTS = "SELECT database, table, count() AS parts, sum(rows) AS rows,"
_ACTIVE_PARTS += " sum(bytes_on_disk) AS bytes_on_disk,"
_ACTIVE_PARTS += (
    " sum(data_compressed_bytes) AS compressed, sum(data_uncompressed_bytes) AS uncompressed"
)
_ACTIVE_PARTS += " FROM system.parts WHERE active"

OPS: dict[str, Op] = {
    "server": Op(
        "SELECT version() AS version, uptime() AS uptime_seconds, timezone() AS timezone,"
        " hostName() AS hostname",
        (),
        "clickhouse.read",
        single=True,
    ),
    "databases": Op(
        f"""
        SELECT d.name AS name, d.engine AS engine, d.comment AS comment,
               t.tables AS tables, t.total_rows AS total_rows, t.total_bytes AS total_bytes
        FROM system.databases AS d
        LEFT JOIN (SELECT database, count() AS tables, sum(total_rows) AS total_rows,
                          sum(total_bytes) AS total_bytes
                   FROM system.tables GROUP BY database) AS t ON t.database = d.name
        ORDER BY d.name IN ('system', 'INFORMATION_SCHEMA', 'information_schema'), d.name
        LIMIT {LIMIT}""",
        (),
        "clickhouse.read",
    ),
    "tables": Op(
        f"""
        SELECT t.name AS name, t.engine AS engine, t.total_rows AS total_rows,
               t.total_bytes AS total_bytes, p.parts AS parts,
               p.compressed AS compressed_bytes, p.uncompressed AS uncompressed_bytes,
               t.partition_key AS partition_key, t.sorting_key AS sorting_key,
               t.comment AS comment, t.metadata_modification_time AS modified
        FROM system.tables AS t
        LEFT JOIN ({_ACTIVE_PARTS} AND database = {{database:String}}
                   GROUP BY database, table) AS p ON p.table = t.name
        WHERE t.database = {{database:String}} AND NOT t.is_temporary
        ORDER BY t.name LIMIT {LIMIT}""",
        ("database",),
        "clickhouse.read",
    ),
    "columns": Op(
        f"""
        SELECT position, name, type, default_kind, default_expression, compression_codec,
               comment, is_in_partition_key, is_in_sorting_key, is_in_primary_key,
               data_compressed_bytes AS compressed_bytes,
               data_uncompressed_bytes AS uncompressed_bytes
        FROM system.columns
        WHERE database = {{database:String}} AND table = {{table:String}}
        ORDER BY position LIMIT {LIMIT}""",
        ("database", "table"),
        "clickhouse.read",
    ),
    "table_definition": Op(
        """
        SELECT engine, engine_full, partition_key, sorting_key, primary_key, sampling_key,
               create_table_query, total_rows, total_bytes
        FROM system.tables WHERE database = {database:String} AND name = {table:String}""",
        ("database", "table"),
        "clickhouse.read",
        single=True,
    ),
    "partitions": Op(
        f"""
        SELECT partition, count() AS parts, sum(rows) AS rows,
               sum(bytes_on_disk) AS bytes_on_disk,
               min(min_time) AS min_time, max(max_time) AS max_time,
               min(delete_ttl_info_min) AS ttl_delete_min,
               max(delete_ttl_info_max) AS ttl_delete_max,
               max(modification_time) AS modified
        FROM system.parts
        WHERE active AND database = {{database:String}} AND table = {{table:String}}
        GROUP BY partition ORDER BY partition DESC LIMIT {LIMIT}""",
        ("database", "table"),
        "clickhouse.read",
    ),
    "parts": Op(
        f"""
        SELECT name, partition, rows, bytes_on_disk, data_compressed_bytes AS compressed_bytes,
               data_uncompressed_bytes AS uncompressed_bytes, level, disk_name,
               modification_time AS modified,
               delete_ttl_info_min AS ttl_delete_min, delete_ttl_info_max AS ttl_delete_max
        FROM system.parts
        WHERE active AND database = {{database:String}} AND table = {{table:String}}
        ORDER BY modification_time DESC LIMIT {LIMIT}""",
        ("database", "table"),
        "clickhouse.read",
    ),
    "users": Op(
        f"SELECT * FROM system.users ORDER BY name LIMIT {LIMIT}",
        (),
        "clickhouse.read",
        keep=(
            "name",
            "storage",
            "auth_type",
            "host_ip",
            "host_names",
            "host_names_regexp",
            "host_names_like",
            "default_roles_all",
            "default_roles_list",
            "default_database",
            "grantees_any",
        ),
    ),
    "roles": Op(
        f"SELECT name, storage FROM system.roles ORDER BY name LIMIT {LIMIT}",
        (),
        "clickhouse.read",
    ),
    "role_grants": Op(
        f"""
        SELECT user_name, role_name, granted_role_name, granted_role_is_default AS is_default,
               with_admin_option
        FROM system.role_grants ORDER BY granted_role_name, user_name, role_name
        LIMIT {LIMIT}""",
        (),
        "clickhouse.read",
    ),
    "grants": Op(
        f"""
        SELECT user_name, role_name, access_type, database, table, column, is_partial_revoke,
               grant_option
        FROM system.grants ORDER BY user_name, role_name, database, table, access_type
        LIMIT {LIMIT}""",
        (),
        "clickhouse.read",
    ),
    "processes": Op(
        f"""
        SELECT query_id, user, toString(address) AS address, elapsed, read_rows, read_bytes,
               written_rows, memory_usage, peak_memory_usage, is_cancelled, current_database,
               left(query, {QUERY_TEXT_LIMIT}) AS query
        FROM system.processes WHERE query_id != queryID()
        ORDER BY elapsed DESC LIMIT {LIMIT}""",
        (),
        "clickhouse.monitor",
    ),
    "query_history": Op(
        f"""
        SELECT event_time, type, user, query_kind, query_duration_ms AS duration_ms,
               read_rows, read_bytes, written_rows, result_rows, memory_usage,
               current_database, exception_code, left(exception, 500) AS exception,
               left(query, {QUERY_TEXT_LIMIT}) AS query, query_id
        FROM system.query_log
        WHERE event_date >= toDate(now() - toIntervalHour({{hours:UInt8}}))
          AND event_time >= now() - toIntervalHour({{hours:UInt8}})
          AND type != 'QueryStart'
          AND (empty({{user:String}}) OR user = {{user:String}})
          AND ({{failed:UInt8}} = 0
               OR type IN ('ExceptionBeforeStart', 'ExceptionWhileProcessing'))
        ORDER BY event_time DESC LIMIT {HISTORY_LIMIT}""",
        (),
        "clickhouse.monitor",
        optional={"hours": "1", "user": "", "failed": "0"},
    ),
    "table_storage": Op(
        f"""
        {_ACTIVE_PARTS} GROUP BY database, table ORDER BY bytes_on_disk DESC LIMIT 100""",
        (),
        "clickhouse.read",
    ),
    "disks": Op(
        f"""
        SELECT name, path, free_space, total_space, unreserved_space, keep_free_space
        FROM system.disks ORDER BY name LIMIT {LIMIT}""",
        (),
        "clickhouse.read",
    ),
    "memory": Op(
        """
        SELECT metric, value, source FROM (
            SELECT metric, value, 'async' AS source FROM system.asynchronous_metrics
            WHERE metric IN ('MemoryResident', 'MemoryVirtual', 'OSMemoryTotal',
                             'OSMemoryAvailable', 'OSMemoryFreeWithoutCached',
                             'CGroupMemoryTotal', 'CGroupMemoryUsed', 'jemalloc.allocated',
                             'jemalloc.resident')
            UNION ALL
            SELECT metric, toFloat64(value) AS value, 'current' AS source FROM system.metrics
            WHERE metric IN ('MemoryTracking', 'Query', 'Merge', 'PartMutation',
                             'BackgroundMergesAndMutationsPoolTask', 'TCPConnection',
                             'HTTPConnection')
        ) ORDER BY source, metric""",
        (),
        "clickhouse.read",
    ),
    "merges": Op(
        f"""
        SELECT database, table, elapsed, progress, num_parts, result_part_name,
               total_size_bytes_compressed AS size_bytes, rows_read, rows_written,
               memory_usage, is_mutation, merge_type
        FROM system.merges ORDER BY elapsed DESC LIMIT {LIMIT}""",
        (),
        "clickhouse.read",
    ),
    "mutations": Op(
        f"""
        SELECT database, table, mutation_id, left(command, 500) AS command, create_time,
               parts_to_do, is_done, latest_fail_reason, latest_fail_time
        FROM system.mutations
        WHERE NOT is_done OR latest_fail_reason != ''
           OR create_time >= now() - toIntervalDay(1)
        ORDER BY is_done, create_time DESC LIMIT {LIMIT}""",
        (),
        "clickhouse.read",
    ),
}

# Every optional parameter's binding type, for parsing.
_INT_PARAMS = {"hours": (1, HISTORY_MAX_HOURS), "failed": (0, 1)}


def check_params(op: Op, params: dict[str, str]) -> dict[str, Any]:
    allowed = set(op.params) | set(op.optional)
    if not set(op.params) <= set(params) or not set(params) <= allowed:
        raise ProbeError("Missing or unexpected parameters.")
    out: dict[str, Any] = {**op.optional, **params}
    for k, v in list(out.items()):
        if not isinstance(v, str) or len(v) > NAME_MAX or "\x00" in v:
            raise ProbeError("Parameters must be short text.")
        if k in op.params and not v:
            raise ProbeError(f"{k} is required.")
        if k in _INT_PARAMS:
            lo, hi = _INT_PARAMS[k]
            if not v.isdigit() or not lo <= int(v) <= hi:
                raise ProbeError(f"{k} must be between {lo} and {hi}.")
            out[k] = int(v)
    return out


_TTL = re.compile(r"\bTTL\s+(.+?)(?:\s+SETTINGS\s|$)", re.IGNORECASE | re.DOTALL)


def table_ttl(create_query: str) -> str | None:
    """The table-level TTL clause from SHOW CREATE output, for display."""
    m = _TTL.search(create_query or "")
    return m.group(1).strip() if m else None


def run(t: Target, name: str, params: dict[str, str]) -> dict[str, Any]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    op = OPS.get(name)
    if op is None:
        raise ProbeError("Unknown operation.")
    bound = check_params(op, params)
    with connect(t) as client:
        try:
            result = client.query(op.sql, parameters=bound)
            names = list(result.column_names)
            rows = [
                {k: _jsonable(v) for k, v in zip(names, r, strict=True)} for r in result.result_rows
            ]
            version = client.server_version
        except (ClickHouseError, OSError) as exc:
            raise ProbeError(scrub(f"ClickHouse query failed: {exc}", t.password)) from None
    if op.keep:
        rows = [{k: r[k] for k in op.keep if k in r} for r in rows]
    if name == "table_definition" and rows:
        rows[0]["ttl"] = table_ttl(str(rows[0].get("create_table_query") or ""))
    if op.single:
        return {"row": rows[0] if rows else None, "server_version": version}
    limit = HISTORY_LIMIT if name == "query_history" else LIMIT
    return {"rows": rows, "truncated": len(rows) >= limit, "server_version": version}
