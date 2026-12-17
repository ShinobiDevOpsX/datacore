"""Small figures per endpoint for the monitoring dashboard (Phase 12a, D-091).

Read-only, bounded and cheap: one connection per check with the endpoint's read-only login.
Counts and sizes only: never query text, client addresses or key names."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.adapters.base import ProbeError, Target, scrub

LONG_RUNNING_S = 300
KAFKA_GROUPS_MAX = 50


def _pg(t: Target) -> dict[str, Any]:
    import psycopg

    from app.adapters.postgres_catalog import connect

    try:
        with connect(t, None) as conn:
            row = conn.execute(
                "SELECT count(*) AS sessions,"
                " count(*) FILTER (WHERE state = 'active') AS active,"
                " count(*) FILTER (WHERE state = 'active'"
                "   AND now() - query_start > make_interval(secs => %s)) AS long_running,"
                " count(*) FILTER (WHERE wait_event_type = 'Lock') AS waiting_on_locks,"
                " count(*) FILTER (WHERE state IS NULL) AS hidden,"
                " current_setting('max_connections')::int AS max_connections"
                " FROM pg_stat_activity WHERE backend_type = 'client backend'",
                (LONG_RUNNING_S,),
            ).fetchone()
    except psycopg.Error as exc:
        raise ProbeError(scrub(f"PostgreSQL figures failed: {exc}", t.password)) from None
    return {k: int(v) for k, v in (row or {}).items()}


def _ch(t: Target) -> dict[str, Any]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    from app.adapters.clickhouse_catalog import connect

    try:
        with connect(t) as client:
            running, long_running = client.query(
                "SELECT count(), countIf(elapsed > {s:UInt32}) FROM system.processes"
                " WHERE is_initial_query",
                parameters={"s": LONG_RUNNING_S},
            ).result_rows[0]
            mem = client.query(
                "SELECT value FROM system.metrics WHERE metric = 'MemoryTracking'"
            ).result_rows
            total = client.query(
                "SELECT value FROM system.asynchronous_metrics WHERE metric = 'OSMemoryTotal'"
            ).result_rows
    except (ClickHouseError, OSError) as exc:
        raise ProbeError(scrub(f"ClickHouse figures failed: {exc}", t.password)) from None
    return {
        "running_queries": int(running),
        "long_running": int(long_running),
        "memory_bytes": int(mem[0][0]) if mem else None,
        "memory_total_bytes": int(total[0][0]) if total else None,
    }


def _redis(t: Target) -> dict[str, Any]:
    import redis

    from app.adapters.redis_catalog import connect

    try:
        with connect(t) as c:
            mem = c.info("memory")
            clients = c.info("clients")
    except redis.RedisError as exc:
        raise ProbeError(scrub(f"Redis figures failed: {exc}", t.password)) from None
    return {
        "memory_bytes": int(mem.get("used_memory", 0)),
        "maxmemory_bytes": int(mem.get("maxmemory", 0)) or None,
        "clients": int(clients.get("connected_clients", 0)),
        "blocked_clients": int(clients.get("blocked_clients", 0)),
    }


def _kafka(t: Target) -> dict[str, Any]:
    from confluent_kafka import KafkaException

    from app.adapters.kafka_catalog import connect, group_offsets, watermarks

    try:
        with connect(t) as c:
            res = c.wait(c.admin.list_consumer_groups())
            groups = sorted(g.group_id for g in res.valid)
            total, lagging, measured = 0, 0, 0
            for group in groups[:KAFKA_GROUPS_MAX]:
                committed = [tp for tp in group_offsets(c, group) if tp.offset >= 0]
                marks = watermarks(c, [(tp.topic, tp.partition) for tp in committed])
                lag = 0
                for tp in committed:
                    hi = marks.get((tp.topic, tp.partition), (None, None))[1]
                    if hi is not None:
                        lag += max(hi - tp.offset, 0)
                measured += 1
                total += lag
                lagging += lag > 0
            brokers = len(c.md.brokers)
    except KafkaException as exc:
        raise ProbeError(scrub(f"Kafka figures failed: {exc}", t.password)) from None
    return {
        "brokers": brokers,
        "groups": len(groups),
        "groups_measured": measured,
        "groups_lagging": lagging,
        "total_lag": total,
    }


FIGURES: dict[str, Callable[[Target], dict[str, Any]]] = {
    "postgresql": _pg,
    "clickhouse": _ch,
    "redis": _redis,
    "kafka": _kafka,
    "redpanda": _kafka,
}


def figures(t: Target) -> dict[str, Any]:
    try:
        fn = FIGURES[t.engine]
    except KeyError:
        raise ProbeError(f"Unsupported engine {t.engine}.") from None
    return fn(t)
