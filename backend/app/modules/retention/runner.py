"""Runs one saved retention policy (Phase 11b, D-088). Shared by the daily schedule and
"Run now"; synchronous, worker side.

Every run is re-planned from the live database with cutoff = today (UTC) - keep_days and
re-checked from scratch: endpoint active, an approved definition where the environment's
policy needs one (Phase 13c, D-099), management login,
and the acting employee (the policy's owner on schedule, the requester on "Run now")
active and holding `retention.manage` on the endpoint. A scheduled run that is refused or
finds more partitions due than the policy allows pauses the policy until someone reviews
it. Nothing is retried within a run; the next day re-plans."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.adapters.base import ProbeError
from app.modules.retention.models import RetentionPolicy, RetentionPolicyRun

log = logging.getLogger("datacore.worker")

DUE_AFTER = timedelta(hours=20)  # the hourly sweep runs a policy about once a day
STUCK_AFTER = timedelta(hours=3)  # 50 partitions x (5 s lock wait + 120 s statement) < 2 h


def cutoff_for(keep_days: int, today: datetime | None = None) -> str:
    return ((today or datetime.now(UTC)).date() - timedelta(days=keep_days)).isoformat()


def due_policy_ids(session: Any, now: datetime) -> list[UUID]:
    rows = session.scalars(
        select(RetentionPolicy.id)
        .where(RetentionPolicy.status == "active")
        .where(
            (RetentionPolicy.last_run_at.is_(None))
            | (RetentionPolicy.last_run_at < now - DUE_AFTER)
        )
        .order_by(RetentionPolicy.last_run_at.asc().nulls_first())
    )
    return list(rows)


def mark_stuck(session: Any, now: datetime) -> int:
    res = session.execute(
        update(RetentionPolicyRun)
        .where(RetentionPolicyRun.state == "running")
        .where(RetentionPolicyRun.started_at < now - STUCK_AFTER)
        .values(
            state="interrupted",
            finished_at=now,
            error="The worker stopped before the run finished; check the partitions.",
        )
    )
    session.commit()
    return int(res.rowcount or 0)


def _approval_problem(session: Any, pol: RetentionPolicy, env: Any) -> str | None:
    """Where the environment's policy needs approval, runs need the current definition to be
    the approved one, with enough approvals for the policy as it is now (D-099)."""
    from app.modules.approvals import service as approvals
    from app.modules.approvals.plans import policy_kind, policy_plan

    kind = policy_kind(pol.action)
    mode = approvals.mode_for_sync(session, env, kind)
    if mode == "none":
        return None
    sha = approvals.plan_sha256(kind, env.id, pol.endpoint_id, policy_plan(pol))
    if pol.approval_id is None or pol.approved_sha256 != sha:
        return "This policy's current definition isn't approved."
    if approvals.approvals_sync(session, pol.approval_id) < approvals.NEEDED[mode]:
        return "The approval policy is stricter now: request approval for this policy again."
    return None


def _refusal(session: Any, pol: RetentionPolicy, acting: UUID | None) -> str | None:
    """Why this run may not change anything, or None."""
    from app.modules.access.authz import Actor, PermissionDenied, authorize
    from app.modules.access.service import load_grants_sync
    from app.modules.employees.models import Employee
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.environments.service import effective_status, endpoint_scope

    loaded = load_endpoint(session, pol.endpoint_id, lock=False)
    if loaded is None:
        return "The endpoint no longer exists."
    e, c, env = loaded
    if effective_status(env.status, c.status, e.status) != "active":
        return "The endpoint is disabled or archived."
    if (problem := _approval_problem(session, pol, env)) is not None:
        return problem
    if e.manage_username is None:
        return "The endpoint has no management login, which retention changes need."
    emp = session.get(Employee, acting) if acting else None
    if emp is None or emp.status != "active":
        return "The policy's owner is no longer an active employee."
    try:
        authorize(
            Actor(id=emp.id, kind="employee"),
            "retention.manage",
            endpoint_scope(c, e),
            load_grants_sync(session, emp.id),
        )
    except PermissionDenied:
        return "The policy's owner no longer has retention.manage on this endpoint."
    return None


def _act(pol: RetentionPolicy, cutoff: str, job_id: UUID) -> tuple[str, int, list[Any], str | None]:
    """(state, planned, results, error) after planning and, if within limits, acting."""
    from app.adapters import retention
    from app.core.config import get_settings
    from app.core.db import sync_sessions
    from app.modules.environments.connectivity import build_target, load_endpoint

    with sync_sessions()() as session:
        loaded = load_endpoint(session, pol.endpoint_id, lock=False)
        assert loaded is not None
        e, c, _ = loaded
        t, _, _ = build_target(get_settings(), e, c, manage=True)
    app_name = f"datacore-retention-{job_id.hex[:12]}"
    if pol.engine == "postgresql":
        assert pol.schema_name is not None
        plan = retention.pg_preview(t, pol.database, pol.schema_name, pol.table_name, cutoff)
    else:
        plan = retention.ch_preview(t, pol.database, pol.table_name, cutoff)
    due = [p["name"] for p in plan["partitions"] if p["eligible"]]
    if not due:
        return "nothing", 0, [], None
    if len(due) > pol.max_partitions:
        return (
            "held",
            len(due),
            [],
            f"{len(due)} partitions are due, more than this policy's limit of "
            f"{pol.max_partitions}. Nothing was changed; review them, then raise the limit or"
            " archive them from the partition screen.",
        )
    if pol.engine == "postgresql":
        assert pol.schema_name is not None
        out = retention.pg_apply(
            t, pol.database, pol.schema_name, pol.table_name, cutoff, pol.action, due, app_name
        )
    else:
        out = retention.ch_apply(t, pol.database, pol.table_name, cutoff, pol.action, due)
    return (
        ("succeeded" if out["error"] is None else "failed"),
        len(due),
        out["results"],
        out["error"],
    )


def run_policy(
    policy_id: UUID,
    trigger: str,
    actor_id: UUID | None,
    job_id: UUID,
    request_id: str | None = None,
) -> dict[str, Any]:
    from app.core.db import sync_sessions
    from app.modules.audit.service import AuditInput, record_event
    from app.modules.environments.connectivity import load_endpoint

    now = datetime.now(UTC)
    with sync_sessions()() as session:
        pol = session.get(RetentionPolicy, policy_id)
        if pol is None or pol.status == "archived":
            raise ProbeError("Policy not found.")
        if trigger == "schedule" and pol.status != "active":
            return {"state": "skipped"}
        acting = pol.owner_id if trigger == "schedule" else actor_id
        cutoff = cutoff_for(pol.keep_days, now)
        run = RetentionPolicyRun(
            id=uuid4(), policy_id=pol.id, trigger=trigger, actor_id=acting, state="running",
            cutoff=cutoff, planned=0, done=0, results=[],
        )  # fmt: skip
        session.add(run)
        try:
            session.commit()
        except IntegrityError:
            raise ProbeError("This policy is already running.") from None
        run_id = run.id
        refusal = _refusal(session, pol, acting)
        session.expunge(pol)

    state, planned, error = "refused", 0, refusal
    results: list[Any] = []
    if refusal is None:
        try:
            state, planned, results, error = _act(pol, cutoff, job_id)
        except ProbeError as exc:
            state, error = "failed", exc.message
        except Exception:
            log.exception("retention_policy_failed", extra={"policy": str(policy_id)})
            state, error = "failed", "The run failed unexpectedly."
    done = sum(1 for r in results if r.get("status") == "done")
    pause = trigger == "schedule" and state in ("refused", "held")

    with sync_sessions()() as session:
        row = session.get(RetentionPolicyRun, run_id)
        assert row is not None
        row.state, row.planned, row.done, row.results, row.error = (
            state, planned, done, results, error,
        )  # fmt: skip
        row.finished_at = datetime.now(UTC)
        live = session.get(RetentionPolicy, policy_id, with_for_update=True)
        assert live is not None
        live.last_run_at = now
        if pause and live.status == "active":
            live.status, live.paused_reason = "paused", error
        loaded = load_endpoint(session, pol.endpoint_id, lock=False)
        record_event(
            session,
            AuditInput(
                actor=_actor(trigger, actor_id),
                action="retention.policy.run",
                outcome="success" if state in ("succeeded", "nothing") else "failure",
                target=f"retention_policy:{policy_id}",
                environment_id=loaded[2].id if loaded else None,
                job_id=job_id,
                request_id=request_id,
                detail={
                    "trigger": trigger, "acting_as": str(acting) if acting else None,
                    "endpoint_id": str(pol.endpoint_id), "database": pol.database,
                    "schema": pol.schema_name, "table": pol.table_name, "action": pol.action,
                    "cutoff": cutoff, "state": state, "planned": planned, "done": done,
                    "results": results, "error": error, "paused": pause,
                },
            ),
        )  # fmt: skip
        session.commit()
    return {"run_id": str(run_id), "state": state, "planned": planned, "done": done,
            "results": results, "error": error, "paused": pause}  # fmt: skip


def _actor(trigger: str, actor_id: UUID | None) -> Any:
    from app.modules.access.authz import Actor

    if trigger == "schedule":
        return Actor(id=None, kind="system")
    return Actor(id=actor_id, kind="employee")
