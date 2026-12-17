"""Shared plumbing for engine routes (PostgreSQL, ClickHouse, ...): the API never connects
to a managed database; it hands the request to a worker and waits for the reply (D-052)."""

from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, Response, status
from pydantic import BaseModel, Field

from app.adapters.base import ProbeError
from app.core import rpc
from app.core.config import Settings
from app.core.logging import request_id_var
from app.modules.access.authz import Actor, PermissionDenied
from app.modules.environments import service as envs

RPC_TIMEOUT = 20.0
SLOW_RPC_TIMEOUT = 90.0  # changes that visit every database of an endpoint


def refused(message: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, {"code": "refused", "message": message})


async def ask_worker(
    settings: Settings,
    task: str,
    payload: dict[str, Any],
    permission: str,
    wait: float = RPC_TIMEOUT,
) -> dict[str, Any]:
    try:
        result = await rpc.call(settings, task, payload, wait)
    except rpc.RpcTimeout:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "No worker answered in time. A change may still have been applied: check before"
            " retrying.",
        ) from None
    if not result.get("ok"):
        if result.get("code") == "forbidden":
            raise PermissionDenied(permission, "worker_recheck")
        if result.get("code") == "refused":
            raise refused(str(result.get("message", "Refused.")))
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(result.get("message", "Failed.")))
    result.pop("ok", None)
    return result


def job_payload(actor: Actor, endpoint_id: UUID, op: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        "endpoint_id": str(endpoint_id),
        "op": op,
        "params": params,
    }


NO_MANAGE_LOGIN = "This endpoint has no management login, so it is read-only."


def changes_blocked(admin: ModuleType, is_production: bool, has_manage_login: bool) -> str | None:
    """Why most changes aren't possible on an endpoint, if they aren't (D-057). Production
    no longer blocks them: the environment's approval policy decides (D-097).
    `has_manage_login` is true too for Kafka endpoints whose changes an Admin allowed."""
    if not has_manage_login:
        return str(getattr(admin, "NO_MANAGE_LOGIN", NO_MANAGE_LOGIN))
    return None


class ChangeIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    # Where a policy requires approval (D-097): a reason asks for it; an approved request's
    # id runs it, once, with exactly these params.
    reason: str | None = Field(default=None, max_length=1000)
    approval_id: UUID | None = None


def change_summary(admin: ModuleType, op: str, params: dict[str, Any]) -> str:
    """One line for approvers, from the audit detail (which never holds secrets)."""
    detail = admin.audit_detail(op, params)
    parts = [f"{k} {v}" for k, v in detail.items() if isinstance(v, str | int | float | bool)]
    text = op.replace("_", " ").capitalize() + (": " + ", ".join(parts) if parts else "")
    return text[:500]


APPROVAL_NEEDED = "This change needs approval here. Give a reason to request it."


def approval_needed(kind: str, mode: str) -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {"code": "approval_required", "message": APPROVAL_NEEDED, "kind": kind, "mode": mode},
    )


REQUESTED = (
    "Approval requested. It appears under Audit & Approvals; run it from there once approved."
)


async def approval_gate(
    db: Any,
    actor: Actor,
    settings: Settings,
    response: Response,
    *,
    env: Any,
    endpoint_id: UUID | None,
    kind: str,
    plan: dict[str, Any],
    target: str,
    summary: str,
    reason: str | None,
    approval_id: UUID | None,
    release: bool = True,
) -> UUID | dict[str, Any] | None:
    """Where the environment's policy needs approval for `kind`: without an approved request,
    a reason files one (returns the 202 body, nothing runs) and no reason is a 409; an
    approved request is checked and its id returned for the worker, which uses it up.
    Returns None when no approval is needed. With `release`, a checked request leaves the
    session rolled back; without, the caller's transaction (and its locks) carries on."""
    from app.modules.approvals import service as approvals

    mode = await approvals.mode_for(db, env, kind)
    if mode == "none":
        return None
    try:
        if approval_id is None:
            if not reason:
                raise approval_needed(kind, mode)
            req = await approvals.request_approval(
                db, actor, kind=kind, environment_id=env.id, endpoint_id=endpoint_id,
                target=target, summary=summary, plan=plan, reason=reason,
            )  # fmt: skip
            await db.commit()
            await approvals.notify_approvers(db, settings, req)
            response.status_code = status.HTTP_202_ACCEPTED
            return {
                "message": REQUESTED,
                "approval": {"id": str(req.id), "state": req.state, "required": req.required},
            }
        await approvals.check_usable(
            db, actor, approval_id, kind=kind, environment_id=env.id,
            endpoint_id=endpoint_id, plan=plan,
        )  # fmt: skip
    except approvals.ApprovalError as exc:
        await db.rollback()
        raise refused(exc.message) from None
    if release:
        await db.rollback()
    return approval_id


async def run_change(
    admin: ModuleType,
    *,
    engine: str | tuple[str, ...],
    task: str,
    endpoint_id: UUID,
    op: str,
    body: ChangeIn,
    response: Response,
    actor: Actor,
    db: Any,
    settings: Settings,
) -> dict[str, Any]:
    """API side of a change: permission, endpoint state, approval and management login, then
    the worker (which checks all of it again and uses up the approval)."""
    from app.modules.approvals.plans import engine_kind, engine_plan
    from app.modules.environments.models import Environment

    params = body.params
    permission = admin.PERMISSION.get(op)
    if permission is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown change.")
    try:
        admin.validate(op, params)
        ep = await envs.endpoint_for(db, actor, endpoint_id, engine=engine, permission=permission)
        for extra in getattr(admin, "ALSO_NEEDS", {}).get(op, ()):
            await envs.endpoint_for(db, actor, endpoint_id, engine=engine, permission=extra)
    except ProbeError as exc:
        raise refused(exc.message) from None
    except envs.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except envs.Refused as exc:
        raise refused(exc.message) from None
    if op in admin.NEEDS_MANAGE_LOGIN and not (ep.has_manage_login or ep.changes_allowed):
        raise refused(str(getattr(admin, "NO_MANAGE_LOGIN", NO_MANAGE_LOGIN)))
    path = task.split(".")[1]
    payload = job_payload(actor, endpoint_id, op, params)
    if op not in admin.ALLOWED_ON_PRODUCTION:
        env = await db.get(Environment, ep.environment_id)
        gate = await approval_gate(
            db, actor, settings, response, env=env, endpoint_id=endpoint_id,
            kind=engine_kind(path, op, params), plan=engine_plan(path, op, params),
            target=ep.label, summary=change_summary(admin, op, params),
            reason=body.reason, approval_id=body.approval_id,
        )  # fmt: skip
        if isinstance(gate, dict):
            return gate
        if gate is not None:
            payload["approval_id"] = str(gate)
    wait = SLOW_RPC_TIMEOUT if op in getattr(admin, "SLOW_OPS", ()) else RPC_TIMEOUT
    return await ask_worker(settings, task, payload, permission, wait)
