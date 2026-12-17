"""Kafka / Redpanda explorer (Phase 7a) and changes (Phase 7b).

Like the other engines: the API checks permission and endpoint state, then a worker
re-checks and connects (D-052). Kafka and Redpanda endpoints share these routes."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.adapters import kafka_admin as admin
from app.adapters.kafka_catalog import OPS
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

router = APIRouter(tags=["kafka"])

ENGINES = ("kafka", "redpanda")
_KAFKA_PERMISSIONS = ("kafka.read", "kafka.topic.manage", "kafka.group.manage", "kafka.acl.manage")


class KafkaEndpoint(BaseModel):
    id: UUID
    name: str
    engine: str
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
    changes_allowed: bool
    changes_blocked: str | None


@router.get("/kafka/endpoints", response_model=list[KafkaEndpoint])
async def kafka_endpoints(principal: PrincipalDep, db: DbDep) -> list[KafkaEndpoint]:
    rows = await envs.list_endpoints(
        db, principal.actor, engine=ENGINES, permissions=_KAFKA_PERMISSIONS
    )
    return [
        KafkaEndpoint(
            id=r.endpoint.id,
            name=r.endpoint.name,
            engine=r.cluster.engine,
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
            changes_allowed=r.endpoint.changes_allowed,
            changes_blocked=changes_blocked(
                admin,
                r.environment.is_production,
                r.endpoint.manage_username is not None or r.endpoint.changes_allowed,
            ),
        )
        for r in rows
    ]


@router.post("/endpoints/{endpoint_id}/kafka/changes/{op}")
async def kafka_change(
    endpoint_id: UUID,
    op: str,
    body: ChangeIn,
    response: Response,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Applies one change, or returns a preview (`*_preview`)."""
    response.headers["Cache-Control"] = "no-store"
    return await run_change(
        admin,
        engine=ENGINES,
        task="datacore.kafka.change",
        endpoint_id=endpoint_id,
        op=op,
        body=body,
        response=response,
        actor=principal.actor,
        db=db,
        settings=settings,
    )


@router.get("/endpoints/{endpoint_id}/kafka/{op}")
async def kafka_read(
    endpoint_id: UUID,
    op: str,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    topic: str | None = Query(default=None, max_length=249),
    group: str | None = Query(default=None, max_length=255),
    internal: str | None = Query(default=None, max_length=1),
) -> dict[str, Any]:
    spec = OPS.get(op)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown operation.")
    given = {k: v for k, v in (("topic", topic), ("group", group), ("internal", internal)) if v}
    allowed = set(spec.params) | set(spec.optional)
    if not set(spec.params) <= set(given) or not set(given) <= allowed:
        raise refused(f"Needs: {', '.join(sorted(spec.params)) or 'nothing'}.")
    actor = principal.actor  # read before endpoint_for ends the transaction
    try:
        await envs.endpoint_for(db, actor, endpoint_id, engine=ENGINES, permission=spec.permission)
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None
    return await ask_worker(
        settings, "datacore.kafka.read", job_payload(actor, endpoint_id, op, given), spec.permission
    )
