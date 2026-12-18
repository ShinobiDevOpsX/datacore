"""Data transfers (Phase 9a, D-075).

Plan → preview (the worker inspects both sides) → start with the preview's token (and the
typed phrase when a table is replaced) → the `worker-transfer` service copies in batches with
checkpoints; cancel and resume. Production is neither source nor destination until Phase 13.
Seeing a transfer needs `transfer.read` on both endpoints; acting on one needs
`transfer.create` on both. Every check is repeated by the worker.

Phase 9c: whole-database plans are expanded by the preview into the exact table list (only
that plan can start); incremental re-runs start from a finished transfer's recorded
high-water marks; endpoints of different engines go through the type mapping."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.adapters.base import ProbeError
from app.adapters.transfer_engine import check_filter
from app.api.engines import approval_gate, ask_worker, refused
from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.core.logging import request_id_var
from app.modules.approvals.plans import transfer_kind
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.environments import service as envs
from app.modules.environments.models import Cluster, Endpoint, Environment
from app.modules.transfers import plan as plans
from app.modules.transfers.models import Transfer
from app.modules.transfers.plan import TransferPlan
from app.workers.celery_app import celery_app
from app.workers.transfer_tasks import NO_MANAGE_LOGIN, resolve_db

router = APIRouter(tags=["transfers"])

ENGINES = ("postgresql", "clickhouse")
_PERMISSIONS = ("transfer.read", "transfer.create")


class TransferEndpoint(BaseModel):
    id: UUID
    name: str
    engine: str
    host: str
    port: int
    database: str | None
    cluster_name: str
    environment_id: UUID
    environment_name: str
    is_production: bool
    can_source: bool
    can_target: bool
    blocked: str | None


@router.get("/transfers/endpoints", response_model=list[TransferEndpoint])
async def transfer_endpoints(principal: PrincipalDep, db: DbDep) -> list[TransferEndpoint]:
    rows = await envs.list_endpoints(db, principal.actor, engine=ENGINES, permissions=_PERMISSIONS)
    out = []
    for r in rows:
        if "transfer.create" not in r.permissions or r.effective_status != "active":
            continue
        prod = r.environment.is_production
        blocked = None  # production goes through approval (Phase 13c)
        out.append(
            TransferEndpoint(
                id=r.endpoint.id,
                name=r.endpoint.name,
                engine=r.cluster.engine,
                host=r.endpoint.host,
                port=r.endpoint.port,
                database=r.endpoint.database,
                cluster_name=r.cluster.name,
                environment_id=r.environment.id,
                environment_name=r.environment.name,
                is_production=prod,
                can_source=True,
                can_target=r.endpoint.manage_username is not None,
                blocked=blocked
                or (NO_MANAGE_LOGIN if r.endpoint.manage_username is None else None),
            )
        )
    return out


async def _usable(db: Any, actor: Any, endpoint_id: UUID) -> Any:
    try:
        return await envs.endpoint_for(
            db, actor, endpoint_id, engine=ENGINES, permission="transfer.create"
        )
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None


async def _engine_db(db: Any, endpoint_id: UUID) -> tuple[str, str | None]:
    e = await db.get(Endpoint, endpoint_id)
    c = await db.get(Cluster, e.cluster_id) if e else None
    if e is None or c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    out = (c.engine, e.database)
    await db.rollback()
    return out


def _actor_id(actor: Any) -> UUID:
    if actor.id is None:  # transfers are bound to a person
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return UUID(str(actor.id))


async def _checked(db: Any, actor: Any, body: TransferPlan) -> tuple[TransferPlan, Any, Any]:
    """API-side checks of a plan; returns it normalized, and both endpoints."""
    if actor.id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    src = await _usable(db, actor, body.source_endpoint_id)
    tgt = await _usable(db, actor, body.target_endpoint_id)
    if not tgt.has_manage_login:
        raise refused(NO_MANAGE_LOGIN)
    s_engine, s_db = await _engine_db(db, body.source_endpoint_id)
    t_engine, t_db = await _engine_db(db, body.target_endpoint_id)
    plan = body.normalized(
        s_engine, resolve_db(s_engine, body.source_database, s_db),
        resolve_db(t_engine, body.target_database, t_db), t_engine,
    )  # fmt: skip
    if plan.schemas and s_engine != "postgresql":
        raise refused("Only PostgreSQL sources have schemas to choose.")
    if plan.previous_transfer_id is not None:
        prev = await db.get(Transfer, plan.previous_transfer_id)
        if (
            prev is None
            or prev.state != "succeeded"
            or (prev.source_endpoint_id, prev.target_endpoint_id)
            != (plan.source_endpoint_id, plan.target_endpoint_id)
        ):
            raise refused(
                "The previous transfer isn't a finished transfer between these endpoints."
            )
        await db.rollback()
    for t in plan.tables:
        if s_engine == "clickhouse" and t.schema_name:
            raise refused("ClickHouse tables have no schema: leave it empty.")
        if t.where:
            try:
                check_filter(t.where, s_engine)
            except ProbeError as exc:
                raise refused(f"{t.label()}: {exc.message}") from None
    return plan, src, tgt


def _payload(actor: Any, **extra: Any) -> dict[str, Any]:
    return {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        **extra,
    }


@router.get("/transfers/source-tables")
async def source_tables(
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    endpoint_id: UUID,
    database: str | None = Query(default=None, min_length=1, max_length=128),
) -> dict[str, Any]:
    actor = principal.actor
    await _usable(db, actor, endpoint_id)  # listing tables reads; production is fine
    payload = _payload(actor, endpoint_id=str(endpoint_id), database=database)
    return await ask_worker(settings, "datacore.transfer.tables", payload, "transfer.create")


@router.post("/transfers/preview")
async def preview(
    body: TransferPlan,
    response: Response,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Inspects both sides: row counts, compatibility, conflicts. Nothing is written."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    plan, _, tgt = await _checked(db, actor, body)
    result = await ask_worker(
        settings, "datacore.transfer.preview", _payload(actor, plan=plan.canonical()),
        "transfer.create", wait=90,
    )  # fmt: skip
    if "expanded" in result:
        expanded = [plans.TableSpec.model_validate(x) for x in result.pop("expanded")]
        plan = plan.model_copy(update={"all_tables": False, "schemas": None, "tables": expanded})
        plan = TransferPlan.model_validate(plan.canonical())  # re-validated as one plan
    sha = plan.sha256()
    startable = all(not t["issues"] for t in result["tables"])
    return {
        **result,
        "plan": plan.canonical(),
        "plan_sha256": sha,
        "startable": startable,
        "plan_token": plans.issue(settings.secret_key.get_secret_value(), _actor_id(actor), sha)
        if startable
        else None,
        "confirm_phrase": plans.phrase(plan, tgt.environment_name),
        "target_environment_name": tgt.environment_name,
        "expires_in": plans.TTL_SECONDS,
    }


class StartIn(BaseModel):
    plan: TransferPlan
    plan_token: str = Field(min_length=1, max_length=200)
    confirm: str | None = Field(default=None, max_length=300)
    # Where a policy requires approval (Phase 13c): a reason requests it (the confirmation
    # is typed when it runs); an approved request's id runs it.
    reason: str | None = Field(default=None, min_length=5, max_length=1000)
    approval_id: UUID | None = None


async def approval_for(db: Any, src: Any, tgt: Any, plan: TransferPlan) -> tuple[str, Any, UUID]:
    """(kind, environment, endpoint id) whose policy decides: the source's for production data
    going to a lower environment, otherwise the destination's (D-099)."""
    lower = src.is_production and not tgt.is_production
    side = src if lower else tgt
    env = await db.get(Environment, side.environment_id)
    eid = plan.source_endpoint_id if lower else plan.target_endpoint_id
    return transfer_kind(src.is_production, tgt.is_production), env, eid


class TransferOut(BaseModel):
    id: UUID
    engine: str
    source_endpoint_id: UUID
    target_endpoint_id: UUID
    source_database: str | None
    target_database: str | None
    content: str
    state: str
    stalled: bool
    cancel_requested: bool
    attempts: int
    tables_total: int
    tables_done: int
    rows_copied: int
    current_table: str | None
    validation: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    mine: bool
    can_act: bool
    source_label: str
    target_label: str


class TransferDetail(TransferOut):
    previous_transfer_id: UUID | None = None
    plan: dict[str, Any]
    plan_sha256: str
    tables: list[dict[str, Any]]


def _stalled(t: Transfer, settings: Any) -> bool:
    limit = timedelta(seconds=settings.transfer_statement_timeout_seconds + 300)
    beat = t.heartbeat_at or t.started_at
    return t.state == "running" and beat is not None and datetime.now(UTC) - beat > limit


class Perms(dict[UUID, list[str]]):
    """Endpoint id → permissions held, plus a display label per endpoint."""

    labels: dict[UUID, str]


def _out(t: Transfer, actor: Any, perms: Perms, settings: Any) -> dict[str, Any]:
    can_act = all(
        "transfer.create" in perms.get(e, []) for e in (t.source_endpoint_id, t.target_endpoint_id)
    )
    return {
        **{k: getattr(t, k) for k in TransferOut.model_fields if hasattr(t, k)},
        "stalled": _stalled(t, settings),
        "mine": t.actor_id == actor.id,
        "can_act": can_act,
        "source_label": perms.labels.get(t.source_endpoint_id, "(endpoint not visible)"),
        "target_label": perms.labels.get(t.target_endpoint_id, "(endpoint not visible)"),
    }


async def _perms(db: Any, actor: Any) -> Perms:
    rows = await envs.list_endpoints(db, actor, engine=ENGINES, permissions=_PERMISSIONS)
    out = Perms({r.endpoint.id: r.permissions for r in rows})
    out.labels = {
        r.endpoint.id: f"{r.environment.name} / {r.cluster.name} / {r.endpoint.name}" for r in rows
    }
    return out


def _visible(t: Transfer, perms: dict[UUID, list[str]]) -> bool:
    return all(
        "transfer.read" in perms.get(e, []) for e in (t.source_endpoint_id, t.target_endpoint_id)
    )


@router.post("/transfers", status_code=202)
async def start(
    body: StartIn, response: Response, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    actor = principal.actor
    if body.plan.all_tables:
        raise refused("Start the plan the preview returned: it lists the tables.")
    plan, src, tgt = await _checked(db, actor, body.plan)
    sha = plan.sha256()
    if not plans.valid(
        settings.secret_key.get_secret_value(), body.plan_token, _actor_id(actor), sha
    ):
        raise refused("Preview the transfer again: the plan changed or the preview expired.")
    kind, env, approval_ep = await approval_for(db, src, tgt, plan)
    gate = await approval_gate(
        db, actor, settings, response, env=env, endpoint_id=approval_ep, kind=kind,
        plan=plan.canonical(), target=f"{src.label} → {tgt.label}",
        summary=_summary(plan), reason=body.reason, approval_id=body.approval_id,
    )  # fmt: skip
    if isinstance(gate, dict):
        return gate
    phrase = plans.phrase(plan, tgt.environment_name)
    if phrase is not None and body.confirm != phrase:
        raise refused("The typed confirmation doesn't match.")
    t = Transfer(
        id=uuid4(),
        actor_id=actor.id,
        engine=(await _engine_db(db, plan.source_endpoint_id))[0],
        source_endpoint_id=plan.source_endpoint_id,
        target_endpoint_id=plan.target_endpoint_id,
        source_environment_id=src.environment_id,
        target_environment_id=tgt.environment_id,
        source_database=plan.source_database,
        target_database=plan.target_database,
        content=plan.content,
        plan=plan.canonical(),
        plan_sha256=sha,
        approval_id=gate,
        state="queued",
        cancel_requested=False,
        attempts=0,
        tables_total=len(plan.tables),
        tables_done=0,
        rows_copied=0,
        checkpoint={},
    )
    db.add(t)
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action="transfer.create",
            outcome="success",
            target=f"transfer:{t.id}",
            environment_id=tgt.environment_id,
            job_id=t.id,
            request_id=request_id_var.get(),
            detail={
                "source_endpoint_id": str(plan.source_endpoint_id),
                "target_endpoint_id": str(plan.target_endpoint_id),
                "plan_sha256": sha,
                "plan": plan.canonical(),
                "destructive": plan.replaces(),
            },
        ),
    )
    await db.commit()
    await _queue(t.id, actor)
    await db.refresh(t)
    return _out(t, actor, await _perms(db, actor), settings)


async def _queue(tid: UUID, actor: Any) -> None:
    payload = _payload(actor, transfer_id=str(tid))
    payload["job_id"] = str(tid)
    await asyncio.to_thread(celery_app.send_task, "datacore.transfer.run", args=[payload])


@router.get("/transfers", response_model=list[TransferOut])
async def list_transfers(
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, Any]]:
    actor = principal.actor
    perms = await _perms(db, actor)
    readable = [e for e, p in perms.items() if "transfer.read" in p]
    rows = (
        await db.execute(
            select(Transfer)
            .where(
                Transfer.source_endpoint_id.in_(readable), Transfer.target_endpoint_id.in_(readable)
            )
            .order_by(Transfer.created_at.desc())
            .limit(limit)
        )
    ).scalars()
    return [_out(t, actor, perms, settings) for t in rows]


async def _get(db: Any, actor: Any, tid: UUID, need: str) -> tuple[Transfer, Perms]:
    perms = await _perms(db, actor)
    t = await db.get(Transfer, tid)
    if t is None or not _visible(t, perms):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Transfer not found.")
    if need == "transfer.create" and not all(
        need in perms.get(e, []) for e in (t.source_endpoint_id, t.target_endpoint_id)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return t, perms


@router.get("/transfers/{tid}", response_model=TransferDetail)
async def get_transfer(
    tid: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    actor = principal.actor
    t, perms = await _get(db, actor, tid, "transfer.read")
    plan = TransferPlan.model_validate(t.plan)
    report = {r["table"]: r for r in t.report or []}
    tables = []
    for i, spec in enumerate(plan.tables):
        cp = t.checkpoint.get(str(i), {})
        tables.append(
            {
                "table": spec.label(),
                "mode": spec.mode,
                "columns": spec.columns,
                "where": spec.where,
                "status": cp.get("status", "pending"),
                "created": bool(cp.get("created")),
                "rows": int(cp.get("rows", 0)),
                "validation": cp.get("validation")
                or (report.get(spec.label()) or {}).get("validation"),
                "notes": cp.get("notes", []),
                "watermark": spec.watermark,
                "since": spec.since,
                "high_water": (report.get(spec.label()) or {}).get("high_water"),
            }
        )
    return {
        **_out(t, actor, perms, settings),
        "previous_transfer_id": plan.previous_transfer_id,
        "plan": t.plan,
        "plan_sha256": t.plan_sha256,
        "tables": tables,
    }


@router.get("/transfers/{tid}/incremental-plan")
async def incremental_plan(tid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    """The plan for "run again: only new rows": the finished transfer's tables that have a
    watermark, starting above the high-water mark it recorded, appended (or upserted).
    Tables without a watermark are left out: copying them again would duplicate rows. It
    still has to be previewed and started like any plan."""
    t, _ = await _get(db, principal.actor, tid, "transfer.create")
    if t.state != "succeeded":
        raise refused("Only a finished transfer can be run again.")
    plan = TransferPlan.model_validate(t.plan)
    marks = {r["table"]: r.get("high_water") for r in t.report or []}
    tables, left_out = [], []
    for spec in plan.tables:
        if not spec.watermark:
            left_out.append(spec.label())
            continue
        tables.append(
            spec.model_copy(
                update={
                    "since": marks.get(spec.label()) or spec.since,
                    "mode": "upsert" if spec.mode == "upsert" else "append",
                }
            )
        )
    if not tables:
        raise refused(
            "No table in this transfer has a watermark column, so it can't run incrementally."
        )
    out = plan.model_copy(
        update={"tables": tables, "content": "data", "previous_transfer_id": t.id}
    )
    return {"plan": out.canonical(), "left_out": left_out}


@router.post("/transfers/{tid}/cancel", response_model=TransferOut)
async def cancel(
    tid: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    actor = principal.actor
    t, perms = await _get(db, actor, tid, "transfer.create")
    locked = await db.get(Transfer, tid, with_for_update=True)
    assert locked is not None
    t = locked
    if t.state not in ("queued", "running"):
        raise refused("Only queued or running transfers can be cancelled.")
    if t.state == "queued":
        t.state, t.finished_at = "cancelled", datetime.now(UTC)
    t.cancel_requested = True
    await arecord_event(
        db,
        AuditInput(
            actor=actor, action="transfer.cancel", outcome="success", target=f"transfer:{t.id}",
            environment_id=t.target_environment_id, job_id=t.id, request_id=request_id_var.get(),
        ),
    )  # fmt: skip
    await db.commit()
    await db.refresh(t)
    return _out(t, actor, perms, settings)


@router.post("/transfers/{tid}/resume", response_model=TransferOut, status_code=202)
async def resume(
    tid: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Continues a failed, cancelled or stalled transfer from its checkpoint, with the same
    confirmed plan. The worker re-checks everything first."""
    actor = principal.actor
    t, perms = await _get(db, actor, tid, "transfer.create")
    for eid in (t.source_endpoint_id, t.target_endpoint_id):
        await _usable(db, actor, eid)  # an approved transfer resumes under its approval
    locked = await db.get(Transfer, tid, with_for_update=True)
    assert locked is not None
    t = locked
    if not (t.state in ("failed", "cancelled") or _stalled(t, settings)):
        raise refused("Only failed, cancelled or stalled transfers can be resumed.")
    if t.approval_id is not None and t.actor_id != actor.id:
        # KI-148: an approved transfer runs under its requester's approval only.
        raise refused("Only the person who started this approved transfer can resume it.")
    t.state, t.cancel_requested, t.run_id, t.finished_at = "queued", False, None, None
    await arecord_event(
        db,
        AuditInput(
            actor=actor, action="transfer.resume", outcome="success", target=f"transfer:{t.id}",
            environment_id=t.target_environment_id, job_id=t.id, request_id=request_id_var.get(),
            detail={"checkpoint_tables": len(t.checkpoint)},
        ),
    )  # fmt: skip
    await db.commit()
    await _queue(t.id, actor)
    await db.refresh(t)
    return _out(t, actor, perms, settings)


def _summary(plan: TransferPlan) -> str:
    names = ", ".join(t.label() for t in plan.tables[:5])
    more = f" and {len(plan.tables) - 5} more" if len(plan.tables) > 5 else ""
    what = {"schema": "schema of", "data": "data of", "both": ""}[plan.content]
    return f"Copy {what} {len(plan.tables)} table(s): {names}{more}".replace("  ", " ")[:300]
