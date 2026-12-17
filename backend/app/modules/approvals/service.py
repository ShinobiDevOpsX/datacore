"""Approval workflow (SEC §6, ARCHITECTURE §8, D-095).

A module that needs approval builds the exact plan of what it will run (target, operation,
artifact checksum) and calls `request_approval`. The plan is stored with its SHA-256 over
canonical JSON of (kind, environment, endpoint, plan). Approvers holding `approval.decide`
on the environment approve or reject; the requester never decides on their own request,
and dual approval needs two different approvers. An approval counts for 24 hours and is
used once: the worker calls `consume` with the plan it is about to run, which recomputes
the hash, so any change to the plan invalidates the approval. The API side calls
`check_usable` first with the same arguments.

Every step is audited with `approval_ref` set to the request id."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import redact
from app.core.mail import send_mail
from app.modules.access import service as access
from app.modules.access.authz import Actor, Grant, evaluate
from app.modules.access.service import ORG_SCOPE
from app.modules.approvals.kinds import KINDS, ORG_MODE, default_mode
from app.modules.approvals.models import ApprovalDecision, ApprovalPolicy, ApprovalRequest
from app.modules.audit.service import AuditInput, arecord_event, record_event
from app.modules.employees.models import Employee
from app.modules.environments.models import Environment
from app.modules.environments.service import env_scope as _env_scope

PENDING_TTL = timedelta(days=7)
APPROVED_TTL = timedelta(hours=24)
NEEDED = {"none": 0, "single": 1, "dual": 2}
NOTIFY_MAX = 50
SYSTEM = Actor(id=None, kind="system")


class ApprovalError(Exception):
    """`code` is refused (400), not_found (404) or forbidden (403)."""

    def __init__(self, message: str, code: str = "refused") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def plan_sha256(kind: str, environment_id: UUID | None, endpoint_id: UUID | None, plan: Any) -> str:
    body = {
        "kind": kind,
        "environment_id": str(environment_id) if environment_id else None,
        "endpoint_id": str(endpoint_id) if endpoint_id else None,
        "plan": plan,
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


# ---- Policies -------------------------------------------------------------------------


async def mode_for(db: AsyncSession, env: Environment, kind: str) -> str:
    row = await db.get(ApprovalPolicy, (env.id, kind))
    return row.mode if row else default_mode(kind, env.is_production)


def mode_for_sync(session: Session, env: Environment, kind: str) -> str:
    row = session.get(ApprovalPolicy, (env.id, kind))
    return row.mode if row else default_mode(kind, env.is_production)


async def required_mode(db: AsyncSession, environment_id: UUID | None, kind: str) -> str | None:
    """The mode a request needs now; None when its environment is gone."""
    if KINDS[kind].org:
        return ORG_MODE
    env = await db.get(Environment, environment_id) if environment_id else None
    return await mode_for(db, env, kind) if env else None


def required_mode_sync(session: Session, environment_id: UUID | None, kind: str) -> str | None:
    if KINDS[kind].org:
        return ORG_MODE
    env = session.get(Environment, environment_id) if environment_id else None
    return mode_for_sync(session, env, kind) if env else None


def _scope(environment_id: UUID | None) -> Any:
    """Organization-wide requests are decided by approval.decide holders at org scope."""
    return _env_scope(environment_id) if environment_id else ORG_SCOPE


async def set_policy(
    db: AsyncSession, actor: Actor, env: Environment, kind: str, mode: str
) -> tuple[str, str]:
    """Returns (before, after). The caller checks approval.policy.manage."""
    if kind not in KINDS or KINDS[kind].org:
        raise ApprovalError("Unknown kind of operation.")
    if mode not in NEEDED:
        raise ApprovalError("Choose none, single or dual.")
    before = await mode_for(db, env, kind)
    row = await db.get(ApprovalPolicy, (env.id, kind))
    if row is None:
        db.add(ApprovalPolicy(environment_id=env.id, kind=kind, mode=mode, updated_by=actor.id))
    else:
        row.mode, row.updated_by, row.updated_at = mode, actor.id, _now()
    await arecord_event(
        db,
        AuditInput(
            actor,
            "approval.policy.set",
            "success",
            target=f"environment:{env.id}",
            environment_id=env.id,
            before={"kind": kind, "mode": before},
            after={"kind": kind, "mode": mode},
            detail={"production": env.is_production},
        ),
    )
    return before, mode


# ---- Visibility -----------------------------------------------------------------------


def can_decide(actor: Actor, req: ApprovalRequest, grants: list[Grant]) -> bool:
    return (
        actor.id != req.requested_by
        and evaluate(actor, "approval.decide", _scope(req.environment_id), grants).allowed
    )


def can_see(actor: Actor, req: ApprovalRequest, grants: list[Grant]) -> bool:
    return (
        actor.id == req.requested_by
        or evaluate(actor, "audit.read", ORG_SCOPE, grants).allowed
        or evaluate(actor, "approval.decide", _scope(req.environment_id), grants).allowed
    )


async def _visible(db: AsyncSession, actor: Actor, request_id: UUID) -> ApprovalRequest:
    req = await db.get(ApprovalRequest, request_id, with_for_update=True)
    grants = await access.load_grants(db, actor.id) if actor.id else []
    if req is None or not can_see(actor, req, grants):
        raise ApprovalError("Approval request not found.", "not_found")
    return req


# ---- Requests -------------------------------------------------------------------------


async def request_approval(
    db: AsyncSession,
    actor: Actor,
    *,
    kind: str,
    environment_id: UUID | None,
    endpoint_id: UUID | None,
    target: str,
    summary: str,
    plan: dict[str, Any],
    reason: str,
) -> ApprovalRequest:
    """Creates a request, or returns the requester's open one for the same plan. The
    calling module has already checked that the actor may run the operation."""
    if actor.id is None or kind not in KINDS:
        raise ApprovalError("This operation can't be requested.")
    if KINDS[kind].org:
        if environment_id is not None or endpoint_id is not None:
            raise ApprovalError("This operation applies to the whole organization.")
        mode = ORG_MODE
    else:
        env = await db.get(Environment, environment_id) if environment_id else None
        if env is None or env.status != "active":
            raise ApprovalError("The environment isn't active.")
        mode = await mode_for(db, env, kind)
    if mode == "none":
        raise ApprovalError("This operation doesn't need approval here.")
    reason = reason.strip()
    if not 5 <= len(reason) <= 1000:
        raise ApprovalError("Give a reason of 5 to 1000 characters.")
    if redact(plan) != plan:
        # Plans are shown to approvers and stored for good: never secrets.
        raise ApprovalError("The plan holds a secret-looking field, so it can't be stored.")
    sha = plan_sha256(kind, environment_id, endpoint_id, plan)
    await expire_stale(db)
    existing = await db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.requested_by == actor.id,
            ApprovalRequest.plan_sha256 == sha,
            ApprovalRequest.state.in_(("pending", "approved")),
        )
    )
    if existing is not None:
        return existing
    now = _now()
    req = ApprovalRequest(
        kind=kind,
        environment_id=environment_id,
        endpoint_id=endpoint_id,
        target=target[:300],
        summary=summary[:500],
        plan=plan,
        plan_sha256=sha,
        reason=reason,
        requested_by=actor.id,
        requested_at=now,
        required=NEEDED[mode],
        state="pending",
        expires_at=now + PENDING_TTL,
    )
    db.add(req)
    await db.flush()
    await _audit(db, actor, "approval.request", req, required=req.required, summary=req.summary)
    return req


async def _audit(
    db: AsyncSession, actor: Actor, action: str, req: ApprovalRequest, **detail: Any
) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor,
            action,
            "success",
            target=f"approval:{req.id}",
            environment_id=req.environment_id,
            approval_ref=str(req.id),
            detail={"kind": req.kind, "plan_sha256": req.plan_sha256, **detail},
        ),
    )


async def expire_stale(db: AsyncSession) -> int:
    rows = (
        await db.scalars(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.state.in_(("pending", "approved")),
                ApprovalRequest.expires_at <= _now(),
            )
            .with_for_update(skip_locked=True)
            .limit(200)
        )
    ).all()
    for req in rows:
        was = req.state
        req.state, req.closed_at = "expired", _now()
        await _audit(db, SYSTEM, "approval.expire", req, was=was)
    return len(rows)


async def decide(
    db: AsyncSession, actor: Actor, request_id: UUID, decision: str, comment: str
) -> ApprovalRequest:
    if decision not in ("approve", "reject"):
        raise ApprovalError("Approve or reject.")
    comment = comment.strip()[:1000]
    if decision == "reject" and not comment:
        raise ApprovalError("Say why you're rejecting it.")
    await expire_stale(db)
    req = await _visible(db, actor, request_id)
    grants = await access.load_grants(db, actor.id) if actor.id else []
    if actor.id == req.requested_by:
        raise ApprovalError("You can't decide on your own request.", "forbidden")
    if not can_decide(actor, req, grants):
        raise ApprovalError("Not permitted.", "forbidden")
    if req.state != "pending":
        raise ApprovalError(f"This request is {req.state}.")
    already = await db.scalar(
        select(ApprovalDecision.id).where(
            ApprovalDecision.request_id == req.id, ApprovalDecision.approver_id == actor.id
        )
    )
    if already is not None:
        raise ApprovalError("You've already decided on this request.")
    assert actor.id is not None
    db.add(
        ApprovalDecision(
            request_id=req.id,
            approver_id=actor.id,
            decision=decision,
            comment=comment,
            decided_at=_now(),
        )
    )
    await db.flush()
    if decision == "reject":
        req.state, req.closed_at = "rejected", _now()
        await _audit(db, actor, "approval.reject", req, comment=comment)
        return req
    mode = await required_mode(db, req.environment_id, req.kind)
    if mode is None:
        raise ApprovalError("The environment no longer exists.")
    # A policy tightened while the request waited raises what it needs.
    req.required = max(req.required, NEEDED[mode])
    approvals = await _approvals(db, req.id)
    if approvals >= req.required:
        req.state, req.expires_at = "approved", _now() + APPROVED_TTL
    await _audit(
        db, actor, "approval.approve", req, comment=comment, approvals=approvals,
        required=req.required, state=req.state,
    )  # fmt: skip
    return req


async def _approvals(db: AsyncSession, request_id: UUID) -> int:
    return int(
        await db.scalar(
            select(func.count()).where(
                ApprovalDecision.request_id == request_id, ApprovalDecision.decision == "approve"
            )
        )
        or 0
    )


async def cancel(db: AsyncSession, actor: Actor, request_id: UUID) -> ApprovalRequest:
    req = await _visible(db, actor, request_id)
    if actor.id != req.requested_by:
        raise ApprovalError("Only the requester can cancel a request.", "forbidden")
    if req.state not in ("pending", "approved"):
        raise ApprovalError(f"This request is {req.state}.")
    was = req.state
    req.state, req.closed_at = "cancelled", _now()
    await _audit(db, actor, "approval.cancel", req, was=was)
    return req


# ---- Using an approval ----------------------------------------------------------------


def _usable_problem(
    req: ApprovalRequest | None,
    *,
    actor_id: UUID | None,
    kind: str,
    environment_id: UUID | None,
    endpoint_id: UUID | None,
    plan: dict[str, Any],
    now: datetime,
) -> str | None:
    if req is None or req.requested_by != actor_id:
        return "Approval request not found."
    if req.kind != kind or req.environment_id != environment_id or req.endpoint_id != endpoint_id:
        return "That approval is for a different operation."
    if req.state == "approved" and req.expires_at <= now:
        return "This approval has expired. Request it again."
    if req.state != "approved":
        return f"This request is {req.state}, not approved."
    if plan_sha256(kind, environment_id, endpoint_id, plan) != req.plan_sha256:
        return "The operation changed since it was approved. Request approval again."
    return None


async def check_usable(
    db: AsyncSession,
    actor: Actor,
    request_id: UUID,
    *,
    kind: str,
    environment_id: UUID | None,
    endpoint_id: UUID | None,
    plan: dict[str, Any],
) -> ApprovalRequest:
    """API-side check before handing the operation to a worker (which consumes it)."""
    req = await db.get(ApprovalRequest, request_id)
    problem = _usable_problem(
        req, actor_id=actor.id, kind=kind, environment_id=environment_id,
        endpoint_id=endpoint_id, plan=plan, now=_now(),
    )  # fmt: skip
    if problem:
        raise ApprovalError(problem)
    assert req is not None
    return req


def consume(
    session: Session,
    actor: Actor,
    request_id: UUID,
    *,
    kind: str,
    environment_id: UUID | None,
    endpoint_id: UUID | None,
    plan: dict[str, Any],
    job_id: UUID | None,
) -> ApprovalRequest:
    """Worker side: verifies the approval against the plan about to run and marks it used,
    under a row lock, so it can't be used twice. The caller's transaction commits it."""
    req = session.get(ApprovalRequest, request_id, with_for_update=True)
    problem = _usable_problem(
        req, actor_id=actor.id, kind=kind, environment_id=environment_id,
        endpoint_id=endpoint_id, plan=plan, now=_now(),
    )  # fmt: skip
    if problem is None:
        assert req is not None
        mode = required_mode_sync(session, environment_id, kind)
        approved = session.scalar(
            select(func.count()).where(
                ApprovalDecision.request_id == req.id, ApprovalDecision.decision == "approve"
            )
        )
        if mode is None or int(approved or 0) < NEEDED[mode]:
            problem = "The approval policy changed since this was approved. Request it again."
    if problem:
        record_event(
            session,
            AuditInput(
                actor, "approval.use", "denied", target=f"approval:{request_id}",
                environment_id=environment_id, job_id=job_id, approval_ref=str(request_id),
                detail={"kind": kind, "reason": problem},
            ),
        )  # fmt: skip
        raise ApprovalError(problem)
    assert req is not None
    req.state, req.used_at, req.closed_at, req.used_job_id = "used", _now(), _now(), job_id
    record_event(
        session,
        AuditInput(
            actor, "approval.use", "success", target=f"approval:{req.id}",
            environment_id=environment_id, job_id=job_id, approval_ref=str(req.id),
            detail={"kind": kind, "plan_sha256": req.plan_sha256},
        ),
    )  # fmt: skip
    return req


async def aconsume(
    db: AsyncSession,
    actor: Actor,
    request_id: UUID,
    *,
    kind: str,
    environment_id: UUID | None,
    endpoint_id: UUID | None,
    plan: dict[str, Any],
    job_id: UUID | None = None,
) -> ApprovalRequest:
    """API side, for operations that happen in the API itself (activating a retention
    policy): the same checks and audit as `consume`. The caller commits; a refusal is
    committed here, then raised."""
    req = await db.get(ApprovalRequest, request_id, with_for_update=True)
    problem = _usable_problem(
        req, actor_id=actor.id, kind=kind, environment_id=environment_id,
        endpoint_id=endpoint_id, plan=plan, now=_now(),
    )  # fmt: skip
    if problem is None:
        assert req is not None
        mode = await required_mode(db, environment_id, kind)
        if mode is None or await _approvals(db, req.id) < NEEDED[mode]:
            problem = "The approval policy changed since this was approved. Request it again."
    if problem:
        await arecord_event(
            db,
            AuditInput(
                actor, "approval.use", "denied", target=f"approval:{request_id}",
                environment_id=environment_id, job_id=job_id, approval_ref=str(request_id),
                detail={"kind": kind, "reason": problem},
            ),
        )  # fmt: skip
        await db.commit()
        raise ApprovalError(problem)
    assert req is not None
    req.state, req.used_at, req.closed_at, req.used_job_id = "used", _now(), _now(), job_id
    await arecord_event(
        db,
        AuditInput(
            actor, "approval.use", "success", target=f"approval:{req.id}",
            environment_id=environment_id, job_id=job_id, approval_ref=str(req.id),
            detail={"kind": kind, "plan_sha256": req.plan_sha256},
        ),
    )  # fmt: skip
    return req


def approvals_sync(session: Session, request_id: UUID) -> int:
    return int(
        session.scalar(
            select(func.count()).where(
                ApprovalDecision.request_id == request_id, ApprovalDecision.decision == "approve"
            )
        )
        or 0
    )


def use_sync(
    session: Session,
    actor: Actor,
    request_id: UUID | None,
    *,
    kind: str,
    env: Environment,
    endpoint_id: UUID | None,
    plan: dict[str, Any],
    job_id: UUID | None,
    commit: bool = True,
) -> bool:
    """Worker side, for modules other than engine changes: nothing to do when the policy needs
    no approval (returns False); otherwise consumes the request and commits, so the approval
    is used up before the operation starts. Raises ApprovalError (refusal audited, committed).
    With `commit=False` the caller commits, e.g. together with marking its job running."""
    if mode_for_sync(session, env, kind) == "none":
        return False
    if request_id is None:
        raise ApprovalError("This operation needs an approved request.")
    try:
        consume(
            session, actor, request_id, kind=kind, environment_id=env.id,
            endpoint_id=endpoint_id, plan=plan, job_id=job_id,
        )  # fmt: skip
    except ApprovalError:
        if commit:
            session.commit()
        raise
    if commit:
        session.commit()
    return True


# ---- Notifications --------------------------------------------------------------------


async def approver_emails(db: AsyncSession, req: ApprovalRequest) -> list[str]:
    """Active employees who may decide on the request (never the requester)."""
    out: list[str] = []
    rows = (
        await db.scalars(
            select(Employee).where(Employee.status == "active").order_by(Employee.email)
        )
    ).all()
    for emp in rows:
        if emp.id == req.requested_by:
            continue
        grants = await access.load_grants(db, emp.id)
        if can_decide(Actor(id=emp.id, kind="employee"), req, grants):
            out.append(emp.email)
            if len(out) >= NOTIFY_MAX:
                break
    return out


async def notify_approvers(db: AsyncSession, settings: Settings, req: ApprovalRequest) -> int:
    """Call after the request is committed. Mails carry the summary and a link, no plan."""
    requester = await db.get(Employee, req.requested_by)
    env = await db.get(Environment, req.environment_id) if req.environment_id else None
    place = (
        env.name
        if env
        else ("the whole organization" if req.environment_id is None else "an environment")
    )
    link = f"{settings.public_base_url.rstrip('/')}/audit?request={req.id}"
    body = (
        f"{requester.display_name if requester else 'Someone'} asks for approval in "
        f"{place}.\n\n"
        f"Operation: {KINDS[req.kind].label}\nTarget: {req.target}\nSummary: {req.summary}\n"
        f"Approvals needed: {req.required}\n\nReview it in DataCore: {link}\n"
    )
    sent = 0
    for to in await approver_emails(db, req):
        sent += await send_mail(settings, to, "DataCore: approval requested", body)
    return sent
