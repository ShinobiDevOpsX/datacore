"""SQL workspace tasks (Phase 8a, D-071).

- `datacore.sql.query` runs on the `sql` queue (the `worker-sql` service), so a slow query
  never holds up explorer pages. Permission (`sql.query`, plus `sql.query.production` on
  production) and endpoint state are re-checked here; the query, its outcome and its text
  are recorded in history and the audit log; the result goes back to the API and is never
  stored.
- `datacore.sql.cancel` runs on the interactive queue and cancels the actor's own query.
- `datacore.sql.purge` (scheduled, system actor) deletes history older than the retention.
- `datacore.sql.reap` (scheduled, system actor) marks queries whose worker died as failed."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field

from app.modules.access.authz import ScopePath
from app.workers.base import DataCoreTask, JobPayload
from app.workers.celery_app import celery_app
from app.workers.tasks import endpoint_scope_of

log = logging.getLogger("datacore.worker")

ENGINES = ("postgresql", "clickhouse")


class SqlQueryPayload(JobPayload):
    endpoint_id: UUID
    sql: str = Field(min_length=1, max_length=20 * 1024)
    database: str | None = Field(default=None, max_length=128)
    row_limit: int = Field(ge=1, le=10000)
    timeout: int = Field(ge=1, le=300)
    mode: Literal["read", "write"] = "read"
    plan: str | None = Field(default=None, max_length=200)
    confirm: str | None = Field(default=None, max_length=300)
    approval_id: UUID | None = None


NO_MANAGE_LOGIN = "This endpoint has no management login, so write statements can't run on it."


def check_plan(
    settings: Any,
    payload: SqlQueryPayload,
    engine: str,
    environment: str,
    database: str | None,
    manage_username: str | None,
) -> None:
    """The write was previewed by this actor for exactly this query, endpoint and database,
    and confirmed with the phrase the preview asked for."""
    from app.adapters import sql_workspace
    from app.adapters.base import ProbeError
    from app.modules.sql import plan

    if manage_username is None:
        raise ProbeError(NO_MANAGE_LOGIN)
    if payload.actor_id is None or not plan.valid(
        settings.secret_key.get_secret_value(),
        payload.plan or "",
        payload.actor_id,
        payload.endpoint_id,
        database,
        payload.sql,
    ):
        raise ProbeError("Preview the statement again: the confirmation doesn't match it.")
    wp = sql_workspace.check_write(payload.sql, engine)
    if payload.confirm != plan.phrase(wp.statement, wp.destructive, environment):
        raise ProbeError("The typed confirmation doesn't match.")


def _use_approval(
    session: Any, payload: SqlQueryPayload, env: Any, e: Any, engine: str, database: str | None
) -> None:
    """Where the policy requires approval, uses up the approved request for exactly this
    statement before it runs (D-097)."""
    from app.adapters import sql_workspace
    from app.adapters.base import ProbeError
    from app.modules.approvals import service as approvals
    from app.modules.approvals.plans import sql_kind, sql_plan

    wp = sql_workspace.check_write(payload.sql, engine)
    kind = sql_kind(wp.destructive)
    if approvals.mode_for_sync(session, env, kind) == "none":
        return
    if payload.approval_id is None:
        raise ProbeError("This statement needs an approved request.")
    try:
        approvals.consume(
            session, payload.actor(), payload.approval_id, kind=kind, environment_id=env.id,
            endpoint_id=e.id,
            plan=sql_plan(engine, database, payload.sql, wp.statement, wp.destructive),
            job_id=payload.job_id,
        )  # fmt: skip
    except approvals.ApprovalError as exc:
        session.commit()
        raise ProbeError(exc.message) from None
    session.commit()


class SqlCancelPayload(JobPayload):
    query_id: UUID


class _Replying(DataCoreTask):
    """Replies to the waiting API request with the outcome (D-052)."""

    abstract = True
    acks_late = False  # a lost worker must not re-run a query nobody waits for any more
    reject_on_worker_lost = False
    required_permission = "sql.query"

    def scope_for(self, payload: JobPayload) -> ScopePath:
        return endpoint_scope_of(self.endpoint_of(payload))

    def endpoint_of(self, payload: JobPayload) -> UUID:
        raise NotImplementedError

    def run(self, *args: Any, **kwargs: Any) -> Any:
        from app.adapters.base import ProbeError
        from app.core import rpc
        from app.core.config import get_settings
        from app.integrations.secrets import SecretUnavailable
        from app.modules.access.authz import PermissionDenied

        raw = args[0] if args else kwargs
        try:
            body = {"ok": True, **super().run(*args, **kwargs)}
        except (PermissionDenied, PermissionError):
            body = {"ok": False, "code": "forbidden", "message": "Not permitted."}
        except (ProbeError, SecretUnavailable) as exc:
            body = {"ok": False, "code": "refused", "message": exc.message}
        except Exception:
            log.exception("sql_task_failed", extra={"task": self.name})
            body = {"ok": False, "code": "failed", "message": "The request failed."}
        rpc.reply(get_settings(), str(raw["job_id"]), body)
        return {"ok": body["ok"]}


def _load(session: Any, endpoint_id: UUID) -> Any:
    from app.adapters.base import ProbeError
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.environments.service import effective_status

    loaded = load_endpoint(session, endpoint_id, lock=False)
    if loaded is None:
        raise PermissionError("endpoint not found")
    e, c, env = loaded
    if c.engine not in ENGINES:
        raise ProbeError("The SQL workspace supports PostgreSQL and ClickHouse endpoints.")
    if effective_status(env.status, c.status, e.status) != "active":
        raise ProbeError("Endpoint is disabled or archived.")
    return e, c, env


class SqlQueryTask(_Replying):
    name = "datacore.sql.query"
    payload_model = SqlQueryPayload

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, SqlQueryPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from sqlalchemy.exc import IntegrityError

        from app.adapters import sql_workspace
        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.access.authz import authorize
        from app.modules.audit.service import AuditInput, record_event
        from app.modules.environments.connectivity import build_target, forget_secret
        from app.modules.sql.models import SqlQuery

        assert isinstance(payload, SqlQueryPayload)
        settings = get_settings()
        actor = payload.actor()
        with sync_sessions()() as session:
            e, c, env = _load(session, payload.endpoint_id)
            write = payload.mode == "write"
            if env.is_production:
                authorize(
                    actor,
                    "sql.query.production",
                    self.scope_for(payload),
                    self.load_grants(actor),
                )
            database = payload.database or e.database
            if write:
                authorize(actor, "sql.write", self.scope_for(payload), self.load_grants(actor))
                check_plan(settings, payload, c.engine, env.name, database, e.manage_username)
                _use_approval(session, payload, env, e, c.engine, database)
            q = SqlQuery(
                id=payload.job_id,
                actor_id=payload.actor_id,
                endpoint_id=e.id,
                environment_id=env.id,
                engine=c.engine,
                mode=payload.mode,
                database=database,
                query_text=payload.sql,
                query_sha256=hashlib.sha256(payload.sql.encode()).hexdigest(),
                state="running",
                truncated=False,
            )
            session.add(q)
            try:
                session.commit()
            except IntegrityError:
                raise ProbeError("That query ID was already used.") from None
            started = datetime.now(UTC)
            kind, ref, secrets = None, None, None
            extra_detail: dict[str, Any] = {}
            try:
                if write:
                    wp = sql_workspace.check_write(payload.sql, c.engine)
                    kind = wp.statement
                    extra_detail = {"destructive": wp.destructive, "reasons": list(wp.reasons)}
                else:
                    kind = sql_workspace.check_query(payload.sql, c.engine)  # before connecting
                target, ref, secrets = build_target(settings, e, c, manage=write)
                runner = sql_workspace.run_write if write else sql_workspace.run
                result = runner(
                    target,
                    c.engine,
                    payload.sql,
                    job_id=payload.job_id,
                    database=database,
                    row_limit=payload.row_limit,
                    timeout=payload.timeout,
                )
                q.state = "succeeded"
                q.row_count, q.truncated = result["row_count"], result["truncated"]
                q.duration_ms = result["duration_ms"]
                outcome, error = "success", None
            except ProbeError as exc:
                if secrets is not None and "connection failed" in exc.message:
                    forget_secret(secrets, ref)
                q.state = "cancelled" if "was cancelled" in exc.message else "failed"
                q.error = exc.message[:2000]
                q.duration_ms = int((datetime.now(UTC) - started).total_seconds() * 1000)
                outcome, error, result = "failure", exc.message, None
            q.finished_at = datetime.now(UTC)
            record_event(
                session,
                AuditInput(
                    actor=actor,
                    action="sql.write" if write else "sql.query",
                    outcome=outcome,  # type: ignore[arg-type]
                    target=f"endpoint:{e.id}",
                    environment_id=env.id,
                    job_id=payload.job_id,
                    request_id=payload.request_id,
                    detail={
                        "engine": c.engine,
                        "database": database,
                        "statement": kind,
                        "query": payload.sql,
                        "sha256": q.query_sha256,
                        "row_limit": payload.row_limit,
                        "timeout": payload.timeout,
                        "rows": q.row_count,
                        "truncated": q.truncated,
                        "duration_ms": q.duration_ms,
                        **extra_detail,
                        **(
                            {"affected_rows": result.get("affected_rows")}
                            if write and result
                            else {}
                        ),
                        **({"error": error[:1000]} if error else {}),
                    },
                ),
            )
            session.commit()
        if result is None:
            raise ProbeError(error or "The query failed.")
        return {"query_id": str(payload.job_id), **result}


class SqlCancelTask(_Replying):
    name = "datacore.sql.cancel"
    payload_model = SqlCancelPayload

    def endpoint_of(self, payload: JobPayload) -> UUID:
        from app.core.db import sync_sessions
        from app.modules.sql.models import SqlQuery

        assert isinstance(payload, SqlCancelPayload)
        with sync_sessions()() as session:
            q = session.get(SqlQuery, payload.query_id)
            # Own queries only: anyone else's is "not found", not "forbidden".
            if q is None or q.actor_id != payload.actor_id:
                raise PermissionError("query not found")
            return q.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import sql_workspace
        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.environments.connectivity import build_target
        from app.modules.sql.models import SqlQuery

        assert isinstance(payload, SqlCancelPayload)
        with sync_sessions()() as session:
            q = session.get(SqlQuery, payload.query_id)
            if q is None or q.actor_id != payload.actor_id:
                raise PermissionError("query not found")
            if q.state != "running":
                raise ProbeError("That query has already finished.")
            e, c, _env = _load(session, q.endpoint_id)
            target, _ref, _secrets = build_target(get_settings(), e, c)
            found = sql_workspace.cancel(target, q.engine, q.id, q.database)
        return {"message": "Cancel sent." if found else "The query had already finished."}


class SqlPurgePayload(JobPayload):
    job_id: UUID = Field(default_factory=uuid4)
    actor_id: UUID | None = None
    actor_kind: str = "system"


class SqlPurgeTask(DataCoreTask):
    """Deletes SQL history older than `sql_history_days` (D-071). System actor only."""

    name = "datacore.sql.purge"
    required_permission = None
    payload_model = SqlPurgePayload

    def execute(self, payload: JobPayload) -> Any:
        from sqlalchemy import delete

        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.settings.service import effective_sync
        from app.modules.sql.models import SqlQuery

        with sync_sessions()() as session:
            # The Settings page may have changed how long history is kept (16c).
            days = effective_sync(session, get_settings()).sql_history_days
            cutoff = datetime.now(UTC) - timedelta(days=days)
            res: Any = session.execute(delete(SqlQuery).where(SqlQuery.started_at < cutoff))
            n = res.rowcount
            session.commit()
        return {"deleted": n}


# Queries time out after at most 300 s; one still "running" long after that lost its worker.
STUCK_AFTER = timedelta(minutes=20)
STUCK_ERROR = (
    "The worker stopped before the query finished, so its result is unknown. DataCore marked"
    " it failed after 20 minutes. Check the database before running a write again."
)


def mark_stuck(session: Any, now: datetime) -> int:
    """Marks queries left "running" by a lost worker as failed (KI-060)."""
    from sqlalchemy import update

    from app.modules.sql.models import SqlQuery

    res: Any = session.execute(
        update(SqlQuery)
        .where(SqlQuery.state == "running")
        .where(SqlQuery.started_at < now - STUCK_AFTER)
        .values(state="failed", finished_at=now, error=STUCK_ERROR)
    )
    session.commit()
    return int(res.rowcount or 0)


class SqlReapTask(DataCoreTask):
    """Every 10 minutes: marks SQL queries whose worker died as failed (KI-060). System
    actor only; changes DataCore's own history, never a managed database."""

    name = "datacore.sql.reap"
    required_permission = None
    payload_model = SqlPurgePayload

    def execute(self, payload: JobPayload) -> Any:
        from app.core.db import sync_sessions

        with sync_sessions()() as session:
            return {"marked_failed": mark_stuck(session, datetime.now(UTC))}


sql_query = celery_app.register_task(SqlQueryTask())
sql_cancel = celery_app.register_task(SqlCancelTask())
sql_purge = celery_app.register_task(SqlPurgeTask())
sql_reap = celery_app.register_task(SqlReapTask())
