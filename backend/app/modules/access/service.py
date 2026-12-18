"""Grant storage behind `authorize()` (SEC §3).

Rules enforced here, not in routes:
- Default deny; grants inherit downward; explicit deny wins (authz.evaluate).
- No self-administration: nobody changes their own grants.
- No escalation: you can only grant or revoke permissions you hold yourself at that scope.
- The last active holder of `access.grant` can't be removed, so the org can't lock itself out.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.auth.models import AuthSession
from app.core.config import Settings
from app.modules.access.authz import (
    Actor,
    Grant,
    PermissionDenied,
    ScopeLevel,
    ScopePath,
    authorize,
    evaluate,
)
from app.modules.access.catalog import PERMISSIONS
from app.modules.access.models import AccessGrant, Role, RolePermission
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.employees.models import Employee

ORG_ID = "default"  # single self-hosted organization
ORG_SCOPE = ScopePath(((ScopeLevel.ORGANIZATION, ORG_ID),))


class AccessError(Exception):
    """A refused grant change. `message` is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def encode_scope(scope: ScopePath) -> str:
    return "/".join(f"{int(level)}:{ident}" for level, ident in scope.parts)


def decode_scope(raw: str) -> ScopePath:
    parts = []
    for item in raw.split("/"):
        level, _, ident = item.partition(":")
        parts.append((ScopeLevel(int(level)), ident))
    return ScopePath(tuple(parts))


def _grant_rows(
    employee_id: UUID,
) -> tuple[Select[tuple[str, str, str]], Select[tuple[str, str, str]]]:
    direct = select(AccessGrant.permission, AccessGrant.effect, AccessGrant.scope_path).where(
        AccessGrant.employee_id == employee_id, AccessGrant.permission.is_not(None)
    )
    via_role = (
        select(RolePermission.permission, AccessGrant.effect, AccessGrant.scope_path)
        .join(RolePermission, RolePermission.role_id == AccessGrant.role_id)
        .where(AccessGrant.employee_id == employee_id)
    )
    return direct, via_role  # type: ignore[return-value]


def _to_grants(rows: Iterable[Any]) -> list[Grant]:
    return [Grant(permission=p, scope=decode_scope(s), effect=e) for p, e, s in rows]


async def load_grants(db: AsyncSession, employee_id: UUID) -> list[Grant]:
    direct, via_role = _grant_rows(employee_id)
    rows = list((await db.execute(direct)).all()) + list((await db.execute(via_role)).all())
    return _to_grants(rows)


def load_grants_sync(db: Session, employee_id: UUID) -> list[Grant]:
    """Worker-side loader (DataCoreTask.revalidate)."""
    direct, via_role = _grant_rows(employee_id)
    return _to_grants(list(db.execute(direct).all()) + list(db.execute(via_role).all()))


async def check(
    db: AsyncSession, actor: Actor, permission: str, scope: ScopePath = ORG_SCOPE
) -> None:
    """Raises PermissionDenied unless allowed. Grants are read fresh on every call, so a
    revocation takes effect on the next request."""
    grants = await load_grants(db, actor.id) if actor.id else []
    authorize(actor, permission, scope, grants)


async def org_permissions(db: AsyncSession, actor: Actor) -> list[str]:
    """Permissions effective at organization scope (drives UI visibility only)."""
    grants = await load_grants(db, actor.id) if actor.id else []
    return sorted(p for p in PERMISSIONS if evaluate(actor, p, ORG_SCOPE, grants).allowed)


async def mfa_required_for(db: AsyncSession, settings: Settings, employee_id: UUID) -> bool:
    """Global policy, or any allowed role that requires MFA."""
    if settings.mfa_required:
        return True
    row = (
        await db.execute(
            select(Role.id)
            .join(AccessGrant, AccessGrant.role_id == Role.id)
            .where(
                AccessGrant.employee_id == employee_id,
                AccessGrant.effect == "allow",
                Role.mfa_required.is_(True),
            )
            .limit(1)
        )
    ).first()
    return row is not None


# ---- Views --------------------------------------------------------------------------


@dataclass(frozen=True)
class GrantView:
    id: UUID
    role_key: str | None
    role_name: str | None
    permission: str | None
    effect: str
    scope_path: str


async def list_grants(db: AsyncSession, employee_id: UUID) -> list[GrantView]:
    rows = (
        await db.execute(
            select(AccessGrant, Role)
            .outerjoin(Role, Role.id == AccessGrant.role_id)
            .where(AccessGrant.employee_id == employee_id)
            .order_by(AccessGrant.created_at)
        )
    ).all()
    return [
        GrantView(
            id=g.id,
            role_key=r.key if r else None,
            role_name=r.name if r else None,
            permission=g.permission,
            effect=g.effect,
            scope_path=g.scope_path,
        )
        for g, r in rows
    ]


async def list_roles(db: AsyncSession) -> list[tuple[Role, list[str]]]:
    roles = (await db.execute(select(Role).order_by(Role.name))).scalars().all()
    perms = (await db.execute(select(RolePermission))).scalars().all()
    by_role: dict[UUID, list[str]] = {}
    for rp in perms:
        by_role.setdefault(rp.role_id, []).append(rp.permission)
    return [(r, sorted(by_role.get(r.id, []))) for r in roles]


# ---- Changes ------------------------------------------------------------------------


async def _permissions_of(db: AsyncSession, role_id: UUID) -> list[str]:
    return list(
        (
            await db.execute(
                select(RolePermission.permission).where(RolePermission.role_id == role_id)
            )
        ).scalars()
    )


async def _require_holds(
    db: AsyncSession, actor: Actor, permissions: Iterable[str], scope: ScopePath
) -> None:
    grants = await load_grants(db, actor.id) if actor.id else []
    authorize(actor, "access.grant", scope, grants)
    missing = [p for p in permissions if not evaluate(actor, p, scope, grants).allowed]
    if missing:
        raise AccessError("You can only grant permissions you hold yourself.")


async def holds_everything_of(db: AsyncSession, actor: Actor, target_id: UUID) -> bool:
    """True when the actor holds every permission the target is allowed, at the target's
    scope. Account-recovery actions (password reset, MFA reset, invitation links) need it,
    so a helpdesk role can't take over an account more privileged than its own (KI-143)."""
    mine = await load_grants(db, actor.id) if actor.id else []
    theirs = await load_grants(db, target_id)
    return all(
        evaluate(actor, g.permission, g.scope, mine).allowed for g in theirs if g.effect == "allow"
    )


async def access_admins_remaining(db: AsyncSession, *, excluding: UUID | None = None) -> int:
    """Active employees who could still manage access at org scope."""
    ids = (
        await db.execute(
            select(Employee.id)
            .join(AccessGrant, AccessGrant.employee_id == Employee.id)
            .where(Employee.status == "active")
            .distinct()
        )
    ).scalars()
    count = 0
    for emp_id in ids:
        if emp_id == excluding:
            continue
        actor = Actor(id=emp_id, kind="employee")
        if evaluate(actor, "access.grant", ORG_SCOPE, await load_grants(db, emp_id)).allowed:
            count += 1
    return count


def _require_supported_scope(scope: ScopePath, permissions: Iterable[str]) -> None:
    """Grants go at organization, environment, cluster or endpoint scope. The caller builds
    the path from IDs it looked up (environments.service.resolve_scope)."""
    if scope == ORG_SCOPE:
        return
    if scope.parts[-1][0] > ScopeLevel.CONNECTION:
        raise AccessError("Grants below endpoint level aren't available yet.")
    if any(PERMISSIONS[p].org_only for p in permissions if p in PERMISSIONS):
        raise AccessError(
            "This includes organization-wide permissions (employees, access, audit); "
            "grant it organization-wide."
        )


async def _revoke_optional_sessions(db: AsyncSession, employee_id: UUID) -> None:
    """A newly required MFA takes effect immediately for sessions that skipped it."""
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.employee_id == employee_id,
            AuthSession.mfa_state == "optional",
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC), revoked_reason="mfa_policy")
    )


async def add_grant(
    db: AsyncSession,
    actor: Actor,
    target: Employee,
    *,
    role_key: str | None = None,
    permission: str | None = None,
    effect: str = "allow",
    scope: ScopePath = ORG_SCOPE,
) -> AccessGrant:
    """Validates, escalation-checks, stores and audits one grant. Commits."""
    if (role_key is None) == (permission is None):
        raise AccessError("Choose either a role or a permission.")
    if effect not in ("allow", "deny"):
        raise AccessError("Effect must be allow or deny.")
    if actor.id == target.id:
        raise AccessError("You can't change your own access.")
    role: Role | None = None
    if role_key is not None:
        role = (await db.execute(select(Role).where(Role.key == role_key))).scalar_one_or_none()
        if role is None:
            raise AccessError("Unknown role.")
        if role.archived_at is not None and effect == "allow":
            raise AccessError("This role is archived and can't be granted.")
        granted = await _permissions_of(db, role.id)
    else:
        assert permission is not None
        if permission not in PERMISSIONS:
            raise AccessError("Unknown permission.")
        granted = [permission]
    _require_supported_scope(scope, granted)
    await _require_holds(db, actor, granted, scope)

    scope_raw = encode_scope(scope)
    same = AccessGrant.role_id == role.id if role else AccessGrant.permission == permission
    dup = (
        await db.execute(
            select(AccessGrant.id).where(
                and_(
                    AccessGrant.employee_id == target.id,
                    same,
                    AccessGrant.effect == effect,
                    AccessGrant.scope_path == scope_raw,
                )
            )
        )
    ).first()
    if dup:
        raise AccessError("That grant already exists.")
    grant = AccessGrant(
        employee_id=target.id,
        role_id=role.id if role else None,
        permission=permission,
        effect=effect,
        scope_path=scope_raw,
        created_by=actor.id,
    )
    db.add(grant)
    await db.flush()
    if effect == "deny" and await access_admins_remaining(db) == 0:
        await db.rollback()
        raise AccessError("This would leave nobody able to manage access.")
    if role is not None and role.mfa_required and effect == "allow":
        await _revoke_optional_sessions(db, target.id)
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action="access.grant.add",
            outcome="success",
            target=f"employee:{target.id}",
            after={
                "grant_id": str(grant.id),
                "role": role_key,
                "permission": permission,
                "effect": effect,
                "scope": scope_raw,
            },
        ),
    )
    await db.commit()
    return grant


async def revoke_grant(db: AsyncSession, actor: Actor, target: Employee, grant_id: UUID) -> None:
    """Commits. The grant must belong to `target` (no IDOR via a foreign grant id)."""
    if actor.id == target.id:
        raise AccessError("You can't change your own access.")
    grant = (
        await db.execute(
            select(AccessGrant).where(
                AccessGrant.id == grant_id, AccessGrant.employee_id == target.id
            )
        )
    ).scalar_one_or_none()
    if grant is None:
        raise AccessError("Grant not found.")
    perms = await _permissions_of(db, grant.role_id) if grant.role_id else [grant.permission or ""]
    await _require_holds(db, actor, perms, decode_scope(grant.scope_path))
    before = {
        "grant_id": str(grant.id),
        "role_id": str(grant.role_id) if grant.role_id else None,
        "permission": grant.permission,
        "effect": grant.effect,
        "scope": grant.scope_path,
    }
    await db.delete(grant)
    await db.flush()
    if await access_admins_remaining(db) == 0:
        await db.rollback()
        raise AccessError("This would leave nobody able to manage access.")
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action="access.grant.revoke",
            outcome="success",
            target=f"employee:{target.id}",
            before=before,
        ),
    )
    await db.commit()


__all__ = [
    "ORG_SCOPE",
    "AccessError",
    "AccessGrant",
    "PermissionDenied",
    "Role",
    "add_grant",
    "check",
    "list_grants",
    "list_roles",
    "load_grants",
    "load_grants_sync",
    "mfa_required_for",
    "org_permissions",
    "revoke_grant",
]
