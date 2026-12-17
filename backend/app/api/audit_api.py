"""Audit trail viewer and approval workflow (Phase 13a, D-095).

The audit trail needs `audit.read` organization-wide: search, chain check and CSV export
(the export itself is audited). Approval requests are visible to their requester, to
holders of `approval.decide` on the request's environment and to `audit.read` holders.
Requests are created by the module that builds the operation plan, never here.
Policies are readable by anyone who can see the environment and changed with
`approval.policy.manage`."""

import csv
import io
import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Select, func, select

from app.auth.deps import DbDep, PrincipalDep
from app.modules.access import service as access
from app.modules.access.authz import Actor, evaluate
from app.modules.access.service import ORG_SCOPE
from app.modules.approvals import service as approvals
from app.modules.approvals.kinds import ENV_KINDS, KINDS, default_mode
from app.modules.approvals.models import ApprovalDecision, ApprovalPolicy, ApprovalRequest
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import AuditInput, arecord_event, verify_chain
from app.modules.employees.models import Employee
from app.modules.environments import service as envs
from app.modules.environments.models import Environment

router = APIRouter(tags=["audit"])

EXPORT_MAX = 10_000
ACTION_PATTERN = r"^[a-z0-9_.]{1,128}$"
TARGET_PATTERN = r"^[A-Za-z0-9_.:/@-]{1,512}$"
LIST_MAX = 500


def _err(exc: approvals.ApprovalError) -> HTTPException:
    code = {"not_found": 404, "forbidden": 403}.get(exc.code, 400)
    return HTTPException(code, {"code": exc.code, "message": exc.message})


async def _names(db: Any, ids: set[UUID | None]) -> dict[UUID, tuple[str, str]]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    rows = await db.execute(
        select(Employee.id, Employee.display_name, Employee.email).where(Employee.id.in_(wanted))
    )
    return {r.id: (r.display_name, r.email) for r in rows}


async def _env_names(db: Any, ids: set[UUID | None]) -> dict[UUID, str]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    rows = await db.execute(
        select(Environment.id, Environment.name).where(Environment.id.in_(wanted))
    )
    return {r.id: r.name for r in rows}


# ---- Audit trail ----------------------------------------------------------------------


class AuditRow(BaseModel):
    id: int
    occurred_at: datetime
    actor_id: UUID | None
    actor_kind: str
    actor_name: str | None
    actor_email: str | None
    action: str
    target: str | None
    environment_id: UUID | None
    environment: str | None
    request_id: str | None
    job_id: UUID | None
    approval_ref: str | None
    outcome: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    detail: dict[str, Any] | None


class AuditPage(BaseModel):
    events: list[AuditRow]
    next_before_id: int | None


class Filters(BaseModel):
    actor_id: UUID | None = None
    action: str | None = Field(default=None, pattern=ACTION_PATTERN)
    target: str | None = Field(default=None, pattern=TARGET_PATTERN)
    environment_id: UUID | None = None
    outcome: Literal["success", "denied", "failure"] | None = None
    since: datetime | None = None
    until: datetime | None = None

    def apply(self, q: Select[Any]) -> Select[Any]:
        if self.actor_id:
            q = q.where(AuditEvent.actor_id == self.actor_id)
        if self.action:
            q = q.where(AuditEvent.action.startswith(self.action, autoescape=True))
        if self.target:
            q = q.where(AuditEvent.target.startswith(self.target, autoescape=True))
        if self.environment_id:
            q = q.where(AuditEvent.environment_id == self.environment_id)
        if self.outcome:
            q = q.where(AuditEvent.outcome == self.outcome)
        if self.since:
            q = q.where(AuditEvent.occurred_at >= self.since)
        if self.until:
            q = q.where(AuditEvent.occurred_at < self.until)
        return q

    def used(self) -> dict[str, str]:
        return {k: str(v) for k, v in self.model_dump().items() if v is not None}


def _filters(
    actor_id: UUID | None = None,
    action: str | None = None,
    target: str | None = None,
    environment_id: UUID | None = None,
    outcome: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> Filters:
    try:
        return Filters.model_validate(
            {
                "actor_id": actor_id,
                "action": action,
                "target": target,
                "environment_id": environment_id,
                "outcome": outcome,
                "since": since,
                "until": until,
            }
        )
    except ValidationError:
        raise HTTPException(
            422,
            {"code": "invalid", "message": "Check the filters."},
        ) from None


async def _rows(db: Any, events: list[AuditEvent]) -> list[AuditRow]:
    names = await _names(db, {e.actor_id for e in events})
    env_names = await _env_names(db, {e.environment_id for e in events})
    return [
        AuditRow(
            id=e.id,
            occurred_at=e.occurred_at,
            actor_id=e.actor_id,
            actor_kind=e.actor_kind,
            actor_name=names.get(e.actor_id, (None, None))[0] if e.actor_id else None,
            actor_email=names.get(e.actor_id, (None, None))[1] if e.actor_id else None,
            action=e.action,
            target=e.target,
            environment_id=e.environment_id,
            environment=env_names.get(e.environment_id) if e.environment_id else None,
            request_id=e.request_id,
            job_id=e.job_id,
            approval_ref=e.approval_ref,
            outcome=e.outcome,
            before=e.before,
            after=e.after,
            detail=e.detail,
        )
        for e in events
    ]


@router.get("/audit/events", response_model=AuditPage)
async def audit_events(
    principal: PrincipalDep,
    db: DbDep,
    actor_id: UUID | None = None,
    action: str | None = None,
    target: str | None = None,
    environment_id: UUID | None = None,
    outcome: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
) -> AuditPage:
    await access.check(db, principal.actor, "audit.read")
    f = _filters(actor_id, action, target, environment_id, outcome, since, until)
    q = f.apply(select(AuditEvent))
    if before_id:
        q = q.where(AuditEvent.id < before_id)
    events = list((await db.scalars(q.order_by(AuditEvent.id.desc()).limit(limit + 1))).all())
    more = len(events) > limit
    events = events[:limit]
    return AuditPage(events=await _rows(db, events), next_before_id=events[-1].id if more else None)


@router.get("/audit/actions", response_model=list[str])
async def audit_actions(principal: PrincipalDep, db: DbDep) -> list[str]:
    await access.check(db, principal.actor, "audit.read")
    rows = await db.scalars(
        select(AuditEvent.action).distinct().order_by(AuditEvent.action).limit(LIST_MAX)
    )
    return list(rows.all())


@router.get("/audit/verify")
async def audit_verify(principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    actor = principal.actor
    await access.check(db, actor, "audit.read")
    broken = await db.run_sync(verify_chain)
    checked = int(await db.scalar(select(func.count()).select_from(AuditEvent)) or 0)
    await arecord_event(
        db,
        AuditInput(
            actor, "audit.verify", "success" if broken is None else "failure",
            detail={"checked": checked, "broken_at": broken},
        ),
    )  # fmt: skip
    await db.commit()
    return {"intact": broken is None, "broken_at": broken, "checked": checked}


def _cell(value: Any) -> str:
    """Spreadsheet-safe text: JSON for structures, a leading quote before formula signs."""
    text = "" if value is None else value
    if isinstance(text, dict | list):
        text = json.dumps(text, sort_keys=True, default=str)
    text = str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/audit/export.csv")
async def audit_export(
    principal: PrincipalDep,
    db: DbDep,
    actor_id: UUID | None = None,
    action: str | None = None,
    target: str | None = None,
    environment_id: UUID | None = None,
    outcome: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> Response:
    actor = principal.actor
    await access.check(db, actor, "audit.read")
    f = _filters(actor_id, action, target, environment_id, outcome, since, until)
    events = list(
        (
            await db.scalars(
                f.apply(select(AuditEvent)).order_by(AuditEvent.id.desc()).limit(EXPORT_MAX)
            )
        ).all()
    )
    rows = await _rows(db, events)
    buf = io.StringIO()
    cols = [
        "id", "occurred_at", "actor_email", "actor_kind", "action", "target", "environment",
        "outcome", "request_id", "job_id", "approval_ref", "before", "after", "detail",
    ]  # fmt: skip
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        d = r.model_dump()
        w.writerow([_cell(d[c]) for c in cols])
    await arecord_event(
        db,
        AuditInput(
            actor, "audit.export", "success",
            detail={"filters": f.used(), "rows": len(rows), "capped": len(rows) == EXPORT_MAX},
        ),
    )  # fmt: skip
    await db.commit()
    return Response(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "content-disposition": 'attachment; filename="datacore-audit.csv"',
            "cache-control": "no-store",
        },
    )


# ---- Approvals ------------------------------------------------------------------------


class KindOut(BaseModel):
    key: str
    label: str
    production_default: str


class ApprovalRow(BaseModel):
    id: UUID
    kind: str
    kind_label: str
    # None for organization-wide requests (16c).
    environment_id: UUID | None
    environment: str
    endpoint_id: UUID | None
    target: str
    summary: str
    requested_by: UUID
    requester: str
    requested_at: datetime
    required: int
    approvals: int
    state: str
    expires_at: datetime
    closed_at: datetime | None
    used_at: datetime | None
    mine: bool
    can_decide: bool
    decided: bool


class DecisionOut(BaseModel):
    approver: str
    decision: str
    comment: str
    decided_at: datetime


class ApprovalDetail(ApprovalRow):
    reason: str
    plan: dict[str, Any]
    plan_sha256: str
    used_job_id: UUID | None
    decisions: list[DecisionOut]
    can_cancel: bool


class DecideIn(BaseModel):
    comment: str = Field(default="", max_length=1000)


@router.get("/approvals/kinds", response_model=list[KindOut])
async def approval_kinds(principal: PrincipalDep) -> list[KindOut]:
    return [KindOut(key=k.key, label=k.label, production_default=k.production_default)
            for k in ENV_KINDS.values()]  # fmt: skip


async def _approval_rows(db: Any, actor: Actor, reqs: list[ApprovalRequest]) -> list[ApprovalRow]:
    ids = [r.id for r in reqs]
    counts: dict[UUID, int] = {}
    mine: set[UUID] = set()
    if ids:
        for rid, n in await db.execute(
            select(ApprovalDecision.request_id, func.count())
            .where(ApprovalDecision.request_id.in_(ids), ApprovalDecision.decision == "approve")
            .group_by(ApprovalDecision.request_id)
        ):
            counts[rid] = n
        mine = set(
            (
                await db.scalars(
                    select(ApprovalDecision.request_id).where(
                        ApprovalDecision.request_id.in_(ids),
                        ApprovalDecision.approver_id == actor.id,
                    )
                )
            ).all()
        )
    names = await _names(db, {r.requested_by for r in reqs})
    env_names = await _env_names(db, {r.environment_id for r in reqs})
    grants = await access.load_grants(db, actor.id) if actor.id else []
    return [
        ApprovalRow(
            id=r.id,
            kind=r.kind,
            kind_label=KINDS[r.kind].label if r.kind in KINDS else r.kind,
            environment_id=r.environment_id,
            environment=env_names.get(r.environment_id, "?")
            if r.environment_id
            else "Whole organization",
            endpoint_id=r.endpoint_id,
            target=r.target,
            summary=r.summary,
            requested_by=r.requested_by,
            requester=names.get(r.requested_by, ("?", ""))[0],
            requested_at=r.requested_at,
            required=r.required,
            approvals=counts.get(r.id, 0),
            state=r.state,
            expires_at=r.expires_at,
            closed_at=r.closed_at,
            used_at=r.used_at,
            mine=r.requested_by == actor.id,
            can_decide=r.state == "pending"
            and r.id not in mine
            and approvals.can_decide(actor, r, grants),
            decided=r.id in mine,
        )
        for r in reqs
    ]


@router.get("/approvals", response_model=list[ApprovalRow])
async def list_approvals(
    principal: PrincipalDep,
    db: DbDep,
    state: Literal["open", "closed", "all"] = "open",
) -> list[ApprovalRow]:
    actor = principal.actor
    await approvals.expire_stale(db)
    await db.commit()
    q = select(ApprovalRequest)
    if state == "open":
        q = q.where(ApprovalRequest.state.in_(("pending", "approved")))
    elif state == "closed":
        q = q.where(ApprovalRequest.state.notin_(("pending", "approved")))
    reqs = (await db.scalars(q.order_by(ApprovalRequest.requested_at.desc()).limit(LIST_MAX))).all()
    grants = await access.load_grants(db, actor.id) if actor.id else []
    visible = [r for r in reqs if approvals.can_see(actor, r, grants)]
    return await _approval_rows(db, actor, visible)


async def _detail(db: Any, actor: Actor, req: ApprovalRequest) -> ApprovalDetail:
    (row,) = await _approval_rows(db, actor, [req])
    decisions = (
        await db.scalars(
            select(ApprovalDecision)
            .where(ApprovalDecision.request_id == req.id)
            .order_by(ApprovalDecision.decided_at)
        )
    ).all()
    names = await _names(db, {d.approver_id for d in decisions})
    return ApprovalDetail(
        **row.model_dump(), reason=req.reason, plan=req.plan, plan_sha256=req.plan_sha256,
        used_job_id=req.used_job_id,
        decisions=[
            DecisionOut(approver=names.get(d.approver_id, ("?", ""))[0], decision=d.decision,
                        comment=d.comment, decided_at=d.decided_at)
            for d in decisions
        ],
        can_cancel=req.requested_by == actor.id and req.state in ("pending", "approved"),
    )  # fmt: skip


@router.get("/approvals/{request_id}", response_model=ApprovalDetail)
async def get_approval(request_id: UUID, principal: PrincipalDep, db: DbDep) -> ApprovalDetail:
    actor = principal.actor
    await approvals.expire_stale(db)
    await db.commit()
    req = await db.get(ApprovalRequest, request_id)
    grants = await access.load_grants(db, actor.id) if actor.id else []
    if req is None or not approvals.can_see(actor, req, grants):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Approval request not found.")
    return await _detail(db, actor, req)


async def _decide(
    db: Any, actor: Actor, request_id: UUID, decision: str, comment: str
) -> ApprovalDetail:
    try:
        req = await approvals.decide(db, actor, request_id, decision, comment)
    except approvals.ApprovalError as exc:
        await db.rollback()
        raise _err(exc) from None
    await db.commit()
    return await _detail(db, actor, req)


@router.post("/approvals/{request_id}/approve", response_model=ApprovalDetail)
async def approve(
    request_id: UUID, body: DecideIn, principal: PrincipalDep, db: DbDep
) -> ApprovalDetail:
    return await _decide(db, principal.actor, request_id, "approve", body.comment)


@router.post("/approvals/{request_id}/reject", response_model=ApprovalDetail)
async def reject(
    request_id: UUID, body: DecideIn, principal: PrincipalDep, db: DbDep
) -> ApprovalDetail:
    return await _decide(db, principal.actor, request_id, "reject", body.comment)


@router.post("/approvals/{request_id}/cancel", response_model=ApprovalDetail)
async def cancel(request_id: UUID, principal: PrincipalDep, db: DbDep) -> ApprovalDetail:
    actor = principal.actor
    try:
        req = await approvals.cancel(db, actor, request_id)
    except approvals.ApprovalError as exc:
        await db.rollback()
        raise _err(exc) from None
    await db.commit()
    return await _detail(db, actor, req)


# ---- Policies -------------------------------------------------------------------------


class PolicyEnv(BaseModel):
    environment_id: UUID
    environment: str
    is_production: bool
    modes: dict[str, str]
    overridden: list[str]


class Policies(BaseModel):
    can_manage: bool
    environments: list[PolicyEnv]


class PolicyIn(BaseModel):
    environment_id: UUID
    kind: str = Field(max_length=64)
    mode: Literal["none", "single", "dual"]


@router.get("/approval-policies", response_model=Policies)
async def policies(principal: PrincipalDep, db: DbDep) -> Policies:
    actor = principal.actor
    grants = await access.load_grants(db, actor.id) if actor.id else []
    can_manage = evaluate(actor, "approval.policy.manage", ORG_SCOPE, grants).allowed
    rows = (await db.scalars(select(ApprovalPolicy))).all()
    out = []
    for view in await envs.list_environments(db, actor):
        env = view.environment
        own = {r.kind: r.mode for r in rows if r.environment_id == env.id}
        modes = {k: own.get(k) or default_mode(k, env.is_production) for k in ENV_KINDS}
        out.append(
            PolicyEnv(
                environment_id=env.id,
                environment=env.name,
                is_production=env.is_production,
                modes=modes,
                overridden=sorted(own),
            )
        )
    return Policies(can_manage=can_manage, environments=out)


@router.post("/approval-policies")
async def set_policy(body: PolicyIn, principal: PrincipalDep, db: DbDep) -> dict[str, str]:
    actor = principal.actor
    await access.check(db, actor, "approval.policy.manage")
    env = await db.get(Environment, body.environment_id)
    if env is None or env.status == "archived":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Environment not found.")
    try:
        before, after = await approvals.set_policy(db, actor, env, body.kind, body.mode)
    except approvals.ApprovalError as exc:
        await db.rollback()
        raise _err(exc) from None
    await db.commit()
    return {"before": before, "after": after}
