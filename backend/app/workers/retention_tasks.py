"""Retention: partition lifecycle reads and changes (Phase 11a, D-086), interactive queue.

- `datacore.retention.read` (`retention.read`, read login): partitioned tables and
  partition previews for PostgreSQL and ClickHouse, and the next PostgreSQL partitions.
- `datacore.retention.change` (`retention.manage`, management login, an approved request
  where the environment's policy needs one, Phase 13c): archive (DETACH) or drop
  partitions, create upcoming PostgreSQL partitions. The adapter re-plans and acts only on
  requested partitions still eligible.
  Every attempt that reaches the database is audited.
- Redis (Phase 11b): TTL coverage by prefix and a bulk-TTL preview (read), bulk TTL for
  keys without one (change, typed confirmation in the API). Phase 13c: bulk delete by
  prefix pattern, with a dry run and a key limit.
- `datacore.retention.policy_run` (manual "Run now") and `datacore.retention.policies`
  (scheduled, system actor): saved policies, see `app/modules/retention/runner.py`."""

from __future__ import annotations

import logging
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field

from app.workers.base import DataCoreTask, JobPayload
from app.workers.celery_app import celery_app
from app.workers.sql_tasks import _Replying

log = logging.getLogger("datacore.worker")

NO_MANAGE_LOGIN = "This endpoint has no management login, which retention changes need."
READS = {"pg_list", "pg_preview", "pg_upcoming", "ch_list", "ch_preview", "redis_coverage",
         "redis_ttl_preview", "redis_delete_preview"}  # fmt: skip
CHANGES = {"pg_apply", "pg_create", "ch_apply", "redis_ttl", "redis_delete"}
PREFIX = {"postgresql": "pg_", "clickhouse": "ch_", "redis": "redis_"}


class RetentionPayload(JobPayload):
    endpoint_id: UUID
    op: str = Field(max_length=32)
    database: str | None = Field(default=None, max_length=128)
    schema_name: str | None = Field(default=None, max_length=128)
    table: str | None = Field(default=None, max_length=256)
    cutoff: str | None = Field(default=None, max_length=10)
    action: Literal["archive", "drop"] | None = None
    partitions: list[str] = Field(default_factory=list, max_length=200)
    interval: str | None = Field(default=None, max_length=8)
    count: int = Field(default=0, ge=0, le=100)
    redis_db: int = Field(default=0, ge=0, le=255)
    match: str | None = Field(default=None, max_length=256)
    separator: str = Field(default=":", max_length=1)
    ttl_seconds: int = Field(default=0, ge=0)
    max_keys: int = Field(default=0, ge=0, le=100_000)
    approval_id: UUID | None = None


def _setup(payload: RetentionPayload, manage: bool) -> tuple[Any, str, str, Any]:
    """(target, engine, database, env) after checking the endpoint and the operation."""
    from app.adapters.base import ProbeError
    from app.core.config import get_settings
    from app.core.db import sync_sessions
    from app.modules.environments.connectivity import build_target

    with sync_sessions()() as session:
        e, c, env = load(session, payload.endpoint_id)
        if not payload.op.startswith(PREFIX.get(c.engine, "-")):
            raise ProbeError("That operation doesn't match the endpoint's engine.")
        if manage and e.manage_username is None:
            raise ProbeError(NO_MANAGE_LOGIN)
        target, _, _ = build_target(get_settings(), e, c, manage=manage)
        database = (
            payload.database
            or e.database
            or ("postgres" if c.engine == "postgresql" else "default")
        )
        return target, c.engine, database, env


def load(session: Any, endpoint_id: UUID) -> Any:
    from app.adapters.base import ProbeError
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.environments.service import effective_status

    loaded = load_endpoint(session, endpoint_id, lock=False)
    if loaded is None:
        raise PermissionError("endpoint not found")
    e, c, env = loaded
    if c.engine not in PREFIX:
        raise ProbeError("Retention covers PostgreSQL, ClickHouse and Redis endpoints here.")
    if effective_status(env.status, c.status, e.status) != "active":
        raise ProbeError("Endpoint is disabled or archived.")
    return e, c, env


def _need(value: str | None, what: str) -> str:
    from app.adapters.base import ProbeError

    if not value:
        raise ProbeError(f"A {what} is required.")
    return value


class RetentionReadTask(_Replying):
    name = "datacore.retention.read"
    payload_model = RetentionPayload
    required_permission = "retention.read"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, RetentionPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import redis_retention, retention
        from app.adapters.base import ProbeError

        assert isinstance(payload, RetentionPayload)
        if payload.op not in READS:
            raise ProbeError("Unknown operation.")
        t, _, db, _ = _setup(payload, manage=False)
        p = payload
        if p.op == "pg_list":
            return retention.pg_list(t, db)
        if p.op == "ch_list":
            return retention.ch_list(t, db)
        if p.op == "pg_preview":
            return retention.pg_preview(
                t, db, _need(p.schema_name, "schema"), _need(p.table, "table"), p.cutoff
            )
        if p.op == "pg_upcoming":
            return retention.pg_create(
                t, db, _need(p.schema_name, "schema"), _need(p.table, "table"),
                _need(p.interval, "interval"), p.count, True, "datacore-retention",
            )  # fmt: skip
        if p.op == "redis_coverage":
            return redis_retention.coverage(t, p.redis_db, p.match or "*", p.separator)
        if p.op == "redis_delete_preview":
            return redis_retention.bulk_delete(
                t, p.redis_db, _need(p.match, "pattern"), p.max_keys or None, dry_run=True
            )
        if p.op == "redis_ttl_preview":
            return redis_retention.bulk_ttl(
                t, p.redis_db, _need(p.match, "pattern"), p.ttl_seconds, dry_run=True
            )
        return retention.ch_preview(t, db, _need(p.table, "table"), p.cutoff)


class RetentionChangeTask(_Replying):
    name = "datacore.retention.change"
    payload_model = RetentionPayload
    required_permission = "retention.manage"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, RetentionPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import redis_retention, retention
        from app.adapters.base import ProbeError

        assert isinstance(payload, RetentionPayload)
        p = payload
        if p.op not in CHANGES:
            raise ProbeError("Unknown operation.")
        t, _, db, env = _setup(p, manage=True)
        self._use_approval(p, env)
        app_name = f"datacore-retention-{p.job_id.hex[:12]}"
        if p.op == "redis_ttl":
            return self._redis_ttl(p, t, env, redis_retention)
        if p.op == "redis_delete":
            return self._redis_delete(p, t, env, redis_retention)
        table = _need(p.table, "table")
        detail: dict[str, Any] = {
            "database": db, "schema": p.schema_name, "table": table, "op": p.op,
            "action": p.action, "cutoff": p.cutoff, "partitions": p.partitions,
            "interval": p.interval, "count": p.count or None,
        }  # fmt: skip
        try:
            if p.op == "pg_apply":
                out = retention.pg_apply(
                    t, db, _need(p.schema_name, "schema"), table, _need(p.cutoff, "cutoff"),
                    _need(p.action, "action"), p.partitions, app_name,
                )  # fmt: skip
            elif p.op == "pg_create":
                out = retention.pg_create(
                    t, db, _need(p.schema_name, "schema"), table,
                    _need(p.interval, "interval"), p.count, False, app_name,
                )  # fmt: skip
            else:
                out = retention.ch_apply(
                    t, db, table, _need(p.cutoff, "cutoff"), _need(p.action, "action"),
                    p.partitions,
                )  # fmt: skip
        except ProbeError as exc:
            self._audit(p, env, "failure", {**detail, "error": exc.message})
            raise
        outcome = "success" if out["error"] is None else "failure"
        self._audit(p, env, outcome, {**detail, "results": out["results"], "error": out["error"]})
        return out

    def _use_approval(self, p: RetentionPayload, env: Any) -> None:
        """Uses up the approved request (committed) before anything changes, where needed."""
        from app.adapters.base import ProbeError
        from app.core.db import sync_sessions
        from app.modules.approvals import service as approvals
        from app.modules.approvals.plans import retention_kind, retention_plan

        with sync_sessions()() as session:
            try:
                approvals.use_sync(
                    session, p.actor(), p.approval_id, kind=retention_kind(p.op, p.action),
                    env=env, endpoint_id=p.endpoint_id,
                    plan=retention_plan(p.op, p.model_dump()), job_id=p.job_id,
                )  # fmt: skip
            except approvals.ApprovalError as exc:
                raise ProbeError(exc.message) from None

    def _redis_delete(self, p: RetentionPayload, t: Any, env: Any, adapter: Any) -> Any:
        from app.adapters.base import ProbeError

        detail = {"db": p.redis_db, "match": p.match, "max_keys": p.max_keys}
        try:
            out = adapter.bulk_delete(
                t, p.redis_db, _need(p.match, "pattern"), p.max_keys or None, dry_run=False
            )
        except ProbeError as exc:
            self._audit(p, env, "failure", {**detail, "error": exc.message})
            raise
        self._audit(p, env, "success", {**detail, "matched": out["matched"],
                                         "deleted": out["deleted"]})  # fmt: skip
        return out

    def _redis_ttl(self, p: RetentionPayload, t: Any, env: Any, adapter: Any) -> Any:
        from app.adapters.base import ProbeError

        detail = {"db": p.redis_db, "match": p.match, "ttl_seconds": p.ttl_seconds}
        try:
            out = adapter.bulk_ttl(
                t, p.redis_db, _need(p.match, "pattern"), p.ttl_seconds, dry_run=False
            )
        except ProbeError as exc:
            self._audit(p, env, "failure", {**detail, "error": exc.message})
            raise
        counts = {k: out[k] for k in ("matched", "without_ttl", "applied", "skipped", "truncated")}
        self._audit(p, env, "success", {**detail, **counts})
        return out

    def _audit(self, p: RetentionPayload, env: Any, outcome: str, detail: dict[str, Any]) -> None:
        from app.core.db import sync_sessions
        from app.modules.audit.service import AuditInput, record_event

        action = {
            "pg_create": "retention.partition.create",
            "redis_ttl": "retention.redis.ttl",
            "redis_delete": "retention.redis.delete",
        }.get(p.op, f"retention.partition.{p.action}")
        with sync_sessions()() as session:
            record_event(
                session,
                AuditInput(
                    actor=p.actor(),
                    action=action,
                    outcome=outcome,  # type: ignore[arg-type]
                    target=f"endpoint:{p.endpoint_id}",
                    environment_id=env.id,
                    job_id=p.job_id,
                    request_id=p.request_id,
                    detail=detail,
                ),
            )
            session.commit()


retention_read = celery_app.register_task(RetentionReadTask())
retention_change = celery_app.register_task(RetentionChangeTask())


# ---------------------------------------------------------------- policies (Phase 11b)


class PolicyRunPayload(JobPayload):
    policy_id: UUID
    endpoint_id: UUID


class PolicyRunTask(_Replying):
    """ "Run now" for one policy. The runner re-checks everything again for the requester."""

    name = "datacore.retention.policy_run"
    payload_model = PolicyRunPayload
    required_permission = "retention.manage"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, PolicyRunPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters.base import ProbeError
        from app.core.db import sync_sessions
        from app.modules.retention.models import RetentionPolicy
        from app.modules.retention.runner import run_policy

        assert isinstance(payload, PolicyRunPayload)
        with sync_sessions()() as session:
            pol = session.get(RetentionPolicy, payload.policy_id)
            if pol is None or pol.endpoint_id != payload.endpoint_id:
                raise ProbeError("Policy not found.")
        return run_policy(
            payload.policy_id, "manual", payload.actor_id, payload.job_id, payload.request_id
        )


class PolicySweepPayload(JobPayload):
    job_id: UUID = Field(default_factory=uuid4)
    actor_id: UUID | None = None
    actor_kind: str = "system"


class PolicySweepTask(DataCoreTask):
    """Hourly: runs every active policy not run in the last 20 hours, one at a time, and
    marks runs left "running" by a lost worker as interrupted. System actor only; each run
    acts with its policy owner's current rights (runner)."""

    name = "datacore.retention.policies"
    required_permission = None
    payload_model = PolicySweepPayload

    def execute(self, payload: JobPayload) -> Any:
        import contextlib
        from datetime import UTC, datetime

        import redis

        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.retention.runner import due_policy_ids, mark_stuck, run_policy

        lock = redis.Redis.from_url(get_settings().redis_dsn()).lock(
            "datacore:retention_policies", timeout=4 * 3600, blocking=False
        )
        if not lock.acquire():
            return {"skipped": "already running"}
        states: dict[str, int] = {}
        try:
            now = datetime.now(UTC)
            with sync_sessions()() as session:
                interrupted = mark_stuck(session, now)
                ids = due_policy_ids(session, now)
            for pid in ids:
                try:
                    out = run_policy(pid, "schedule", None, uuid4())
                except ProbeError as exc:  # already running, or archived meanwhile
                    out = {"state": "skipped", "error": exc.message}
                states[out["state"]] = states.get(out["state"], 0) + 1
        finally:
            with contextlib.suppress(redis.RedisError):
                lock.release()
        log.info("retention_policies_done", extra={"states": states, "interrupted": interrupted})
        return {"states": states, "interrupted": interrupted}


retention_policy_run = celery_app.register_task(PolicyRunTask())
retention_policies = celery_app.register_task(PolicySweepTask())
