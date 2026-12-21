"""Monitoring dashboard (Phase 12a, D-090, D-091).

Health and small figures for endpoints the caller may monitor (`monitoring.read` on the
endpoint), background job status, and the service-to-database map. Figures are collected
by the scheduled health check; nothing here connects to a managed database. Queue and
worker status need `monitoring.read` organization-wide; failed or stuck runs are listed
only for endpoints in scope. Changing the service map needs `monitoring.manage`."""

import asyncio
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from redis.asyncio import Redis
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.engines import ask_worker, refused
from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.core.logging import request_id_var
from app.modules.access import service as access
from app.modules.access.authz import PermissionDenied
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.environments import service as envs
from app.modules.environments.models import Endpoint, Environment
from app.modules.migrations.models import Migration, MigrationRun, MigrationStage
from app.modules.monitoring.grafana import PanelLinkError, parse_panel_link
from app.modules.monitoring.models import (
    GRAFANA_SLOTS,
    LINK_KINDS,
    EndpointMetric,
    GrafanaPanel,
    MonitoringTarget,
    Service,
    ServiceLink,
)
from app.modules.retention.models import RetentionPolicy, RetentionPolicyRun
from app.modules.transfers.models import Transfer

router = APIRouter(tags=["monitoring"])

ENGINES = ("postgresql", "clickhouse", "redis", "kafka", "redpanda")
QUEUES = ("interactive", "celery", "sql", "transfer", "migration")
PROBLEM_WINDOW = timedelta(hours=24)
TRANSFER_SILENT = timedelta(minutes=10)
RUN_LONG = timedelta(hours=1)
RETENTION_LONG = timedelta(hours=3)
INSPECT_TIMEOUT = 1.0
# A broadcast inspect always waits INSPECT_TIMEOUT for replies, so callers share one result
# for this long instead of each paying a second and pinging every worker (14e load test).
WORKERS_TTL = 10.0
PROBLEMS_MAX = 50
HISTORY_MAX_HOURS = 48
ENGINE_PATH = {"redpanda": "kafka"}


class Watched(BaseModel):
    id: UUID
    environment_id: UUID
    environment: str
    is_production: bool
    cluster: str
    name: str
    label: str
    engine: str
    page: str
    status: str
    health: str
    health_detail: str | None
    checked_at: datetime | None
    version: str | None
    figures: dict[str, Any] | None = None
    figures_at: datetime | None = None
    figures_error: str | None = None
    prom_host: str | None = None
    prom_container: str | None = None


async def _watched(db: Any, actor: Any) -> tuple[dict[UUID, Watched], set[UUID]]:
    """Endpoints the actor may monitor, and those it may also manage the service map on."""
    rows = await envs.list_endpoints(
        db, actor, engine=ENGINES, permissions=("monitoring.read", "monitoring.manage")
    )
    out: dict[UUID, Watched] = {}
    manage: set[UUID] = set()
    for r in rows:
        if "monitoring.read" not in r.permissions:
            continue
        e, c, env = r.endpoint, r.cluster, r.environment
        out[e.id] = Watched(
            id=e.id,
            environment_id=env.id,
            environment=env.name,
            is_production=env.is_production,
            cluster=c.name,
            name=e.name,
            label=f"{env.name} / {c.name} / {e.name}",
            engine=c.engine,
            page=f"/{ENGINE_PATH.get(c.engine, c.engine)}/{e.id}",
            status=r.effective_status,
            health=e.health_status,
            health_detail=e.health_detail,
            checked_at=e.health_checked_at,
            version=e.engine_version,
        )
        if "monitoring.manage" in r.permissions:
            manage.add(e.id)
    return out, manage


async def _org_can(db: Any, actor: Any, permission: str, scope: Any = None) -> bool:
    try:
        if scope is None:
            await access.check(db, actor, permission)
        else:
            await access.check(db, actor, permission, scope)
    except PermissionDenied:
        return False
    return True


@router.get("/monitoring/endpoints", response_model=list[Watched])
async def monitoring_endpoints(principal: PrincipalDep, db: DbDep) -> list[Watched]:
    """Every endpoint in scope with its health and latest figures."""
    eps, _ = await _watched(db, principal.actor)
    if eps:
        newest = (
            select(
                EndpointMetric.endpoint_id.label("eid"),
                func.max(EndpointMetric.collected_at).label("at"),
            )
            .where(EndpointMetric.endpoint_id.in_(list(eps)))
            .group_by(EndpointMetric.endpoint_id)
            .subquery()
        )
        latest = (
            await db.execute(
                select(EndpointMetric).join(
                    newest,
                    (EndpointMetric.endpoint_id == newest.c.eid)
                    & (EndpointMetric.collected_at == newest.c.at),
                )
            )
        ).scalars()
        for m in latest:
            w = eps[m.endpoint_id]
            w.figures, w.figures_at, w.figures_error = m.figures or None, m.collected_at, m.error
        targets = await db.scalars(
            select(MonitoringTarget).where(MonitoringTarget.endpoint_id.in_(list(eps)))
        )
        for t in targets:
            eps[t.endpoint_id].prom_host, eps[t.endpoint_id].prom_container = t.host, t.container
    return sorted(eps.values(), key=lambda w: (w.environment, w.engine, w.label))


class FigurePoint(BaseModel):
    at: datetime
    figures: dict[str, Any]
    error: str | None


@router.get("/monitoring/endpoints/{eid}/figures", response_model=list[FigurePoint])
async def endpoint_figures(
    eid: UUID,
    principal: PrincipalDep,
    db: DbDep,
    hours: int = Query(default=24, ge=1, le=HISTORY_MAX_HOURS),
) -> list[FigurePoint]:
    eps, _ = await _watched(db, principal.actor)
    if eid not in eps:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    since = datetime.now(UTC) - timedelta(hours=hours)
    rows = (
        await db.scalars(
            select(EndpointMetric)
            .where(EndpointMetric.endpoint_id == eid, EndpointMetric.collected_at >= since)
            .order_by(EndpointMetric.collected_at)
        )
    ).all()
    return [FigurePoint(at=m.collected_at, figures=m.figures or {}, error=m.error) for m in rows]


# ------------------------------------------------------------------ background jobs


class QueueOut(BaseModel):
    name: str
    waiting: int | None


class WorkerOut(BaseModel):
    name: str
    queues: list[str]


class Problem(BaseModel):
    kind: Literal["transfer", "migration", "retention"]
    id: UUID
    title: str
    state: str
    stuck: bool
    error: str | None
    at: datetime | None
    page: str


class JobsOut(BaseModel):
    system: bool
    queues: list[QueueOut] | None = None
    workers: list[WorkerOut] | None = None
    last_health_check: datetime | None = None
    problems: list[Problem]


async def _queue_lengths(settings: Any) -> list[QueueOut]:
    client: Redis = Redis.from_url(settings.redis_dsn(), socket_connect_timeout=2)
    try:
        out = []
        for q in QUEUES:
            try:
                out.append(QueueOut(name=q, waiting=int(await client.llen(q))))
            except Exception:
                out.append(QueueOut(name=q, waiting=None))
        return out
    finally:
        await client.aclose()


def _inspect_workers() -> list[WorkerOut]:
    from app.workers.celery_app import celery_app

    try:
        replies = celery_app.control.inspect(timeout=INSPECT_TIMEOUT).active_queues() or {}
    except Exception:
        return []
    return sorted(
        (
            WorkerOut(name=host, queues=sorted(str(q.get("name")) for q in qs or []))
            for host, qs in replies.items()
        ),
        key=lambda w: w.name,
    )


_workers_cache: tuple[float, list[WorkerOut]] | None = None
_workers_lock = threading.Lock()


def _workers_shared() -> list[WorkerOut]:
    """Runs in a worker thread; one inspection at a time, the other callers reuse it."""
    global _workers_cache
    with _workers_lock:
        if _workers_cache and time.monotonic() - _workers_cache[0] < WORKERS_TTL:
            return _workers_cache[1]
        found = _inspect_workers()
        _workers_cache = (time.monotonic(), found)
        return found


async def _workers() -> list[WorkerOut]:
    return await asyncio.to_thread(_workers_shared)


def _clip(text: str | None) -> str | None:
    return text[:300] if text else None


async def _problems(db: Any, eps: dict[UUID, Watched]) -> list[Problem]:
    now = datetime.now(UTC)
    since = now - PROBLEM_WINDOW
    ids = list(eps)
    out: list[Problem] = []
    if not ids:
        return out
    transfers = (
        await db.scalars(
            select(Transfer)
            .where(Transfer.source_endpoint_id.in_(ids), Transfer.target_endpoint_id.in_(ids))
            .where(
                or_(
                    (Transfer.state == "failed") & (Transfer.finished_at >= since),
                    (Transfer.state == "running")
                    & (
                        func.coalesce(Transfer.heartbeat_at, Transfer.started_at)
                        < now - TRANSFER_SILENT
                    ),
                )
            )
            .order_by(Transfer.created_at.desc())
            .limit(PROBLEMS_MAX)
        )
    ).all()
    for t in transfers:
        stuck = t.state == "running"
        src, dst = eps[t.source_endpoint_id], eps[t.target_endpoint_id]
        out.append(
            Problem(
                kind="transfer",
                id=t.id,
                title=f"Transfer {src.name} → {dst.name}",
                state=t.state,
                stuck=stuck,
                error=_clip(t.error),
                at=t.heartbeat_at or t.started_at if stuck else t.finished_at,
                page="/transfers",
            )
        )
    migrations = (
        await db.execute(
            select(MigrationRun, Migration.name, Migration.version, MigrationStage.endpoint_id)
            .join(Migration, Migration.id == MigrationRun.migration_id)
            .join(MigrationStage, MigrationStage.id == MigrationRun.stage_id)
            .where(MigrationStage.endpoint_id.in_(ids))
            .where(
                or_(
                    MigrationRun.state.in_(("failed", "interrupted"))
                    & (MigrationRun.finished_at >= since),
                    (MigrationRun.state == "running") & (MigrationRun.started_at < now - RUN_LONG),
                )
            )
            .order_by(MigrationRun.created_at.desc())
            .limit(PROBLEMS_MAX)
        )
    ).all()
    for run, name, version, endpoint_id in migrations:
        stuck = run.state == "running"
        out.append(
            Problem(
                kind="migration",
                id=run.id,
                title=f"Migration {version} {name} on {eps[endpoint_id].name}",
                state=run.state,
                stuck=stuck,
                error=_clip(run.error),
                at=run.started_at if stuck else run.finished_at,
                page="/migrations",
            )
        )
    retention = (
        await db.execute(
            select(RetentionPolicyRun, RetentionPolicy.name, RetentionPolicy.endpoint_id)
            .join(RetentionPolicy, RetentionPolicy.id == RetentionPolicyRun.policy_id)
            .where(RetentionPolicy.endpoint_id.in_(ids))
            .where(
                or_(
                    RetentionPolicyRun.state.in_(("failed", "refused", "held", "interrupted"))
                    & (RetentionPolicyRun.finished_at >= since),
                    (RetentionPolicyRun.state == "running")
                    & (RetentionPolicyRun.started_at < now - RETENTION_LONG),
                )
            )
            .order_by(RetentionPolicyRun.started_at.desc())
            .limit(PROBLEMS_MAX)
        )
    ).all()
    for run, name, endpoint_id in retention:
        stuck = run.state == "running"
        out.append(
            Problem(
                kind="retention",
                id=run.id,
                title=f"Retention policy {name} on {eps[endpoint_id].name}",
                state=run.state,
                stuck=stuck,
                error=_clip(run.error),
                at=run.started_at if stuck else run.finished_at,
                page="/retention",
            )
        )
    epoch = datetime.min.replace(tzinfo=UTC)
    out.sort(key=lambda p: p.at or epoch, reverse=True)
    return out[:PROBLEMS_MAX]


@router.get("/monitoring/jobs", response_model=JobsOut)
async def monitoring_jobs(principal: PrincipalDep, db: DbDep, settings: SettingsDep) -> JobsOut:
    actor = principal.actor
    eps, _ = await _watched(db, actor)
    problems = await _problems(db, eps)
    system = await _org_can(db, actor, "monitoring.read")
    out = JobsOut(system=system, problems=problems)
    if system:
        out.last_health_check = await db.scalar(select(func.max(Endpoint.health_checked_at)))
        await db.rollback()
        out.queues, out.workers = await asyncio.gather(_queue_lengths(settings), _workers())
    return out


# ------------------------------------------------------------------ service map

_NAME = re.compile(r"^[^\x00-\x1f\x7f]+$")
_ENGINES_FOR = {
    "endpoint": ENGINES,
    "database": ("postgresql", "clickhouse"),
    "topic": ("kafka", "redpanda"),
    "consumer_group": ("kafka", "redpanda"),
    "redis_db": ("redis",),
}


class LinkOut(BaseModel):
    id: UUID
    endpoint_id: UUID
    endpoint: str
    engine: str
    environment_id: UUID
    environment: str
    is_production: bool
    page: str
    health: str
    kind: str
    name: str
    access: str


class ServiceOut(BaseModel):
    id: UUID
    name: str
    team: str | None
    description: str | None
    links: list[LinkOut]
    hidden_links: int | None
    can_manage: bool


class ServicesOut(BaseModel):
    can_create: bool
    services: list[ServiceOut]


def _text(v: str | None) -> str | None:
    v = (v or "").strip()
    if v and not _NAME.match(v):
        raise ValueError("Control characters aren't allowed.")
    return v or None


class ServiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    team: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("team", "description")
    @classmethod
    def _optional(cls, v: str | None) -> str | None:
        return _text(v)

    @field_validator("name")
    @classmethod
    def _required(cls, v: str) -> str:
        clean = _text(v)
        if not clean:
            raise ValueError("A name is required.")
        return clean


class LinkIn(BaseModel):
    endpoint_id: UUID
    kind: Literal["endpoint", "database", "topic", "consumer_group", "redis_db"]
    name: str = Field(default="", max_length=256)
    access: Literal["read", "write", "read_write"] = "read_write"

    @field_validator("name")
    @classmethod
    def _clean(cls, v: str) -> str:
        return _text(v) or ""


async def _require_manage(db: Any, actor: Any) -> None:
    await access.check(db, actor, "monitoring.manage")


async def _audit(db: Any, actor: Any, action: str, target: str, **detail: Any) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action=action,
            outcome="success",
            target=target,
            request_id=request_id_var.get(),
            detail=detail,
        ),
    )


@router.get("/monitoring/services", response_model=ServicesOut)
async def list_services(principal: PrincipalDep, db: DbDep) -> ServicesOut:
    actor = principal.actor
    eps, _ = await _watched(db, actor)
    org_read = await _org_can(db, actor, "monitoring.read")
    org_manage = await _org_can(db, actor, "monitoring.manage")
    services = (await db.scalars(select(Service).order_by(Service.name))).all()
    links = (await db.scalars(select(ServiceLink).order_by(ServiceLink.created_at))).all()
    by_service: dict[UUID, list[ServiceLink]] = {}
    for link in links:
        by_service.setdefault(link.service_id, []).append(link)
    out = []
    for s in services:
        mine = by_service.get(s.id, [])
        visible = [
            LinkOut(
                id=link.id,
                endpoint_id=link.endpoint_id,
                endpoint=eps[link.endpoint_id].label,
                engine=eps[link.endpoint_id].engine,
                environment_id=eps[link.endpoint_id].environment_id,
                environment=eps[link.endpoint_id].environment,
                is_production=eps[link.endpoint_id].is_production,
                page=eps[link.endpoint_id].page,
                health=eps[link.endpoint_id].health,
                kind=link.kind,
                name=link.name,
                access=link.access,
            )
            for link in mine
            if link.endpoint_id in eps
        ]
        if not visible and not org_read:
            continue
        out.append(
            ServiceOut(
                id=s.id,
                name=s.name,
                team=s.team,
                description=s.description,
                links=visible,
                hidden_links=len(mine) - len(visible) if org_read else None,
                can_manage=org_manage,
            )
        )
    return ServicesOut(can_create=org_manage, services=out)


async def _service(db: Any, sid: UUID) -> Service:
    s: Service | None = await db.get(Service, sid, with_for_update=True)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Service not found.")
    return s


@router.post("/monitoring/services", status_code=201)
async def create_service(body: ServiceIn, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    actor = principal.actor
    await _require_manage(db, actor)
    s = Service(id=uuid4(), name=body.name, team=body.team, description=body.description)
    db.add(s)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise refused("A service with this name already exists.") from None
    await _audit(db, actor, "monitoring.service.create", f"service:{s.id}", name=s.name)
    sid = s.id
    await db.commit()
    return {"id": str(sid)}


@router.patch("/monitoring/services/{sid}")
async def update_service(
    sid: UUID, body: ServiceIn, principal: PrincipalDep, db: DbDep
) -> Response:
    actor = principal.actor
    await _require_manage(db, actor)
    s = await _service(db, sid)
    before = {"name": s.name, "team": s.team, "description": s.description}
    s.name, s.team, s.description = body.name, body.team, body.description
    s.updated_at = datetime.now(UTC)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise refused("A service with this name already exists.") from None
    await _audit(
        db, actor, "monitoring.service.update", f"service:{sid}",
        before=before, after={"name": body.name, "team": body.team,
                              "description": body.description},
    )  # fmt: skip
    await db.commit()
    return Response(status_code=204)


@router.post("/monitoring/services/{sid}/delete")
async def delete_service(sid: UUID, principal: PrincipalDep, db: DbDep) -> Response:
    actor = principal.actor
    await _require_manage(db, actor)
    s = await _service(db, sid)
    count = await db.scalar(
        select(func.count()).select_from(ServiceLink).where(ServiceLink.service_id == sid)
    )
    name = s.name
    await db.delete(s)
    await _audit(db, actor, "monitoring.service.delete", f"service:{sid}", name=name, links=count)
    await db.commit()
    return Response(status_code=204)


@router.post("/monitoring/services/{sid}/links", status_code=201)
async def add_link(sid: UUID, body: LinkIn, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    actor = principal.actor
    await _require_manage(db, actor)
    eps, manage = await _watched(db, actor)
    e = eps.get(body.endpoint_id)
    if e is None or body.endpoint_id not in manage:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    if e.engine not in _ENGINES_FOR[body.kind]:
        raise refused(f"A {body.kind.replace('_', ' ')} can't be linked on a {e.engine} endpoint.")
    name = body.name
    if body.kind == "endpoint":
        name = ""
    elif not name:
        raise refused("A name is required.")
    elif body.kind == "redis_db" and not (name.isdigit() and 0 <= int(name) <= 255):
        raise refused("A Redis database is a number from 0 to 255.")
    s = await _service(db, sid)
    link = ServiceLink(
        id=uuid4(), service_id=s.id, endpoint_id=e.id, kind=body.kind, name=name,
        access=body.access,
    )  # fmt: skip
    db.add(link)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise refused("This service already has that link.") from None
    lid = link.id
    await _audit(
        db, actor, "monitoring.service.link.add", f"service:{sid}",
        link_id=str(lid), endpoint_id=str(e.id), kind=body.kind, name=name, access=body.access,
    )  # fmt: skip
    await db.commit()
    return {"id": str(lid)}


@router.post("/monitoring/services/{sid}/links/{lid}/delete")
async def remove_link(sid: UUID, lid: UUID, principal: PrincipalDep, db: DbDep) -> Response:
    actor = principal.actor
    await _require_manage(db, actor)
    _, manage = await _watched(db, actor)
    link = await db.get(ServiceLink, lid, with_for_update=True)
    if link is None or link.service_id != sid or link.endpoint_id not in manage:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found.")
    detail = {"link_id": str(lid), "endpoint_id": str(link.endpoint_id), "kind": link.kind,
              "name": link.name}  # fmt: skip
    await db.delete(link)
    await _audit(db, actor, "monitoring.service.link.remove", f"service:{sid}", **detail)
    await db.commit()
    return Response(status_code=204)


# ------------------------------------------------------------------ Prometheus (12b, D-093)

WAIT_PROM = 30
_LABEL_VALUE = r"^[A-Za-z0-9_.:@/-]{1,128}$"
PROM_MEASURES = (
    "cpu_percent", "memory_percent", "disk_percent", "load1", "container_cpu_cores",
    "container_memory_bytes", "exporter_up",
)  # fmt: skip


class ConfigOut(BaseModel):
    prometheus: bool
    # The address browsers open Grafana at (not a secret); None when not set up.
    grafana_url: str | None
    can_manage: bool


@router.get("/monitoring/config", response_model=ConfigOut)
async def monitoring_config(principal: PrincipalDep, db: DbDep, settings: SettingsDep) -> ConfigOut:
    return ConfigOut(
        prometheus=settings.prometheus_url is not None,
        grafana_url=settings.grafana_url,
        can_manage=await _org_can(db, principal.actor, "monitoring.manage"),
    )


def _prom_payload(actor: Any, **fields: Any) -> dict[str, Any]:
    return {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        **fields,
    }


async def _watched_one(db: Any, actor: Any, eid: UUID, manage: bool = False) -> Watched:
    eps, can = await _watched(db, actor)
    w = eps.get(eid)
    if w is None or (manage and eid not in can):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    return w


def _need_prometheus(settings: Any) -> None:
    if settings.prometheus_url is None:
        raise refused("Prometheus isn't configured for DataCore.")


@router.get("/monitoring/endpoints/{eid}/prometheus")
async def prometheus_now(
    eid: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    actor = principal.actor
    await _watched_one(db, actor, eid)
    _need_prometheus(settings)
    await db.rollback()
    return await ask_worker(
        settings, "datacore.monitoring.prometheus",
        _prom_payload(actor, endpoint_id=str(eid), op="now"), "monitoring.read", WAIT_PROM,
    )  # fmt: skip


@router.get("/monitoring/endpoints/{eid}/prometheus/range")
async def prometheus_range(
    eid: UUID,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    measure: str = Query(max_length=32),
    hours: int = Query(default=24, ge=1, le=HISTORY_MAX_HOURS),
) -> dict[str, Any]:
    actor = principal.actor
    if measure not in PROM_MEASURES:
        raise refused("Unknown measure.")
    await _watched_one(db, actor, eid)
    _need_prometheus(settings)
    await db.rollback()
    return await ask_worker(
        settings, "datacore.monitoring.prometheus",
        _prom_payload(actor, endpoint_id=str(eid), op="range", measure=measure, hours=hours),
        "monitoring.read", WAIT_PROM,
    )  # fmt: skip


@router.get("/monitoring/prometheus/labels")
async def prometheus_labels(
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    host: str | None = Query(default=None, max_length=128, pattern=_LABEL_VALUE),
) -> dict[str, Any]:
    actor = principal.actor
    await _require_manage(db, actor)
    _need_prometheus(settings)
    await db.rollback()
    return await ask_worker(
        settings, "datacore.monitoring.labels", _prom_payload(actor, host=host),
        "monitoring.manage", WAIT_PROM,
    )  # fmt: skip


class TargetIn(BaseModel):
    host: str = Field(max_length=128, pattern=_LABEL_VALUE)
    container: str | None = Field(default=None, max_length=128, pattern=_LABEL_VALUE)


@router.post("/monitoring/endpoints/{eid}/target")
async def set_target(eid: UUID, body: TargetIn, principal: PrincipalDep, db: DbDep) -> Response:
    actor = principal.actor
    await _require_manage(db, actor)
    await _watched_one(db, actor, eid, manage=True)
    t = await db.get(MonitoringTarget, eid, with_for_update=True)
    before = {"host": t.host, "container": t.container} if t else None
    if t is None:
        t = MonitoringTarget(endpoint_id=eid, host=body.host)
        db.add(t)
    t.host, t.container = body.host, body.container
    t.updated_by, t.updated_at = actor.id, datetime.now(UTC)
    await arecord_event(
        db,
        AuditInput(
            actor=actor, action="monitoring.target.set", outcome="success",
            target=f"endpoint:{eid}", request_id=request_id_var.get(), before=before,
            after={"host": body.host, "container": body.container},
        ),
    )  # fmt: skip
    await db.commit()
    return Response(status_code=204)


@router.post("/monitoring/endpoints/{eid}/target/delete")
async def clear_target(eid: UUID, principal: PrincipalDep, db: DbDep) -> Response:
    actor = principal.actor
    await _require_manage(db, actor)
    await _watched_one(db, actor, eid, manage=True)
    t = await db.get(MonitoringTarget, eid, with_for_update=True)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No mapping to remove.")
    before = {"host": t.host, "container": t.container}
    await db.delete(t)
    await _audit(db, actor, "monitoring.target.clear", f"endpoint:{eid}", before=before)
    await db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- Grafana panels (21)
# Panels are per environment: seeing them needs monitoring.read on the environment, and
# adding or removing them monitoring.manage there. Nothing here contacts Grafana: the
# browser loads the panels itself, with its own Grafana sign-in (D-149).

PANELS_PER_ENVIRONMENT = 40


class PanelOut(BaseModel):
    id: UUID
    slot: str
    title: str
    dashboard_uid: str
    dashboard_slug: str
    panel_id: int
    org_id: int | None
    variables: dict[str, list[str]]


class PanelsOut(BaseModel):
    can_manage: bool
    panels: list[PanelOut]


class PanelIn(BaseModel):
    environment_id: UUID
    slot: Literal["postgresql", "clickhouse", "redis", "kafka", "containers"]
    title: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2000)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        clean = _text(v)
        if not clean:
            raise ValueError("A title is required.")
        return clean


async def _panel_env(db: Any, actor: Any, env_id: UUID) -> tuple[Environment, bool]:
    """The environment, if the actor may see its panels, and whether it may change them.
    An environment the actor may not monitor is reported as not found."""
    env = await db.get(Environment, env_id)
    scope = envs.env_scope(env_id)
    if (
        env is None
        or env.status == "archived"
        or not await _org_can(db, actor, "monitoring.read", scope)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Environment not found.")
    return env, await _org_can(db, actor, "monitoring.manage", scope)


def _panel_out(p: GrafanaPanel) -> PanelOut:
    return PanelOut(
        id=p.id,
        slot=p.slot,
        title=p.title,
        dashboard_uid=p.dashboard_uid,
        dashboard_slug=p.dashboard_slug,
        panel_id=p.panel_id,
        org_id=p.org_id,
        variables=p.variables or {},
    )


@router.get("/monitoring/grafana/panels", response_model=PanelsOut)
async def list_panels(environment_id: UUID, principal: PrincipalDep, db: DbDep) -> PanelsOut:
    _, can_manage = await _panel_env(db, principal.actor, environment_id)
    rows = (
        (
            await db.execute(
                select(GrafanaPanel)
                .where(GrafanaPanel.environment_id == environment_id)
                .order_by(GrafanaPanel.position, GrafanaPanel.created_at)
            )
        )
        .scalars()
        .all()
    )
    return PanelsOut(can_manage=can_manage, panels=[_panel_out(p) for p in rows])


@router.post("/monitoring/grafana/panels", status_code=201, response_model=PanelOut)
async def add_panel(
    body: PanelIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> PanelOut:
    actor = principal.actor
    env, _ = await _panel_env(db, actor, body.environment_id)
    await access.check(db, actor, "monitoring.manage", envs.env_scope(env.id))
    if settings.grafana_url is None:
        raise refused("Grafana isn't configured for DataCore.")
    try:
        link = parse_panel_link(body.url, settings.grafana_url)
    except PanelLinkError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    count = await db.scalar(select(func.count()).where(GrafanaPanel.environment_id == env.id))
    if (count or 0) >= PANELS_PER_ENVIRONMENT:
        raise refused(f"An environment can have at most {PANELS_PER_ENVIRONMENT} panels.")
    panel = GrafanaPanel(
        id=uuid4(),
        environment_id=env.id,
        slot=body.slot,
        title=body.title,
        dashboard_uid=link.dashboard_uid,
        dashboard_slug=link.dashboard_slug,
        panel_id=link.panel_id,
        org_id=link.org_id,
        variables=link.variables,
        position=count or 0,
        created_by=actor.id,
    )
    db.add(panel)
    await _audit(
        db,
        actor,
        "monitoring.grafana_panel.add",
        f"environment:{env.id}",
        panel_id=str(panel.id),
        slot=body.slot,
        title=body.title,
        dashboard_uid=link.dashboard_uid,
        grafana_panel=link.panel_id,
    )
    await db.commit()
    return _panel_out(panel)


@router.post("/monitoring/grafana/panels/{pid}/delete")
async def remove_panel(pid: UUID, principal: PrincipalDep, db: DbDep) -> Response:
    actor = principal.actor
    panel = await db.get(GrafanaPanel, pid, with_for_update=True)
    if panel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Panel not found.")
    try:
        await _panel_env(db, actor, panel.environment_id)
    except HTTPException:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Panel not found.") from None
    await access.check(db, actor, "monitoring.manage", envs.env_scope(panel.environment_id))
    await db.delete(panel)
    await _audit(
        db,
        actor,
        "monitoring.grafana_panel.remove",
        f"environment:{panel.environment_id}",
        panel_id=str(pid),
        slot=panel.slot,
        title=panel.title,
    )
    await db.commit()
    return Response(status_code=204)


assert set(_ENGINES_FOR) == set(LINK_KINDS)
assert set(GRAFANA_SLOTS) == {"postgresql", "clickhouse", "redis", "kafka", "containers"}
