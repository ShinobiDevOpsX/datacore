"""Custom roles (Phase 16b, D-115, D-119).

Built-in roles are read-only. A custom role is a named set of catalogue permissions. The
rules, all checked here, server-side:

- `role.manage` organization-wide, and no escalation: every permission a role has before
  or after a change must be one you hold yourself organization-wide.
- You can't change, archive or delete a role you hold yourself (as with grants, you can't
  change your own access).
- A change that would leave nobody able to manage access is refused.
- Archiving hides a role from new grants; people who have it keep it until revoked. Only a
  role nobody holds (in any grant) can be deleted.
- Every change is audited with before and after. Grants are read fresh on each request and
  in workers, so changes take effect immediately.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import AuthSession
from app.modules.access.authz import Actor, authorize, evaluate
from app.modules.access.catalog import PERMISSIONS
from app.modules.access.models import AccessGrant, Role, RolePermission
from app.modules.access.service import (
    ORG_SCOPE,
    AccessError,
    access_admins_remaining,
    load_grants,
)
from app.modules.audit.service import AuditInput, arecord_event

PERMISSION = "role.manage"
KEY_PREFIX = "custom."
NAME_MAX = 100
DESCRIPTION_MAX = 500


async def _require_manage(db: AsyncSession, actor: Actor, permissions: set[str]) -> None:
    grants = await load_grants(db, actor.id) if actor.id else []
    authorize(actor, PERMISSION, ORG_SCOPE, grants)
    missing = sorted(p for p in permissions if not evaluate(actor, p, ORG_SCOPE, grants).allowed)
    if missing:
        raise AccessError(
            "You can only use permissions you hold yourself organization-wide. Missing: "
            + ", ".join(missing)
        )


def _clean_permissions(permissions: list[str]) -> set[str]:
    out = set(permissions)
    unknown = sorted(p for p in out if p not in PERMISSIONS)
    if unknown:
        raise AccessError("Unknown permission: " + ", ".join(unknown))
    if not out:
        raise AccessError("Choose at least one permission.")
    return out


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > NAME_MAX:
        raise AccessError(f"The name must be 1 to {NAME_MAX} characters.")
    return name


def _clean_description(description: str) -> str:
    description = description.strip()
    if len(description) > DESCRIPTION_MAX:
        raise AccessError(f"The description must be at most {DESCRIPTION_MAX} characters.")
    return description


async def _name_taken(db: AsyncSession, name: str, excluding: UUID | None = None) -> bool:
    q = select(Role.id).where(func.lower(Role.name) == name.lower())
    if excluding is not None:
        q = q.where(Role.id != excluding)
    return (await db.execute(q.limit(1))).first() is not None


async def _new_key(db: AsyncSession, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "role"
    key, n = f"{KEY_PREFIX}{slug}", 2
    while (await db.execute(select(Role.id).where(Role.key == key))).first():
        key, n = f"{KEY_PREFIX}{slug}-{n}", n + 1
    return key


async def permissions_of(db: AsyncSession, role_id: UUID) -> set[str]:
    rows = await db.execute(
        select(RolePermission.permission).where(RolePermission.role_id == role_id)
    )
    return set(rows.scalars())


async def holders(db: AsyncSession) -> dict[UUID, int]:
    """Role id -> number of distinct people with any grant of it."""
    rows = await db.execute(
        select(AccessGrant.role_id, func.count(func.distinct(AccessGrant.employee_id)))
        .where(AccessGrant.role_id.is_not(None))
        .group_by(AccessGrant.role_id)
    )
    return {rid: int(n) for rid, n in rows.all() if rid is not None}


async def _custom(db: AsyncSession, actor: Actor, role_id: UUID) -> Role:
    # Default deny first: without role.manage, nothing else about the role is revealed.
    await _require_manage(db, actor, set())
    role = (
        await db.execute(select(Role).where(Role.id == role_id).with_for_update())
    ).scalar_one_or_none()
    if role is None:
        raise AccessError("Role not found.")
    if role.built_in:
        raise AccessError("Built-in roles can't be changed.")
    if actor.id is not None:
        mine = await db.execute(
            select(AccessGrant.id)
            .where(AccessGrant.role_id == role.id, AccessGrant.employee_id == actor.id)
            .limit(1)
        )
        if mine.first():
            raise AccessError("You can't change a role you hold yourself.")
    return role


async def _revoke_optional_sessions_of_holders(db: AsyncSession, role_id: UUID) -> None:
    """Turning on the role's MFA requirement takes effect for sessions that skipped MFA."""
    ids = select(AccessGrant.employee_id).where(
        AccessGrant.role_id == role_id, AccessGrant.effect == "allow"
    )
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.employee_id.in_(ids),
            AuthSession.mfa_state == "optional",
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC), revoked_reason="mfa_policy")
    )


def _snapshot(role: Role, permissions: set[str]) -> dict[str, object]:
    return {
        "key": role.key,
        "name": role.name,
        "description": role.description,
        "mfa_required": role.mfa_required,
        "permissions": sorted(permissions),
        "archived": role.archived_at is not None,
    }


async def _audit(
    db: AsyncSession,
    actor: Actor,
    action: str,
    role: Role,
    before: dict[str, object] | None,
    after: dict[str, object] | None,
) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action=action,
            outcome="success",
            target=f"role:{role.id}",
            before=before,
            after=after,
        ),
    )


async def create_role(
    db: AsyncSession,
    actor: Actor,
    *,
    name: str,
    description: str,
    permissions: list[str],
    mfa_required: bool,
) -> Role:
    perms = _clean_permissions(permissions)
    await _require_manage(db, actor, perms)
    name, description = _clean_name(name), _clean_description(description)
    if await _name_taken(db, name):
        raise AccessError("A role with that name already exists.")
    role = Role(
        key=await _new_key(db, name),
        name=name,
        description=description,
        built_in=False,
        mfa_required=mfa_required,
    )
    db.add(role)
    await db.flush()
    db.add_all(RolePermission(role_id=role.id, permission=p) for p in sorted(perms))
    await db.flush()
    await _audit(db, actor, "role.create", role, None, _snapshot(role, perms))
    await db.commit()
    return role


async def update_role(
    db: AsyncSession,
    actor: Actor,
    role_id: UUID,
    *,
    name: str | None = None,
    description: str | None = None,
    permissions: list[str] | None = None,
    mfa_required: bool | None = None,
) -> Role:
    role = await _custom(db, actor, role_id)
    if role.archived_at is not None:
        raise AccessError("This role is archived. Restore it before changing it.")
    old = await permissions_of(db, role.id)
    new = _clean_permissions(permissions) if permissions is not None else old
    await _require_manage(db, actor, old | new)
    before = _snapshot(role, old)
    if name is not None:
        name = _clean_name(name)
        if await _name_taken(db, name, excluding=role.id):
            raise AccessError("A role with that name already exists.")
        role.name = name
    if description is not None:
        role.description = _clean_description(description)
    mfa_turned_on = mfa_required is True and not role.mfa_required
    if mfa_required is not None:
        role.mfa_required = mfa_required
    if new != old:
        await db.execute(
            delete(RolePermission).where(
                RolePermission.role_id == role.id, RolePermission.permission.in_(old - new)
            )
        )
        db.add_all(RolePermission(role_id=role.id, permission=p) for p in sorted(new - old))
    await db.flush()
    if "access.grant" in old - new and await access_admins_remaining(db) == 0:
        await db.rollback()
        raise AccessError("This would leave nobody able to manage access.")
    if mfa_turned_on:
        await _revoke_optional_sessions_of_holders(db, role.id)
    await _audit(db, actor, "role.update", role, before, _snapshot(role, new))
    await db.commit()
    return role


async def set_archived(db: AsyncSession, actor: Actor, role_id: UUID, archived: bool) -> Role:
    role = await _custom(db, actor, role_id)
    perms = await permissions_of(db, role.id)
    await _require_manage(db, actor, perms)
    if (role.archived_at is not None) == archived:
        return role
    before = _snapshot(role, perms)
    role.archived_at = datetime.now(UTC) if archived else None
    await db.flush()
    action = "role.archive" if archived else "role.restore"
    await _audit(db, actor, action, role, before, _snapshot(role, perms))
    await db.commit()
    return role


async def delete_role(db: AsyncSession, actor: Actor, role_id: UUID) -> None:
    role = await _custom(db, actor, role_id)
    perms = await permissions_of(db, role.id)
    await _require_manage(db, actor, perms)
    count = (await holders(db)).get(role.id, 0)
    if count:
        raise AccessError(
            f"{count} {'person has' if count == 1 else 'people have'} this role. "
            "Archive it instead, or revoke it from them first."
        )
    await _audit(db, actor, "role.delete", role, _snapshot(role, perms), None)
    await db.delete(role)
    await db.commit()
