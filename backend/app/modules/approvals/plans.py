"""Exact plans and approval kinds for operations that go through approval (Phase 13b, D-097).

The API builds the plan when the request is made; the worker rebuilds it from the job it is
about to run and passes it to `approvals.consume`, so any difference refuses the run.

Operations that never need approval (query cancellation, client kill, previews) are each
admin module's ALLOWED_ON_PRODUCTION; they keep working everywhere."""

from typing import Any

# Engine path as used in URLs and audit prefixes -> op -> kind. Ops not listed are
# "data_change".
_ACCESS = "access_change"
_CREDENTIAL = "credential_rotation"
KIND_BY_OP: dict[str, dict[str, str]] = {
    "postgres": {
        "create_user": _ACCESS, "set_login": _ACCESS, "grant_membership": _ACCESS,
        "revoke_membership": _ACCESS, "grant": _ACCESS, "revoke": _ACCESS,
        "rotate_password": _CREDENTIAL,
        "create_user_with_access": _ACCESS, "set_user_access": _ACCESS, "drop_user": _ACCESS,
    },
    "clickhouse": {
        "create_user": _ACCESS, "create_role": _ACCESS, "set_login": _ACCESS,
        "grant_role": _ACCESS, "revoke_role": _ACCESS, "grant": _ACCESS, "revoke": _ACCESS,
        "rotate_password": _CREDENTIAL,
        "create_user_with_access": _ACCESS, "set_user_access": _ACCESS, "drop_user": _ACCESS,
        # A TTL can shorten how long rows are kept; the expression can't be compared
        # reliably, so every TTL change counts as a possible reduction (D-097).
        "set_ttl": "retention_reduction",
    },
    "redis": {
        "acl_create_user": _ACCESS, "acl_set_rules": _ACCESS, "acl_set_enabled": _ACCESS,
        "acl_delete_user": _ACCESS, "acl_rotate_password": _CREDENTIAL, "acl_save": _ACCESS,
    },
    "kafka": {
        "create_acl": _ACCESS, "delete_acl": _ACCESS, "delete_topic": "kafka_topic_delete",
        "create_user": _ACCESS, "grant_user_access": _ACCESS, "delete_user": _ACCESS,
        "rotate_user_password": _CREDENTIAL,
    },
}  # fmt: skip
# Kafka topic settings that decide how long data is kept.
KAFKA_RETENTION_KEYS = frozenset(
    {"retention.ms", "retention.bytes", "cleanup.policy", "delete.retention.ms"}
)


def engine_kind(engine_path: str, op: str, params: dict[str, Any]) -> str:
    if engine_path == "kafka" and op == "set_topic_config":
        configs = params.get("configs")
        keys = set(configs) if isinstance(configs, dict) else set()
        if keys & KAFKA_RETENTION_KEYS:
            return "retention_reduction"
    return KIND_BY_OP.get(engine_path, {}).get(op, "data_change")


def engine_plan(engine_path: str, op: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"engine": engine_path, "op": op, "params": params}


def sql_kind(destructive: bool) -> str:
    return "sql_destructive" if destructive else "sql_write"


def sql_plan(
    engine: str, database: str | None, sql: str, statement: str, destructive: bool
) -> dict[str, Any]:
    return {
        "engine": engine,
        "database": database,
        "statement": statement,
        "destructive": destructive,
        "sql": sql,
    }


def transfer_kind(source_production: bool, target_production: bool) -> str:
    """Production data leaving for a lower environment needs the stricter kind."""
    return "transfer_to_lower" if source_production and not target_production else "transfer"


def migration_kind(destructive: bool) -> str:
    return "migration_destructive" if destructive else "migration"


RETENTION_FIELDS = (
    "database", "schema_name", "table", "cutoff", "action", "partitions", "interval", "count",
    "redis_db", "match", "ttl_seconds", "max_keys",
)  # fmt: skip


def retention_kind(op: str, action: str | None) -> str:
    """Dropping partitions and giving Redis keys an expiry lose data on a schedule the
    approver should weigh twice; archiving (detaching) and creating partitions don't."""
    if op == "redis_delete":
        return "redis_bulk_delete"
    if op == "redis_ttl" or action == "drop":
        return "retention_reduction"
    return "retention_change"


def retention_plan(op: str, fields: dict[str, Any]) -> dict[str, Any]:
    """The same plan from the API's request fields and from the worker's payload: empty
    values (None, [], 0) are left out on both sides."""
    return {"op": op, **{k: fields[k] for k in RETENTION_FIELDS if fields.get(k)}}


def policy_kind(action: str) -> str:
    return "retention_reduction" if action == "drop" else "retention_change"


def policy_plan(p: Any) -> dict[str, Any]:
    """What approving a retention policy approves: its definition (D-099). Runs go ahead
    while it is unchanged. The policy is saved (paused) before the request, so its id is
    known; the endpoint is bound by the request itself."""
    return {
        "policy": str(p.id), "engine": p.engine, "database": p.database,
        "schema_name": p.schema_name, "table": p.table_name, "keep_days": p.keep_days,
        "action": p.action, "max_partitions": p.max_partitions,
    }  # fmt: skip


def migration_plan(
    m: Any, run: str, stage_id: Any, database: str, script: str, sha: str
) -> dict[str, Any]:
    """What approving a migration run approves: this script, by checksum, on this stage."""
    return {
        "migration": str(m.id), "version": m.version, "name": m.name, "run": run,
        "stage": str(stage_id), "database": database, "checksum": sha, "script": script,
    }  # fmt: skip
