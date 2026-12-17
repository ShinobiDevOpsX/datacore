"""Policies editable in the UI (Phase 16c, D-121).

Config values are the defaults; a `policy_setting` row overrides one. `effective` applies
the rows to the config on every request (one small query), so a change applies at once in
every API process, and `effective_sync` does the same in workers. Values are checked
against fixed bounds here, never trusted from the client.

Any holder of `settings.manage` changes them at once, weakening changes included (owner's
choice, D-115), audited before/after. The organization-wide two-factor switch changes only
through an approved organization-wide request (`org_two_factor`): a different admin with
`approval.decide` organization-wide approves the exact new value, and the requester then
applies it. Integration addresses and credentials are never editable here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.access import service as access
from app.modules.access.authz import Actor
from app.modules.approvals import service as approvals
from app.modules.approvals.models import ApprovalRequest
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.settings.models import PolicySetting

MANAGE = "settings.manage"
MFA_KEY = "mfa_required"
MFA_KIND = "org_two_factor"


@dataclass(frozen=True)
class Bound:
    minimum: int
    maximum: int
    unit: str


# Editable at once by settings.manage holders. Bounds stay within the config's own.
EDITABLE: dict[str, Bound] = {
    "session_idle_minutes": Bound(5, 720, "minutes"),
    "session_absolute_hours": Bound(1, 72, "hours"),
    "lockout_threshold": Bound(3, 50, "failed sign-ins"),
    "lockout_minutes": Bound(1, 1440, "minutes"),
    "invite_valid_hours": Bound(1, 336, "hours"),
    "reset_valid_minutes": Bound(10, 1440, "minutes"),
    "query_timeout_seconds": Bound(1, 300, "seconds"),
    "default_result_limit": Bound(1, 10000, "rows"),
    "sql_history_days": Bound(1, 3650, "days"),
}
KEYS = {*EDITABLE, MFA_KEY}


class PolicyError(Exception):
    """A refused change. `message` is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _valid(key: str, value: Any) -> bool:
    if key == MFA_KEY:
        return isinstance(value, bool)
    b = EDITABLE.get(key)
    return (
        b is not None
        and isinstance(value, int)
        and not isinstance(value, bool)
        and b.minimum <= value <= b.maximum
    )


def _apply(base: Settings, rows: list[PolicySetting]) -> Settings:
    # A row that no longer validates (bounds tightened later) is ignored: config applies.
    update = {r.key: r.value for r in rows if r.key in KEYS and _valid(r.key, r.value)}
    return base.model_copy(update=update) if update else base


async def effective(db: AsyncSession, base: Settings) -> Settings:
    return _apply(base, list((await db.scalars(select(PolicySetting))).all()))


def effective_sync(session: Session, base: Settings) -> Settings:
    return _apply(base, list(session.scalars(select(PolicySetting)).all()))


async def overridden(db: AsyncSession) -> dict[str, dict[str, Any]]:
    rows = (await db.scalars(select(PolicySetting))).all()
    return {
        r.key: {"updated_by": r.updated_by, "updated_at": r.updated_at}
        for r in rows
        if r.key in KEYS
    }


async def _store(db: AsyncSession, actor: Actor, key: str, value: Any | None) -> None:
    if value is None:
        await db.execute(delete(PolicySetting).where(PolicySetting.key == key))
        return
    row = await db.get(PolicySetting, key, with_for_update=True)
    if row is None:
        db.add(PolicySetting(key=key, value=value, updated_by=actor.id))
    else:
        row.value, row.updated_by, row.updated_at = value, actor.id, datetime.now(UTC)


async def set_policy(
    db: AsyncSession, actor: Actor, base: Settings, key: str, value: int | None
) -> tuple[Any, Any]:
    """Sets (or with None, resets to the config value) one policy. Commits. Returns the
    effective (before, after)."""
    await access.check(db, actor, MANAGE)
    if key == MFA_KEY:
        raise PolicyError("The two-factor requirement changes only through an approval.")
    if key not in EDITABLE:
        raise PolicyError("This setting can't be changed here.")
    if value is not None and not _valid(key, value):
        b = EDITABLE[key]
        raise PolicyError(f"Choose a whole number from {b.minimum} to {b.maximum}.")
    before = getattr(await effective(db, base), key)
    await _store(db, actor, key, value)
    await db.flush()
    after = getattr(await effective(db, base), key)
    await arecord_event(
        db,
        AuditInput(
            actor,
            "settings.policy.set",
            "success",
            target=f"policy:{key}",
            before={"value": before},
            after={"value": after},
            detail={"reset_to_config": value is None},
        ),
    )
    await db.commit()
    return before, after


def _mfa_plan(value: bool) -> dict[str, Any]:
    return {"policy": MFA_KEY, "value": value}


async def request_mfa_change(
    db: AsyncSession, actor: Actor, base: Settings, value: bool, reason: str
) -> ApprovalRequest:
    """Asks for another admin's approval to set the two-factor requirement. Commits."""
    await access.check(db, actor, MANAGE)
    current = (await effective(db, base)).mfa_required
    if current == value:
        raise PolicyError(f"Two-factor is already {'required' if value else 'optional'}.")
    try:
        req = await approvals.request_approval(
            db,
            actor,
            kind=MFA_KIND,
            environment_id=None,
            endpoint_id=None,
            target=f"policy:{MFA_KEY}",
            summary=(
                "Require two-factor sign-in for everyone"
                if value
                else "Stop requiring two-factor sign-in for everyone (roles can still require it)"
            ),
            plan=_mfa_plan(value),
            reason=reason,
        )
    except approvals.ApprovalError as exc:
        raise PolicyError(exc.message) from None
    await db.commit()
    return req


async def apply_mfa_change(
    db: AsyncSession, actor: Actor, base: Settings, request_id: UUID, value: bool
) -> tuple[bool, bool]:
    """Uses the requester's approved request for exactly this value and applies it.
    Commits. Sessions that skipped two-factor lose access on their next request once it
    is required (auth.service), so nothing else is needed here."""
    await access.check(db, actor, MANAGE)
    try:
        await approvals.aconsume(
            db,
            actor,
            request_id,
            kind=MFA_KIND,
            environment_id=None,
            endpoint_id=None,
            plan=_mfa_plan(value),
        )
    except approvals.ApprovalError as exc:
        raise PolicyError(exc.message) from None
    before = (await effective(db, base)).mfa_required
    await _store(db, actor, MFA_KEY, value)
    await db.flush()
    await arecord_event(
        db,
        AuditInput(
            actor,
            "settings.policy.set",
            "success",
            target=f"policy:{MFA_KEY}",
            approval_ref=str(request_id),
            before={"value": before},
            after={"value": value},
        ),
    )
    await db.commit()
    return before, value
