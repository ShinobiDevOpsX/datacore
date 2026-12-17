"""PostgreSQL explorer and monitoring (Phase 4a). Read-only.

The API never connects to the managed database: it checks permission and endpoint state,
then asks a worker over the request/reply channel (D-052), which re-checks and connects."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.adapters import postgres_admin as admin
from app.adapters.postgres_catalog import OPS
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

router = APIRouter(tags=["postgres"])


class PgEndpoint(BaseModel):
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
    # Which postgres.* permissions the caller holds on this endpoint (the UI hides the rest;
    # the server enforces them regardless).
    permissions: list[str]
    has_manage_login: bool
    # Why changes other than query cancellation aren't possible here, if they aren't.
    changes_blocked: str | None


_PG_PERMISSIONS = (
    "postgres.read",
    "postgres.monitor",
    "postgres.query.cancel",
    "postgres.role.manage",
    "postgres.privilege.manage",
)


@router.get("/postgres/endpoints", response_model=list[PgEndpoint])
async def pg_endpoints(principal: PrincipalDep, db: DbDep) -> list[PgEndpoint]:
    rows = await envs.list_endpoints(
        db, principal.actor, engine="postgresql", permissions=_PG_PERMISSIONS
    )
    return [
        PgEndpoint(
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


@router.post("/endpoints/{endpoint_id}/postgres/changes/{op}")
async def pg_change(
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
        engine="postgresql",
        task="datacore.postgres.change",
        endpoint_id=endpoint_id,
        op=op,
        body=body,
        response=response,
        actor=principal.actor,
        db=db,
        settings=settings,
    )


@router.get("/endpoints/{endpoint_id}/postgres/{op}")
async def pg_read(
    endpoint_id: UUID,
    op: str,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    database: str | None = Query(default=None, max_length=63),
    schema: str | None = Query(default=None, max_length=63),
    table: str | None = Query(default=None, max_length=63),
) -> dict[str, Any]:
    spec = OPS.get(op)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown operation.")
    given = {k: v for k, v in (("database", database), ("schema", schema), ("table", table)) if v}
    needed = set(spec.params) | ({"database"} if spec.per_database else set())
    if set(given) != needed:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            {"code": "refused", "message": f"Needs: {', '.join(sorted(needed)) or 'nothing'}."},
        )
    actor = principal.actor  # read before endpoint_for ends the transaction
    try:
        await envs.endpoint_for(
            db, actor, endpoint_id, engine="postgresql", permission=spec.permission
        )
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None
    return await ask_worker(
        settings,
        "datacore.postgres.read",
        job_payload(actor, endpoint_id, op, given),
        spec.permission,
    )
