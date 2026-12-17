"""ClickHouse explorer and monitoring (Phase 5a). Read-only.

Like PostgreSQL: the API checks permission and endpoint state, then a worker re-checks and
connects (D-052)."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.adapters import clickhouse_admin as admin
from app.adapters.clickhouse_catalog import NAME_MAX, OPS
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

router = APIRouter(tags=["clickhouse"])

_CH_PERMISSIONS = (
    "clickhouse.read",
    "clickhouse.monitor",
    "clickhouse.query.cancel",
    "clickhouse.access.manage",
    "clickhouse.ttl.manage",
)


class ChEndpoint(BaseModel):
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


@router.get("/clickhouse/endpoints", response_model=list[ChEndpoint])
async def ch_endpoints(principal: PrincipalDep, db: DbDep) -> list[ChEndpoint]:
    rows = await envs.list_endpoints(
        db, principal.actor, engine="clickhouse", permissions=_CH_PERMISSIONS
    )
    return [
        ChEndpoint(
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


@router.post("/endpoints/{endpoint_id}/clickhouse/changes/{op}")
async def ch_change(
    endpoint_id: UUID,
    op: str,
    body: ChangeIn,
    response: Response,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Applies one change (or a TTL preview). The answer may hold a generated `password`:
    shown to the caller once, never stored or logged (D-056)."""
    response.headers["Cache-Control"] = "no-store"
    return await run_change(
        admin,
        engine="clickhouse",
        task="datacore.clickhouse.change",
        endpoint_id=endpoint_id,
        op=op,
        body=body,
        response=response,
        actor=principal.actor,
        db=db,
        settings=settings,
    )


@router.get("/endpoints/{endpoint_id}/clickhouse/{op}")
async def ch_read(
    endpoint_id: UUID,
    op: str,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    database: str | None = Query(default=None, max_length=NAME_MAX),
    table: str | None = Query(default=None, max_length=NAME_MAX),
    hours: str | None = Query(default=None, max_length=2),
    user: str | None = Query(default=None, max_length=NAME_MAX),
    failed: str | None = Query(default=None, max_length=1),
) -> dict[str, Any]:
    spec = OPS.get(op)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown operation.")
    given = {
        k: v
        for k, v in (
            ("database", database),
            ("table", table),
            ("hours", hours),
            ("user", user),
            ("failed", failed),
        )
        if v
    }
    allowed = set(spec.params) | set(spec.optional)
    if not set(spec.params) <= set(given) or not set(given) <= allowed:
        raise refused(f"Needs: {', '.join(sorted(spec.params)) or 'nothing'}.")
    actor = principal.actor  # read before endpoint_for ends the transaction
    try:
        await envs.endpoint_for(
            db, actor, endpoint_id, engine="clickhouse", permission=spec.permission
        )
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None
    return await ask_worker(
        settings,
        "datacore.clickhouse.read",
        job_payload(actor, endpoint_id, op, given),
        spec.permission,
    )
