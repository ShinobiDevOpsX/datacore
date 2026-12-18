"""Deleting an environment permanently, with everything in it (D-135).

What goes: its clusters and endpoints and every record that points at them (transfers in
either direction, SQL history, migration stages and their runs, retention policies and
runs, monitoring data, Grafana links), its approval policies, and access grants scoped to
the environment or anything inside it. What stays: the audit log (append-only, the record
of what happened, including this deletion) and approval requests, which keep their
history with the environment link cleared.

Organization-level only, typed-name confirmation, refused while a job runs there, and an
approval where the environment's policy asks for one (production: dual by default)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.access.authz import Actor
from app.modules.access.models import AccessGrant
from app.modules.access.service import ORG_SCOPE, encode_scope
from app.modules.approvals.models import ApprovalRequest
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.environments.models import Cluster, Endpoint, Environment
from app.modules.environments.service import (
    NotFound,
    Refused,
    _access,
    env_scope,
)
from app.modules.migrations.models import ACTIVE_STATES, MigrationRun, MigrationStage
from app.modules.retention.models import RetentionPolicy, RetentionPolicyRun
from app.modules.sql.models import SqlQuery
from app.modules.transfers.models import Transfer

KIND = "environment_delete"


def plan(env: Environment) -> dict[str, Any]:
    """What an approval for this deletion is bound to."""
    return {"op": "delete_environment", "environment_id": str(env.id), "name": env.name}


@dataclass
class Impact:
    clusters: int = 0
    endpoints: int = 0
    transfers: int = 0
    transfers_shared: int = 0  # with another environment: they disappear from its history too
    sql_queries: int = 0
    migration_stages: int = 0
    migration_runs: int = 0
    retention_policies: int = 0
    access_grants: int = 0
    running: list[str] = field(default_factory=list)


def _grant_filter(env_id: UUID) -> Any:
    prefix = encode_scope(env_scope(env_id))
    return or_(AccessGrant.scope_path == prefix, AccessGrant.scope_path.startswith(prefix + "/"))


async def _ids(db: AsyncSession, env_id: UUID) -> tuple[list[UUID], list[UUID]]:
    clusters = list(
        (await db.execute(select(Cluster.id).where(Cluster.environment_id == env_id))).scalars()
    )
    endpoints = list(
        (await db.execute(select(Endpoint.id).where(Endpoint.cluster_id.in_(clusters)))).scalars()
        if clusters
        else []
    )
    return clusters, endpoints


async def _count(db: AsyncSession, stmt: Any) -> int:
    return int((await db.execute(stmt)).scalar_one() or 0)


async def impact(db: AsyncSession, env: Environment) -> Impact:
    clusters, eps = await _ids(db, env.id)
    out = Impact(clusters=len(clusters), endpoints=len(eps))
    out.access_grants = await _count(
        db, select(func.count()).select_from(AccessGrant).where(_grant_filter(env.id))
    )
    if not eps:
        return out
    either = or_(Transfer.source_endpoint_id.in_(eps), Transfer.target_endpoint_id.in_(eps))
    out.transfers = await _count(db, select(func.count()).select_from(Transfer).where(either))
    out.transfers_shared = await _count(
        db,
        select(func.count())
        .select_from(Transfer)
        .where(either)
        .where(
            or_(Transfer.source_environment_id != env.id, Transfer.target_environment_id != env.id)
        ),
    )
    out.sql_queries = await _count(
        db, select(func.count()).select_from(SqlQuery).where(SqlQuery.endpoint_id.in_(eps))
    )
    stages = select(MigrationStage.id).where(MigrationStage.endpoint_id.in_(eps))
    out.migration_stages = await _count(
        db,
        select(func.count()).select_from(MigrationStage).where(MigrationStage.endpoint_id.in_(eps)),
    )
    out.migration_runs = await _count(
        db, select(func.count()).select_from(MigrationRun).where(MigrationRun.stage_id.in_(stages))
    )
    policies = select(RetentionPolicy.id).where(RetentionPolicy.endpoint_id.in_(eps))
    out.retention_policies = await _count(
        db,
        select(func.count())
        .select_from(RetentionPolicy)
        .where(RetentionPolicy.endpoint_id.in_(eps)),
    )

    running: list[str] = []
    n = await _count(
        db,
        select(func.count())
        .select_from(Transfer)
        .where(either, Transfer.state.in_(("queued", "running"))),
    )
    if n:
        running.append(f"{n} transfer(s)")
    n = await _count(
        db,
        select(func.count())
        .select_from(SqlQuery)
        .where(SqlQuery.endpoint_id.in_(eps), SqlQuery.state == "running"),
    )
    if n:
        running.append(f"{n} SQL quer{'y' if n == 1 else 'ies'}")
    n = await _count(
        db,
        select(func.count())
        .select_from(MigrationRun)
        .where(MigrationRun.stage_id.in_(stages), MigrationRun.state.in_(ACTIVE_STATES)),
    )
    if n:
        running.append(f"{n} migration run(s)")
    n = await _count(
        db,
        select(func.count())
        .select_from(RetentionPolicyRun)
        .where(RetentionPolicyRun.policy_id.in_(policies), RetentionPolicyRun.state == "running"),
    )
    if n:
        running.append(f"{n} retention run(s)")
    out.running = running
    return out


async def load_for_delete(db: AsyncSession, actor: Actor, env_id: UUID) -> Environment:
    """The environment, locked, for someone allowed to delete it (organization level)."""
    a = await _access(db, actor)
    env = await db.get(Environment, env_id, with_for_update=True)
    if env is None or not a.can("environment.read", env_scope(env.id)):
        raise NotFound("Environment not found.")
    a.require("environment.manage", ORG_SCOPE)
    return env


def check_confirmation(env: Environment, confirm: str) -> None:
    if confirm.strip() != env.name:
        raise Refused(f"Type the environment's name, {env.name}, to confirm.")


async def delete_environment(
    db: AsyncSession,
    actor: Actor,
    env: Environment,
    found: Impact,
    *,
    approval_ref: str | None,
) -> None:
    """Removes the environment and everything in it in this transaction. The caller has
    loaded it with `load_for_delete`, checked the confirmation and any approval, and
    commits."""
    if found.running:
        raise Refused(
            f"Wait for, or cancel, what is running in {env.name} first: {', '.join(found.running)}."
        )
    env_id, name = env.id, env.name
    clusters, eps = await _ids(db, env_id)
    if eps:
        stages = select(MigrationStage.id).where(MigrationStage.endpoint_id.in_(eps))
        await db.execute(delete(MigrationRun).where(MigrationRun.stage_id.in_(stages)))
        await db.execute(delete(MigrationStage).where(MigrationStage.endpoint_id.in_(eps)))
        await db.execute(delete(RetentionPolicy).where(RetentionPolicy.endpoint_id.in_(eps)))
        await db.execute(
            delete(Transfer).where(
                or_(Transfer.source_endpoint_id.in_(eps), Transfer.target_endpoint_id.in_(eps))
            )
        )
        await db.execute(delete(SqlQuery).where(SqlQuery.endpoint_id.in_(eps)))
        await db.execute(delete(Endpoint).where(Endpoint.id.in_(eps)))
    if clusters:
        await db.execute(delete(Cluster).where(Cluster.id.in_(clusters)))
    await db.execute(delete(AccessGrant).where(_grant_filter(env_id)))
    await db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.environment_id == env_id)
        .values(environment_id=None)
    )
    await db.execute(delete(Environment).where(Environment.id == env_id))
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action="environment.delete",
            outcome="success",
            target=f"environment:{env_id}",
            environment_id=env_id,
            approval_ref=approval_ref,
            before={
                "name": name,
                "is_production": env.is_production,
                "clusters": found.clusters,
                "endpoints": found.endpoints,
                "transfers": found.transfers,
                "sql_queries": found.sql_queries,
                "migration_stages": found.migration_stages,
                "migration_runs": found.migration_runs,
                "retention_policies": found.retention_policies,
                "access_grants": found.access_grants,
            },
        ),
    )
