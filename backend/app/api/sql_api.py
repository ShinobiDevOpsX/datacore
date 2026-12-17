"""SQL workspace (Phase 8a, D-071): read-only queries on PostgreSQL and ClickHouse.

The API checks `sql.query` (and `sql.query.production` on production) and hands the query
to the `worker-sql` service, which checks again, runs it read-only with limits, records
history and the audit event, and replies with the result. Results are never stored."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.adapters.base import ProbeError
from app.adapters.sql_workspace import (
    MAX_ROWS,
    MAX_TIMEOUT,
    check_write,
)
from app.api.engines import RPC_TIMEOUT, approval_needed, ask_worker, refused
from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.core.logging import request_id_var
from app.modules.approvals import service as approvals
from app.modules.approvals.plans import sql_kind, sql_plan
from app.modules.environments import service as envs
from app.modules.environments.models import Environment
from app.modules.sql import plan
from app.modules.sql.models import MAX_QUERY_BYTES, SqlQuery
from app.workers.sql_tasks import NO_MANAGE_LOGIN

router = APIRouter(tags=["sql"])

ENGINES = ("postgresql", "clickhouse")
_PERMISSIONS = ("sql.query", "sql.query.production", "sql.write")


class SqlEndpoint(BaseModel):
    id: UUID
    name: str
    engine: str
    host: str
    port: int
    database: str | None
    effective_status: str
    cluster_name: str
    environment_id: UUID
    environment_name: str
    is_production: bool
    can_query: bool
    # Only for actors with sql.write: whether writes can run here, and if not, why.
    can_write: bool
    write_blocked: str | None
    # Approval writes need here under the environment's policy (destructive ones may need
    # more): none, single or dual (D-097).
    write_approval: str = "none"


class SqlDefaults(BaseModel):
    row_limit: int
    timeout_seconds: int
    max_rows: int
    max_timeout_seconds: int


@router.get("/sql/defaults", response_model=SqlDefaults)
async def sql_defaults(principal: PrincipalDep, settings: SettingsDep) -> SqlDefaults:
    """The workspace's starting row limit and timeout, set on the Settings page (16c)."""
    return SqlDefaults(
        row_limit=min(settings.default_result_limit, MAX_ROWS),
        timeout_seconds=min(settings.query_timeout_seconds, MAX_TIMEOUT),
        max_rows=MAX_ROWS,
        max_timeout_seconds=MAX_TIMEOUT,
    )


@router.get("/sql/endpoints", response_model=list[SqlEndpoint])
async def sql_endpoints(principal: PrincipalDep, db: DbDep) -> list[SqlEndpoint]:
    """Endpoints the actor may query (production ones only with the production permission)."""
    rows = await envs.list_endpoints(db, principal.actor, engine=ENGINES, permissions=_PERMISSIONS)
    out = []
    policy: dict[UUID, str] = {}
    for r in rows:
        if "sql.query" not in r.permissions:
            continue
        prod = r.environment.is_production
        writer = "sql.write" in r.permissions
        blocked = None if not writer or r.endpoint.manage_username else NO_MANAGE_LOGIN
        if writer and prod and "sql.query.production" not in r.permissions:
            blocked = "Writes on production need the production query permission too."
        if r.environment.id not in policy:
            policy[r.environment.id] = await approvals.mode_for(db, r.environment, "sql_write")
        out.append(
            SqlEndpoint(
                id=r.endpoint.id,
                name=r.endpoint.name,
                engine=r.cluster.engine,
                host=r.endpoint.host,
                port=r.endpoint.port,
                database=r.endpoint.database,
                effective_status=r.effective_status,
                cluster_name=r.cluster.name,
                environment_id=r.environment.id,
                environment_name=r.environment.name,
                is_production=prod,
                can_query=r.effective_status == "active"
                and (not prod or "sql.query.production" in r.permissions),
                can_write=writer and blocked is None and r.effective_status == "active",
                write_blocked=blocked,
                write_approval=policy[r.environment.id],
            )
        )
    return out


class QueryIn(BaseModel):
    endpoint_id: UUID
    sql: str = Field(min_length=1)
    database: str | None = Field(default=None, min_length=1, max_length=128)
    # Left out: the defaults set on the Settings page (16c).
    row_limit: int | None = Field(default=None, ge=1, le=MAX_ROWS)
    timeout_seconds: int | None = Field(default=None, ge=1, le=MAX_TIMEOUT)
    # Chosen by the page so it can cancel while the query runs; a used ID is refused.
    query_id: UUID | None = None
    # Writes (Phase 8b): the token from the preview and the typed confirmation phrase.
    mode: Literal["read", "write"] = "read"
    plan_token: str | None = Field(default=None, max_length=200)
    confirm: str | None = Field(default=None, max_length=300)
    approval_id: UUID | None = None


def ep_actor(actor: Any) -> UUID:
    if actor.id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return UUID(str(actor.id))


class PreviewIn(BaseModel):
    endpoint_id: UUID
    sql: str = Field(min_length=1)
    database: str | None = Field(default=None, min_length=1, max_length=128)


async def _writable(db: Any, actor: Any, endpoint_id: UUID) -> Any:
    if actor.id is None:  # writes are bound to a person
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    ep = await _usable(db, actor, endpoint_id, "sql.write")
    if ep.is_production:
        await _usable(db, actor, endpoint_id, "sql.query.production")
    if not ep.has_manage_login:
        raise refused(NO_MANAGE_LOGIN)
    return ep


async def _engine_and_db(
    db: Any, endpoint_id: UUID, database: str | None
) -> tuple[str, str | None]:
    from app.modules.environments.models import Cluster, Endpoint

    e = await db.get(Endpoint, endpoint_id)
    c = await db.get(Cluster, e.cluster_id) if e else None
    if e is None or c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    engine, default_db = c.engine, e.database
    await db.rollback()
    return engine, database or default_db


@router.post("/sql/write/preview")
async def preview_write(
    body: PreviewIn, response: Response, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """What a write statement would do, and the phrase to type to run it. Nothing runs and
    the server isn't contacted: the guard works on the text."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    if len(body.sql.encode()) > MAX_QUERY_BYTES:
        raise refused("Queries are limited to 20 KB.")
    ep = await _writable(db, actor, body.endpoint_id)
    engine, database = await _engine_and_db(db, body.endpoint_id, body.database)
    try:
        wp = check_write(body.sql, engine)
    except ProbeError as exc:
        raise refused(exc.message) from None
    secret = settings.secret_key.get_secret_value()
    return {
        "statement": wp.statement,
        "destructive": wp.destructive,
        "reasons": list(wp.reasons),
        "database": database,
        "environment_name": ep.environment_name,
        "confirm_phrase": plan.phrase(wp.statement, wp.destructive, ep.environment_name),
        "plan_token": plan.issue(secret, ep_actor(actor), body.endpoint_id, database, body.sql),
        "expires_in": plan.TTL_SECONDS,
        "transactional": engine == "postgresql",
        "approval": await _approval_mode(db, ep, wp.destructive),
    }


async def _approval_mode(db: Any, ep: Any, destructive: bool) -> dict[str, str]:
    env = await db.get(Environment, ep.environment_id)
    kind = sql_kind(destructive)
    mode = await approvals.mode_for(db, env, kind)
    await db.rollback()
    return {"kind": kind, "mode": mode}


class WriteRequestIn(PreviewIn):
    reason: str = Field(min_length=5, max_length=1000)


@router.post("/sql/write/request", status_code=202)
async def request_write(
    body: WriteRequestIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Asks for approval of exactly this statement, where the policy requires it (D-097)."""
    actor = principal.actor
    if len(body.sql.encode()) > MAX_QUERY_BYTES:
        raise refused("Queries are limited to 20 KB.")
    ep = await _writable(db, actor, body.endpoint_id)
    engine, database = await _engine_and_db(db, body.endpoint_id, body.database)
    try:
        wp = check_write(body.sql, engine)
    except ProbeError as exc:
        raise refused(exc.message) from None
    label = ep.label
    first = " ".join(body.sql.split())
    try:
        req = await approvals.request_approval(
            db, actor, kind=sql_kind(wp.destructive), environment_id=ep.environment_id,
            endpoint_id=body.endpoint_id, target=label + (f" / {database}" if database else ""),
            summary=f"{wp.statement}: {first[:200]}{'…' if len(first) > 200 else ''}",
            plan=sql_plan(engine, database, body.sql, wp.statement, wp.destructive),
            reason=body.reason,
        )  # fmt: skip
    except approvals.ApprovalError as exc:
        await db.rollback()
        raise refused(exc.message) from None
    await db.commit()
    await approvals.notify_approvers(db, settings, req)
    return {"approval": {"id": str(req.id), "state": req.state, "required": req.required}}


async def _usable(db: Any, actor: Any, endpoint_id: UUID, permission: str) -> Any:
    try:
        return await envs.endpoint_for(
            db, actor, endpoint_id, engine=ENGINES, permission=permission
        )
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None


@router.post("/sql/queries")
async def run_query(
    body: QueryIn, response: Response, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor  # before endpoint_for ends the transaction
    row_limit = body.row_limit or min(settings.default_result_limit, MAX_ROWS)
    timeout = body.timeout_seconds or min(settings.query_timeout_seconds, MAX_TIMEOUT)
    if len(body.sql.encode()) > MAX_QUERY_BYTES:
        raise refused("Queries are limited to 20 KB.")
    ep = await _usable(db, actor, body.endpoint_id, "sql.query")
    if body.mode == "write":
        ep = await _writable(db, actor, body.endpoint_id)
        engine, database = await _engine_and_db(db, body.endpoint_id, body.database)
        if not body.plan_token or not plan.valid(
            settings.secret_key.get_secret_value(),
            body.plan_token,
            ep_actor(actor),
            body.endpoint_id,
            database,
            body.sql,
        ):
            raise refused("Preview the statement again: the confirmation doesn't match it.")
        try:
            wp = check_write(body.sql, engine)
        except ProbeError as exc:
            raise refused(exc.message) from None
        if body.confirm != plan.phrase(wp.statement, wp.destructive, ep.environment_name):
            raise refused("The typed confirmation doesn't match.")
        needed = await _approval_mode(db, ep, wp.destructive)
        if needed["mode"] != "none":
            if body.approval_id is None:
                raise approval_needed(needed["kind"], needed["mode"])
            try:
                await approvals.check_usable(
                    db, actor, body.approval_id, kind=needed["kind"],
                    environment_id=ep.environment_id, endpoint_id=body.endpoint_id,
                    plan=sql_plan(engine, database, body.sql, wp.statement, wp.destructive),
                )  # fmt: skip
            except approvals.ApprovalError as exc:
                await db.rollback()
                raise refused(exc.message) from None
            await db.rollback()
    elif ep.is_production:
        await _usable(db, actor, body.endpoint_id, "sql.query.production")
    if body.query_id is not None and await db.get(SqlQuery, body.query_id) is not None:
        raise refused("That query ID was already used.")
    payload = {
        "job_id": str(body.query_id or uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        "endpoint_id": str(body.endpoint_id),
        "sql": body.sql,
        "database": body.database,
        "row_limit": row_limit,
        "timeout": timeout,
        "mode": body.mode,
        "plan": body.plan_token,
        "confirm": body.confirm,
        "approval_id": str(body.approval_id) if body.approval_id else None,
    }
    permission = "sql.write" if body.mode == "write" else "sql.query"
    return await ask_worker(settings, "datacore.sql.query", payload, permission, wait=timeout + 20)


@router.post("/sql/queries/{query_id}/cancel")
async def cancel_query(
    query_id: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    actor = principal.actor  # before endpoint_for ends the transaction
    q = await db.get(SqlQuery, query_id)
    if q is None or q.actor_id != actor.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Query not found.")
    if q.state != "running":
        raise refused("That query has already finished.")
    endpoint_id = q.endpoint_id
    await _usable(db, actor, endpoint_id, "sql.query")
    payload = {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        "query_id": str(query_id),
    }
    return await ask_worker(settings, "datacore.sql.cancel", payload, "sql.query", RPC_TIMEOUT)


class HistoryOut(BaseModel):
    id: UUID
    endpoint_id: UUID
    engine: str
    mode: str
    database: str | None
    query_text: str
    state: str
    row_count: int | None
    truncated: bool
    duration_ms: int | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None


@router.get("/sql/history", response_model=list[HistoryOut])
async def history(
    principal: PrincipalDep,
    db: DbDep,
    response: Response,
    endpoint_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    before: datetime | None = None,
) -> list[HistoryOut]:
    """The caller's own queries, newest first."""
    response.headers["Cache-Control"] = "no-store"
    stmt = select(SqlQuery).where(SqlQuery.actor_id == principal.actor.id)
    if endpoint_id is not None:
        stmt = stmt.where(SqlQuery.endpoint_id == endpoint_id)
    if before is not None:
        stmt = stmt.where(SqlQuery.started_at < before)
    rows = (await db.execute(stmt.order_by(SqlQuery.started_at.desc()).limit(limit))).scalars()
    return [HistoryOut.model_validate(r, from_attributes=True) for r in rows]
