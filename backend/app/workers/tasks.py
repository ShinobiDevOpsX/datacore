import contextlib
import logging
from datetime import UTC, datetime
from typing import Any, ClassVar
from uuid import UUID, uuid4

from pydantic import Field

from app.modules.access.authz import ScopePath
from app.workers.base import DataCoreTask, JobPayload
from app.workers.celery_app import celery_app

log = logging.getLogger("datacore.worker")


class PingTask(DataCoreTask):
    """System-only liveness task used to verify the worker pipeline end to end."""

    name = "datacore.system.ping"
    required_permission = None

    def execute(self, payload: JobPayload) -> Any:
        return {"pong": str(payload.job_id)}


ping = celery_app.register_task(PingTask())


# ---------------------------------------------------------------- connectivity (Phase 3b)


def _set_job(job_id: UUID, state: str, error: str | None = None) -> None:
    from app.core.db import sync_sessions
    from app.workers.models import Job

    with sync_sessions()() as session:
        job = session.get(Job, job_id)
        if job is None:
            return
        job.state = state
        now = datetime.now(UTC)
        if state == "running":
            job.started_at, job.attempts = now, job.attempts + 1
        else:
            job.finished_at, job.error = now, error
        session.commit()


def endpoint_scope_of(endpoint_id: UUID) -> ScopePath:
    """The endpoint's scope, looked up fresh at execution time."""
    from app.core.db import sync_sessions
    from app.modules.environments.models import Cluster, Endpoint
    from app.modules.environments.service import endpoint_scope

    with sync_sessions()() as session:
        e = session.get(Endpoint, endpoint_id)
        c = session.get(Cluster, e.cluster_id) if e else None
        if e is None or c is None:
            raise PermissionError("endpoint not found")
        return endpoint_scope(c, e)


class EndpointTestPayload(JobPayload):
    endpoint_id: UUID


class EndpointTestTask(DataCoreTask):
    """Manual connection test. Permission and endpoint state are re-checked here, at
    execution time, not only when the API queued it (SEC §8)."""

    name = "datacore.endpoint.test"
    required_permission = "connection.test"
    payload_model = EndpointTestPayload

    def scope_for(self, payload: JobPayload) -> ScopePath:
        assert isinstance(payload, EndpointTestPayload)
        return endpoint_scope_of(payload.endpoint_id)

    def run(self, *args: Any, **kwargs: Any) -> Any:
        raw = args[0] if args else kwargs
        job_id = UUID(str(raw["job_id"]))
        _set_job(job_id, "running")
        try:
            result = super().run(*args, **kwargs)
        except Exception as exc:
            from app.modules.access.authz import PermissionDenied

            safe = (
                "Not permitted."
                if isinstance(exc, (PermissionDenied, PermissionError))
                else "The job failed."
            )
            log.warning("endpoint_test_refused", extra={"reason": type(exc).__name__})
            _set_job(job_id, "failed", safe)
            return {"state": "failed"}
        _set_job(job_id, "succeeded")
        return result

    def execute(self, payload: JobPayload) -> Any:
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.environments.connectivity import check_endpoint

        assert isinstance(payload, EndpointTestPayload)
        with sync_sessions()() as session:
            out = check_endpoint(
                session, get_settings(), payload.endpoint_id, payload.actor(), manual=True
            )
        return {"health": out.health}


class SweepPayload(JobPayload):
    # Beat sends the same arguments every time; each run gets its own job id.
    job_id: UUID = Field(default_factory=uuid4)
    actor_id: UUID | None = None
    actor_kind: str = "system"


class HealthSweepTask(DataCoreTask):
    """Scheduled health check of every active endpoint (D-043). System actor only."""

    name = "datacore.endpoint.health_sweep"
    required_permission = None
    payload_model = SweepPayload

    def execute(self, payload: JobPayload) -> Any:
        import redis

        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.environments.connectivity import (
            active_endpoint_ids,
            check_endpoint,
            collect_figures,
            purge_figures,
        )

        settings = get_settings()
        lock = redis.Redis.from_url(settings.redis_dsn()).lock(
            "datacore:health_sweep", timeout=settings.health_interval_seconds, blocking=False
        )
        if not lock.acquire():
            return {"skipped": "already running"}
        counts: dict[str, int] = {}
        try:
            with sync_sessions()() as session:
                ids = active_endpoint_ids(session)
            for endpoint_id in ids:
                with sync_sessions()() as session:
                    out = check_endpoint(
                        session, settings, endpoint_id, payload.actor(), manual=False
                    )
                counts[out.health] = counts.get(out.health, 0) + 1
                if out.health == "healthy":
                    # Dashboard figures (D-091); a failure here never affects health.
                    with sync_sessions()() as session:
                        collect_figures(session, settings, endpoint_id)
            with sync_sessions()() as session:
                purge_figures(session)
        finally:
            with contextlib.suppress(redis.RedisError):
                lock.release()
        log.info("health_sweep_done", extra={"counts": counts})
        return counts


endpoint_test = celery_app.register_task(EndpointTestTask())
health_sweep = celery_app.register_task(HealthSweepTask())


# ---------------------------------------------------------------- PostgreSQL reads (Phase 4a)


class EngineReadPayload(JobPayload):
    endpoint_id: UUID
    op: str
    params: dict[str, str] = Field(default_factory=dict)


PostgresReadPayload = EngineReadPayload  # name kept for existing imports


def _catalog(engine: str) -> Any:
    if engine == "postgresql":
        from app.adapters import postgres_catalog

        return postgres_catalog
    if engine == "redis":
        from app.adapters import redis_catalog

        return redis_catalog
    if engine == "kafka":
        from app.adapters import kafka_catalog

        return kafka_catalog
    from app.adapters import clickhouse_catalog

    return clickhouse_catalog


class EngineReadTask(DataCoreTask):
    """Read-only catalog/monitoring query for an interactive page (D-052). The permission
    depends on the operation and is re-checked here, at execution time. Subclasses set the
    engine; its catalog module provides `OPS` (each with `.permission`) and `run`."""

    abstract = True
    engine: ClassVar[str] = ""
    label: ClassVar[str] = ""
    payload_model = EngineReadPayload
    required_permission = "environment.read"  # replaced per operation in revalidate()

    def scope_for(self, payload: JobPayload) -> ScopePath:
        assert isinstance(payload, EngineReadPayload)
        return endpoint_scope_of(payload.endpoint_id)

    def revalidate(self, payload: JobPayload) -> None:
        from app.modules.access.authz import authorize

        assert isinstance(payload, EngineReadPayload)
        op = _catalog(self.engine).OPS.get(payload.op)
        if op is None:
            raise PermissionError("unknown operation")
        actor = payload.actor()
        authorize(actor, op.permission, self.scope_for(payload), self.load_grants(actor))

    def run(self, *args: Any, **kwargs: Any) -> Any:
        from app.adapters.base import ProbeError
        from app.core import rpc
        from app.core.config import get_settings
        from app.integrations.secrets import SecretUnavailable
        from app.modules.access.authz import PermissionDenied

        raw = args[0] if args else kwargs
        settings = get_settings()
        try:
            body = {"ok": True, **super().run(*args, **kwargs)}
        except (PermissionDenied, PermissionError):
            body = {"ok": False, "code": "forbidden", "message": "Not permitted."}
        except (ProbeError, SecretUnavailable) as exc:
            body = {"ok": False, "code": "unavailable", "message": exc.message}
        except Exception:
            log.exception("engine_read_failed", extra={"engine": self.engine})
            body = {"ok": False, "code": "failed", "message": "The request failed."}
        rpc.reply(settings, str(raw["job_id"]), body)
        return {"ok": body["ok"]}

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.audit.service import AuditInput, record_event
        from app.modules.environments.connectivity import (
            build_target,
            forget_secret,
            load_endpoint,
        )
        from app.modules.environments.service import effective_status

        assert isinstance(payload, EngineReadPayload)
        catalog = _catalog(self.engine)
        settings = get_settings()
        with sync_sessions()() as session:
            loaded = load_endpoint(session, payload.endpoint_id, lock=False)
            if loaded is None:
                raise PermissionError("endpoint not found")
            e, c, env = loaded
            if c.engine not in self.accepts:
                raise ProbeError(f"This endpoint isn't {self.label}.")
            if effective_status(env.status, c.status, e.status) != "active":
                raise ProbeError("Endpoint is disabled or archived.")
            target, ref, secrets = build_target(settings, e, c)
            try:
                if self.engine in ("redis", "kafka"):
                    logins = (e.username, e.manage_username)
                    result: dict[str, Any] = catalog.run(target, payload.op, payload.params, logins)
                else:
                    result = catalog.run(target, payload.op, payload.params)
            except ProbeError:
                forget_secret(secrets, ref)
                raise
            spec = catalog.OPS[payload.op]
            if spec.permission.endswith(".monitor") or (
                getattr(spec, "audit_production", False) and env.is_production
            ):
                # Other people's query text, or production data, may hold sensitive
                # values: these views are audited.
                record_event(
                    session,
                    AuditInput(
                        actor=payload.actor(),
                        action=f"{self.prefix}.{payload.op}.view",
                        outcome="success",
                        target=f"endpoint:{e.id}",
                        environment_id=env.id,
                        request_id=payload.request_id,
                        detail=_view_detail(payload.params),
                    ),
                )
                session.commit()
        return result

    @property
    def prefix(self) -> str:
        return "postgres" if self.engine == "postgresql" else self.engine

    @property
    def accepts(self) -> tuple[str, ...]:
        """Cluster engines this task serves (Kafka's also serves Redpanda)."""
        return ("kafka", "redpanda") if self.engine == "kafka" else (self.engine,)


class PostgresReadTask(EngineReadTask):
    name = "datacore.postgres.read"
    engine = "postgresql"
    label = "PostgreSQL"


class ClickHouseReadTask(EngineReadTask):
    name = "datacore.clickhouse.read"
    engine = "clickhouse"
    label = "ClickHouse"


class RedisReadTask(EngineReadTask):
    name = "datacore.redis.read"
    engine = "redis"
    label = "Redis"


def _view_detail(params: dict[str, str]) -> dict[str, str] | None:
    """Audit detail for a view: the request parameters, with long keys shortened."""
    return {k: (v if len(v) <= 256 else v[:256] + "…") for k, v in params.items()} or None


class KafkaReadTask(EngineReadTask):
    name = "datacore.kafka.read"
    engine = "kafka"
    label = "Kafka or Redpanda"


clickhouse_read = celery_app.register_task(ClickHouseReadTask())
kafka_read = celery_app.register_task(KafkaReadTask())
redis_read = celery_app.register_task(RedisReadTask())
postgres_read = celery_app.register_task(PostgresReadTask())


# ---------------------------------------------------------------- PostgreSQL changes (Phase 4b)


def _admin(engine: str) -> Any:
    if engine == "postgresql":
        from app.adapters import postgres_admin

        return postgres_admin
    if engine == "redis":
        from app.adapters import redis_admin

        return redis_admin
    if engine == "kafka":
        from app.adapters import kafka_admin

        return kafka_admin
    from app.adapters import clickhouse_admin

    return clickhouse_admin


class PostgresChangePayload(JobPayload):
    endpoint_id: UUID
    op: str
    params: dict[str, Any] = Field(default_factory=dict)
    approval_id: UUID | None = None


class EngineChangeTask(DataCoreTask):
    """One change, answered over the request/reply channel (D-052). Re-checked here at
    execution time: permission, endpoint state, production block, management login.
    Every attempt that reaches the database is audited, success or failure (D-056).
    The engine's admin module provides PERMISSION, ALLOWED_ON_PRODUCTION,
    NEEDS_MANAGE_LOGIN, UNAUDITED, validate, apply, audit_detail. Where the environment's
    policy requires approval, the approved request is used up before connecting (D-097)."""

    abstract = True
    engine: ClassVar[str] = ""
    label: ClassVar[str] = ""
    payload_model = PostgresChangePayload
    required_permission = "environment.read"  # replaced per change in revalidate()

    def scope_for(self, payload: JobPayload) -> ScopePath:
        assert isinstance(payload, PostgresChangePayload)
        return endpoint_scope_of(payload.endpoint_id)

    def revalidate(self, payload: JobPayload) -> None:
        from app.modules.access.authz import authorize

        assert isinstance(payload, PostgresChangePayload)
        admin = _admin(self.engine)
        permission = admin.PERMISSION.get(payload.op)
        if permission is None:
            raise PermissionError("unknown change")
        actor = payload.actor()
        grants = self.load_grants(actor)
        for perm in (permission, *getattr(admin, "ALSO_NEEDS", {}).get(payload.op, ())):
            authorize(actor, perm, self.scope_for(payload), grants)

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
            log.exception("engine_change_failed", extra={"engine": self.engine})
            body = {"ok": False, "code": "failed", "message": "The change failed."}
        rpc.reply(get_settings(), str(raw["job_id"]), body)
        return {"ok": body["ok"]}  # never the password: Celery may keep task results

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.audit.service import AuditInput, record_event
        from app.modules.environments.connectivity import (
            build_target,
            forget_secret,
            load_endpoint,
        )
        from app.modules.environments.service import effective_status

        assert isinstance(payload, PostgresChangePayload)
        admin = _admin(self.engine)
        settings = get_settings()
        admin.validate(payload.op, payload.params)  # malformed requests never connect
        with sync_sessions()() as session:
            loaded = load_endpoint(session, payload.endpoint_id, lock=False)
            if loaded is None:
                raise PermissionError("endpoint not found")
            e, c, env = loaded
            if c.engine not in self.accepts:
                raise ProbeError(f"This endpoint isn't {self.label}.")
            if effective_status(env.status, c.status, e.status) != "active":
                raise ProbeError("Endpoint is disabled or archived.")
            if payload.op not in admin.ALLOWED_ON_PRODUCTION:
                self.use_approval(session, payload, env, e)
            manage = payload.op in admin.NEEDS_MANAGE_LOGIN or e.manage_username is not None
            if e.manage_username is None and e.changes_allowed:
                manage = False  # Kafka without SASL: an Admin allowed changes (D-067)
            target, ref, secrets = build_target(settings, e, c, manage=manage)
            protected = {x for x in (e.username, e.manage_username) if x}

            def audit(outcome: str, extra: dict[str, Any]) -> None:
                record_event(
                    session,
                    AuditInput(
                        actor=payload.actor(),
                        action=f"{self.prefix}.{payload.op}",
                        outcome=outcome,  # type: ignore[arg-type]
                        target=f"endpoint:{e.id}",
                        environment_id=env.id,
                        job_id=payload.job_id,
                        request_id=payload.request_id,
                        before=extra.pop("before", None),
                        detail={**admin.audit_detail(payload.op, payload.params), **extra},
                    ),
                )
                session.commit()

            audited = payload.op not in admin.UNAUDITED  # previews change nothing
            try:
                result = admin.apply(target, payload.op, payload.params, protected)
            except ProbeError as exc:
                if "connection failed" in exc.message:
                    forget_secret(secrets, ref)
                if audited:
                    audit("failure", {"error": exc.message})
                raise
            if audited:
                audit("success", {k: v for k, v in result.items() if k != "password"})
        result.pop("before", None)
        return result

    def use_approval(self, session: Any, payload: Any, env: Any, e: Any) -> None:
        """Refuses unless the policy needs no approval or the job carries an approved request
        for exactly this change by this actor. Marks it used (committed) before the change
        runs, so a failed change needs a new approval rather than a silent retry."""
        from app.adapters.base import ProbeError
        from app.modules.approvals import service as approvals
        from app.modules.approvals.plans import engine_kind, engine_plan

        kind = engine_kind(self.prefix, payload.op, payload.params)
        if approvals.mode_for_sync(session, env, kind) == "none":
            return
        if payload.approval_id is None:
            raise ProbeError("This change needs an approved request.")
        try:
            approvals.consume(
                session, payload.actor(), payload.approval_id, kind=kind,
                environment_id=env.id, endpoint_id=e.id,
                plan=engine_plan(self.prefix, payload.op, payload.params),
                job_id=payload.job_id,
            )  # fmt: skip
        except approvals.ApprovalError as exc:
            session.commit()  # keep the audited refusal
            raise ProbeError(exc.message) from None
        session.commit()

    @property
    def prefix(self) -> str:
        return "postgres" if self.engine == "postgresql" else self.engine

    @property
    def accepts(self) -> tuple[str, ...]:
        """Cluster engines this task serves (Kafka's also serves Redpanda)."""
        return ("kafka", "redpanda") if self.engine == "kafka" else (self.engine,)


class PostgresChangeTask(EngineChangeTask):
    name = "datacore.postgres.change"
    engine = "postgresql"
    label = "PostgreSQL"


class ClickHouseChangeTask(EngineChangeTask):
    name = "datacore.clickhouse.change"
    engine = "clickhouse"
    label = "ClickHouse"


class RedisChangeTask(EngineChangeTask):
    name = "datacore.redis.change"
    engine = "redis"
    label = "Redis"


postgres_change = celery_app.register_task(PostgresChangeTask())
clickhouse_change = celery_app.register_task(ClickHouseChangeTask())
redis_change = celery_app.register_task(RedisChangeTask())


class KafkaChangeTask(EngineChangeTask):
    name = "datacore.kafka.change"
    engine = "kafka"
    label = "Kafka or Redpanda"


kafka_change = celery_app.register_task(KafkaChangeTask())
