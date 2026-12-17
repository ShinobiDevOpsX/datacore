"""Redis explorer and monitoring (Phase 6a) and changes (Phase 6b).

Like the other engines: the API checks permission and endpoint state, then a worker
re-checks and connects (D-052)."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.adapters import redis_admin as admin
from app.adapters.redis_catalog import KEY_MAX, OPS
from app.api.engines import (
    ChangeIn,
    ask_worker,
    changes_blocked,
    job_payload,
    refused,
    run_change,
)
from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.modules.environments import service as envs

router = APIRouter(tags=["redis"])

_REDIS_PERMISSIONS = (
    "redis.read",
    "redis.monitor",
    "redis.data.read",
    "redis.client.kill",
    "redis.data.write",
    "redis.acl.manage",
)


class RedisEndpoint(BaseModel):
    id: UUID
    name: str
    host: str
    port: int
    role: str
    engine_version: str | None
    health_status: str
    effective_status: str
    cluster_id: UUID
    cluster_name: str
    environment_id: UUID
    environment_name: str
    is_production: bool
    permissions: list[str]
    has_manage_login: bool
    changes_blocked: str | None


@router.get("/redis/endpoints", response_model=list[RedisEndpoint])
async def redis_endpoints(principal: PrincipalDep, db: DbDep) -> list[RedisEndpoint]:
    rows = await envs.list_endpoints(
        db, principal.actor, engine="redis", permissions=_REDIS_PERMISSIONS
    )
    return [
        RedisEndpoint(
            id=r.endpoint.id,
            name=r.endpoint.name,
            host=r.endpoint.host,
            port=r.endpoint.port,
            role=r.endpoint.role,
            engine_version=r.endpoint.engine_version,
            health_status=r.endpoint.health_status,
            effective_status=r.effective_status,
            cluster_id=r.cluster.id,
            cluster_name=r.cluster.name,
            environment_id=r.environment.id,
            environment_name=r.environment.name,
            is_production=r.environment.is_production,
            permissions=r.permissions,
            has_manage_login=r.endpoint.manage_username is not None,
            changes_blocked=changes_blocked(
                admin, r.environment.is_production, r.endpoint.manage_username is not None
            ),
        )
        for r in rows
    ]


@router.post("/endpoints/{endpoint_id}/redis/changes/{op}")
async def redis_change(
    endpoint_id: UUID,
    op: str,
    body: ChangeIn,
    response: Response,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Applies one change. The answer may hold a generated `password`: shown to the caller
    once, never stored or logged (D-056)."""
    response.headers["Cache-Control"] = "no-store"
    return await run_change(
        admin,
        engine="redis",
        task="datacore.redis.change",
        endpoint_id=endpoint_id,
        op=op,
        body=body,
        response=response,
        actor=principal.actor,
        db=db,
        settings=settings,
    )


@router.get("/endpoints/{endpoint_id}/redis/{op}")
async def redis_read(
    endpoint_id: UUID,
    op: str,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    db_index: str | None = Query(default=None, alias="db", max_length=3),
    match: str | None = Query(default=None, max_length=255),
    type: str | None = Query(default=None, max_length=10),
    cursor: str | None = Query(default=None, max_length=20),
    key: str | None = Query(default=None, max_length=KEY_MAX),
    key_hex: str | None = Query(default=None, max_length=2 * KEY_MAX),
    start: str | None = Query(default=None, max_length=10),
    after: str | None = Query(default=None, max_length=41),
) -> dict[str, Any]:
    spec = OPS.get(op)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown operation.")
    given = {
        k: v
        for k, v in (
            ("db", db_index),
            ("match", match),
            ("type", type),
            ("cursor", cursor),
            ("key", key),
            ("key_hex", key_hex),
            ("start", start),
            ("after", after),
        )
        if v
    }
    allowed = set(spec.params) | set(spec.optional) | ({"key", "key_hex"} if spec.key else set())
    if not set(given) <= allowed:
        raise refused(f"Unexpected parameters for {op}.")
    if spec.key and ("key" in given) == ("key_hex" in given):
        raise refused("Give the key as text or as hex.")
    actor = principal.actor  # read before endpoint_for ends the transaction
    try:
        await envs.endpoint_for(db, actor, endpoint_id, engine="redis", permission=spec.permission)
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None
    return await ask_worker(
        settings, "datacore.redis.read", job_payload(actor, endpoint_id, op, given), spec.permission
    )
