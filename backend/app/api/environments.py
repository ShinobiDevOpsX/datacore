"""Environments, clusters and endpoints (Phase 3a). Permission checks live in the service;
every route requires a fully authenticated session."""

import asyncio
from collections.abc import Awaitable
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.core.logging import request_id_var
from app.modules.environments import service as envs
from app.modules.environments.models import Cluster, Endpoint, Environment
from app.workers.celery_app import celery_app
from app.workers.models import Job

router = APIRouter(tags=["environments"])

Status = Literal["active", "disabled", "archived"]
Engine = Literal["postgresql", "clickhouse", "redis", "kafka", "redpanda"]


class SecretRef(BaseModel):
    project: str = Field(min_length=1, max_length=128)
    environment: str = Field(min_length=1, max_length=64)
    path: str = Field(min_length=1, max_length=256)
    key: str = Field(min_length=1, max_length=128)


class EndpointOut(BaseModel):
    id: UUID
    cluster_id: UUID
    name: str
    host: str
    port: int
    role: str
    tls_mode: str
    database: str | None
    username: str | None
    admin_port: int | None
    superusers: list[str] | None
    sasl_mechanism: str | None
    changes_allowed: bool
    status: str
    effective_status: str
    engine_version: str | None
    health_status: str
    health_detail: str | None
    health_checked_at: datetime | None
    can_manage: bool
    can_test: bool
    has_secret: bool
    # Only for actors who may manage the endpoint. A reference (path), never a value.
    secret_ref: SecretRef | None
    manage_username: str | None
    manage_secret_ref: SecretRef | None


class ClusterOut(BaseModel):
    id: UUID
    environment_id: UUID
    name: str
    engine: str
    description: str
    status: str
    effective_status: str
    can_manage: bool
    endpoints: list[EndpointOut]


class SecretScope(BaseModel):
    project: str = Field(min_length=1, max_length=128)
    environment: str = Field(min_length=1, max_length=64)
    path: str = Field(default="/", min_length=1, max_length=512)


class EnvironmentOut(BaseModel):
    id: UUID
    name: str
    slug: str
    description: str
    is_production: bool
    # Shown to people who manage the environment or its connections; a location, never a value.
    secret_scope: SecretScope | None = None
    # Only organization-wide environment managers may set it (KI-139).
    can_set_secret_scope: bool = False
    status: str
    sort_order: int
    can_manage: bool
    can_add_clusters: bool
    cluster_count: int
    endpoint_count: int
    created_at: datetime


class EnvironmentDetailOut(EnvironmentOut):
    clusters: list[ClusterOut]


class EnvironmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str | None = Field(default=None, max_length=63)
    description: str = Field(default="", max_length=2000)
    is_production: bool = False
    sort_order: int = Field(default=100, ge=0, le=10000)
    secret_scope: SecretScope | None = None


class EnvironmentPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    slug: str | None = Field(default=None, max_length=63)
    description: str | None = Field(default=None, max_length=2000)
    is_production: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=10000)
    secret_scope: SecretScope | None = None


class StatusIn(BaseModel):
    status: Status


class ClusterIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    engine: Engine
    description: str = Field(default="", max_length=2000)


class ClusterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    # Only between Kafka and Redpanda (same protocol); other engines are fixed.
    engine: Literal["kafka", "redpanda"] | None = None


Role = Literal["primary", "replica"]
Sasl = Literal["PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"]
Tls = Literal["disable", "require", "verify-full"]


class EndpointIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    role: Role = "primary"
    tls_mode: Tls = "disable"
    database: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    secret_ref: SecretRef | None = None
    manage_username: str | None = Field(default=None, max_length=128)
    manage_secret_ref: SecretRef | None = None
    admin_port: int | None = Field(default=None, ge=1, le=65535)
    superusers: list[str] | None = Field(default=None, max_length=100)
    sasl_mechanism: Sasl | None = None
    changes_allowed: bool = False


class EndpointPatch(BaseModel):
    """Only fields that are sent change; an explicit null clears an optional field."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    host: str | None = Field(default=None, min_length=1, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535)
    role: Role | None = None
    tls_mode: Tls | None = None
    database: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    secret_ref: SecretRef | None = None
    manage_username: str | None = Field(default=None, max_length=128)
    manage_secret_ref: SecretRef | None = None
    admin_port: int | None = Field(default=None, ge=1, le=65535)
    superusers: list[str] | None = Field(default=None, max_length=100)
    sasl_mechanism: Sasl | None = None
    changes_allowed: bool | None = None


async def _call[T](coro: Awaitable[T]) -> T:
    try:
        return await coro
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, {"code": "refused", "message": exc.message}
        ) from None


def _endpoint(v: envs.EndpointView) -> EndpointOut:
    e = v.endpoint
    return EndpointOut(
        id=e.id,
        cluster_id=e.cluster_id,
        name=e.name,
        host=e.host,
        port=e.port,
        role=e.role,
        tls_mode=e.tls_mode,
        database=e.database,
        username=e.username,
        admin_port=e.admin_port,
        superusers=e.superusers,
        sasl_mechanism=e.sasl_mechanism,
        changes_allowed=e.changes_allowed,
        status=e.status,
        effective_status=v.effective_status,
        engine_version=e.engine_version,
        health_status=e.health_status,
        health_detail=e.health_detail,
        health_checked_at=e.health_checked_at,
        can_manage=v.can_manage,
        can_test=v.can_test,
        has_secret=e.secret_ref is not None,
        secret_ref=SecretRef(**v.secret_ref) if v.secret_ref else None,
        manage_username=e.manage_username if v.can_manage else None,
        manage_secret_ref=SecretRef(**v.manage_secret_ref) if v.manage_secret_ref else None,
    )


def _cluster(v: envs.ClusterView) -> ClusterOut:
    c = v.cluster
    return ClusterOut(
        id=c.id,
        environment_id=c.environment_id,
        name=c.name,
        engine=c.engine,
        description=c.description,
        status=c.status,
        effective_status=v.effective_status,
        can_manage=v.can_manage,
        endpoints=[_endpoint(e) for e in v.endpoints],
    )


def _env_fields(v: envs.EnvironmentView) -> dict[str, Any]:
    e = v.environment
    return {
        "id": e.id,
        "name": e.name,
        "slug": e.slug,
        "description": e.description,
        "is_production": e.is_production,
        "status": e.status,
        "sort_order": e.sort_order,
        "secret_scope": e.secret_scope if v.can_see_secret_scope else None,
        "can_set_secret_scope": v.can_set_secret_scope,
        "can_manage": v.can_manage,
        "can_add_clusters": v.can_add_clusters,
        "cluster_count": v.cluster_count,
        "endpoint_count": v.endpoint_count,
        "created_at": e.created_at,
    }


async def _detail(db: DbDep, principal: PrincipalDep, env_id: UUID) -> EnvironmentDetailOut:
    v = await _call(envs.get_environment(db, principal.actor, env_id))
    return EnvironmentDetailOut(**_env_fields(v), clusters=[_cluster(c) for c in v.clusters])


def _given(model: BaseModel, *, keep_null: bool = False) -> dict[str, Any]:
    data = model.model_dump(exclude_unset=True)
    return data if keep_null else {k: v for k, v in data.items() if v is not None}


@router.get("/environments", response_model=list[EnvironmentOut])
async def list_environments(
    principal: PrincipalDep, db: DbDep, include_archived: bool = False
) -> list[EnvironmentOut]:
    views = await envs.list_environments(db, principal.actor, include_archived=include_archived)
    return [EnvironmentOut(**_env_fields(v)) for v in views]


@router.post("/environments", response_model=EnvironmentDetailOut, status_code=201)
async def create_environment(
    body: EnvironmentIn, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    env: Environment = await _call(
        envs.create_environment(db, principal.actor, **body.model_dump())
    )
    return await _detail(db, principal, env.id)


@router.get("/environments/{env_id}", response_model=EnvironmentDetailOut)
async def get_environment(env_id: UUID, principal: PrincipalDep, db: DbDep) -> EnvironmentDetailOut:
    return await _detail(db, principal, env_id)


@router.patch("/environments/{env_id}", response_model=EnvironmentDetailOut)
async def update_environment(
    env_id: UUID, body: EnvironmentPatch, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    await _call(envs.update_environment(db, principal.actor, env_id, _given(body)))
    return await _detail(db, principal, env_id)


@router.post("/environments/{env_id}/status", response_model=EnvironmentDetailOut)
async def environment_status(
    env_id: UUID, body: StatusIn, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    await _call(envs.set_environment_status(db, principal.actor, env_id, body.status))
    return await _detail(db, principal, env_id)


@router.post(
    "/environments/{env_id}/clusters", response_model=EnvironmentDetailOut, status_code=201
)
async def create_cluster(
    env_id: UUID, body: ClusterIn, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    await _call(envs.create_cluster(db, principal.actor, env_id, **body.model_dump()))
    return await _detail(db, principal, env_id)


@router.patch("/clusters/{cluster_id}", response_model=EnvironmentDetailOut)
async def update_cluster(
    cluster_id: UUID, body: ClusterPatch, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    c: Cluster = await _call(envs.update_cluster(db, principal.actor, cluster_id, _given(body)))
    return await _detail(db, principal, c.environment_id)


@router.post("/clusters/{cluster_id}/status", response_model=EnvironmentDetailOut)
async def cluster_status(
    cluster_id: UUID, body: StatusIn, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    c: Cluster = await _call(envs.set_cluster_status(db, principal.actor, cluster_id, body.status))
    return await _detail(db, principal, c.environment_id)


async def _env_of(db: DbDep, cluster_id: UUID) -> UUID:
    c = await db.get(Cluster, cluster_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cluster not found.")
    return c.environment_id


@router.post(
    "/clusters/{cluster_id}/endpoints", response_model=EnvironmentDetailOut, status_code=201
)
async def create_endpoint(
    cluster_id: UUID, body: EndpointIn, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    await _call(envs.create_endpoint(db, principal.actor, cluster_id, body.model_dump()))
    return await _detail(db, principal, await _env_of(db, cluster_id))


@router.patch("/endpoints/{endpoint_id}", response_model=EnvironmentDetailOut)
async def update_endpoint(
    endpoint_id: UUID, body: EndpointPatch, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    e: Endpoint = await _call(
        envs.update_endpoint(db, principal.actor, endpoint_id, _given(body, keep_null=True))
    )
    return await _detail(db, principal, await _env_of(db, e.cluster_id))


@router.post("/endpoints/{endpoint_id}/status", response_model=EnvironmentDetailOut)
async def endpoint_status(
    endpoint_id: UUID, body: StatusIn, principal: PrincipalDep, db: DbDep
) -> EnvironmentDetailOut:
    e: Endpoint = await _call(
        envs.set_endpoint_status(db, principal.actor, endpoint_id, body.status)
    )
    return await _detail(db, principal, await _env_of(db, e.cluster_id))


class JobOut(BaseModel):
    id: UUID
    type: str
    state: str
    error: str | None
    created_at: datetime
    finished_at: datetime | None


@router.post("/endpoints/{endpoint_id}/test", response_model=JobOut, status_code=202)
async def test_endpoint(endpoint_id: UUID, principal: PrincipalDep, db: DbDep) -> JobOut:
    """Queues a connection test on a worker; poll GET /jobs/{id}, then reload the endpoint."""
    actor = principal.actor
    job_id = await _call(envs.request_test(db, actor, endpoint_id, request_id_var.get()))
    payload = {
        "job_id": str(job_id),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        "endpoint_id": str(endpoint_id),
    }
    await asyncio.to_thread(celery_app.send_task, "datacore.endpoint.test", args=[payload])
    return await _job(db, principal, job_id)


async def _job(db: DbDep, principal: PrincipalDep, job_id: UUID) -> JobOut:
    job = await db.get(Job, job_id)
    # Only the employee who started a job can see it (IDOR).
    if job is None or job.actor_id != principal.actor.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found.")
    return JobOut(
        id=job.id,
        type=job.type,
        state=job.state,
        error=job.error,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: UUID, principal: PrincipalDep, db: DbDep) -> JobOut:
    return await _job(db, principal, job_id)


# ---- Permanent deletion (D-135) ------------------------------------------------------


class DeletePreviewOut(BaseModel):
    name: str
    is_production: bool
    approval: str  # none | single | dual
    clusters: int
    endpoints: int
    transfers: int
    transfers_shared: int
    sql_queries: int
    migration_stages: int
    migration_runs: int
    retention_policies: int
    access_grants: int
    running: list[str]


class DeleteIn(BaseModel):
    confirm: str = Field(max_length=100)
    reason: str | None = Field(default=None, max_length=2000)
    approval_id: UUID | None = None


@router.get("/environments/{env_id}/delete-preview", response_model=DeletePreviewOut)
async def delete_preview(env_id: UUID, principal: PrincipalDep, db: DbDep) -> DeletePreviewOut:
    from app.modules.approvals import service as approvals
    from app.modules.environments import deletion

    env = await _call(deletion.load_for_delete(db, principal.actor, env_id))
    found = await deletion.impact(db, env)
    mode = await approvals.mode_for(db, env, deletion.KIND)
    out = DeletePreviewOut(
        name=env.name, is_production=env.is_production, approval=mode, **found.__dict__
    )
    await db.rollback()  # releases the row lock
    return out


@router.post("/environments/{env_id}/delete")
async def delete_environment(
    env_id: UUID,
    body: DeleteIn,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    response: Response,
) -> dict[str, Any]:
    """Deletes the environment and everything in it. Needs organization-level
    environment.manage, the typed name and, where the environment's policy asks, an
    approval bound to exactly this deletion (production: dual by default)."""
    from app.api.engines import approval_gate, refused
    from app.modules.approvals import service as approvals
    from app.modules.environments import deletion

    env = await _call(deletion.load_for_delete(db, principal.actor, env_id))
    try:
        deletion.check_confirmation(env, body.confirm)
    except envs.Refused as exc:
        raise refused(exc.message) from None
    found = await deletion.impact(db, env)
    name = env.name
    if found.running:
        raise refused(
            f"Wait for, or cancel, what is running in {name} first: {', '.join(found.running)}."
        )
    plan = deletion.plan(env)
    gate = await approval_gate(
        db, principal.actor, settings, response,
        env=env, endpoint_id=None, kind=deletion.KIND, plan=plan,
        target=f"environment:{env.id}",
        summary=f"Delete environment {env.name} and everything in it"
        f" ({found.clusters} cluster(s), {found.endpoints} endpoint(s))",
        reason=body.reason, approval_id=body.approval_id, release=False,
    )  # fmt: skip
    if isinstance(gate, dict):
        return gate  # approval requested; nothing deleted
    if gate is not None:
        try:
            await approvals.aconsume(
                db, principal.actor, gate, kind=deletion.KIND, environment_id=env.id,
                endpoint_id=None, plan=plan,
            )  # fmt: skip
        except approvals.ApprovalError as exc:
            raise refused(exc.message) from None
    await _call(
        deletion.delete_environment(
            db, principal.actor, env, found, approval_ref=str(gate) if gate else None
        )
    )
    await db.commit()
    return {"deleted": True, "message": f"{name} was deleted."}
