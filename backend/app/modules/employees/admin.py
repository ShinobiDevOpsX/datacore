"""Employee lifecycle: invitations, activation, password reset, unlock, MFA reset,
sessions and account activity (SPEC Module 1, SEC §2).

Permission checks happen here (via access.service.check), so every caller, API or not,
is covered. Every change is audited; tokens and passwords never are.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.mfa_models import MfaRecoveryCode, MfaTotp, WebAuthnCredential
from app.auth.models import AuthSession
from app.auth.passwords import check_policy, hash_password
from app.auth.tokens import hash_token, new_session_token
from app.core.config import Settings
from app.core.mail import mail_configured, send_mail
from app.modules.access import service as access
from app.modules.access.authz import Actor
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.employees.models import Employee, EmployeeToken
from app.modules.employees.service import normalize_email

TokenPurpose = Literal["invite", "reset"]


class EmployeeError(Exception):
    """A refused operation. `message` is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class LinkResult:
    employee: Employee
    delivered: bool  # emailed to the employee
    link: str | None  # only when not delivered: shown once to the acting admin


def _now() -> datetime:
    return datetime.now(UTC)


def _actor_of(emp: Employee) -> Actor:
    return Actor(id=emp.id, kind="employee")


async def _audit(
    db: AsyncSession,
    actor: Actor,
    action: str,
    target: Employee | None,
    outcome: str = "success",
    **fields: Any,
) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action=action,
            outcome=outcome,  # type: ignore[arg-type]
            target=f"employee:{target.id}" if target else None,
            before=fields.pop("before", None),
            after=fields.pop("after", None),
            detail=fields or None,
        ),
    )


async def get_employee(db: AsyncSession, employee_id: UUID) -> Employee:
    emp = await db.get(Employee, employee_id)
    if emp is None:
        raise EmployeeError("Employee not found.")
    return emp


async def revoke_sessions(
    db: AsyncSession, employee_id: UUID, reason: str, *, keep: UUID | None = None
) -> int:
    stmt = (
        update(AuthSession)
        .where(AuthSession.employee_id == employee_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now(), revoked_reason=reason)
    )
    if keep is not None:
        stmt = stmt.where(AuthSession.id != keep)
    result = await db.execute(stmt)
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


# ---- Listing ------------------------------------------------------------------------


@dataclass(frozen=True)
class EmployeeSummary:
    employee: Employee
    roles: list[str]
    mfa_enabled: bool
    locked: bool


async def list_employees(db: AsyncSession, actor: Actor) -> list[EmployeeSummary]:
    await access.check(db, actor, "employee.read")
    emps = (await db.execute(select(Employee).order_by(Employee.display_name))).scalars().all()
    roles = (
        await db.execute(
            select(access.AccessGrant.employee_id, access.Role.name)
            .join(access.Role, access.Role.id == access.AccessGrant.role_id)
            .where(access.AccessGrant.effect == "allow")
        )
    ).all()
    by_emp: dict[UUID, list[str]] = {}
    for emp_id, name in roles:
        by_emp.setdefault(emp_id, []).append(name)
    totp = set(
        (
            await db.execute(select(MfaTotp.employee_id).where(MfaTotp.confirmed_at.is_not(None)))
        ).scalars()
    )
    keys = set((await db.execute(select(WebAuthnCredential.employee_id))).scalars())
    now = _now()
    return [
        EmployeeSummary(
            employee=e,
            roles=sorted(by_emp.get(e.id, [])),
            mfa_enabled=e.id in totp or e.id in keys,
            locked=bool(e.locked_until and e.locked_until > now),
        )
        for e in emps
    ]


# ---- Tokens -------------------------------------------------------------------------


def _new_token(
    db: AsyncSession, emp: Employee, purpose: TokenPurpose, lifetime: timedelta, by: UUID | None
) -> str:
    raw = new_session_token()
    db.add(
        EmployeeToken(
            employee_id=emp.id,
            purpose=purpose,
            token_hash=hash_token(raw),
            expires_at=_now() + lifetime,
            created_by=by,
        )
    )
    return raw


async def _invalidate_tokens(db: AsyncSession, employee_id: UUID, purpose: TokenPurpose) -> None:
    await db.execute(
        update(EmployeeToken)
        .where(
            EmployeeToken.employee_id == employee_id,
            EmployeeToken.purpose == purpose,
            EmployeeToken.used_at.is_(None),
        )
        .values(used_at=_now())
    )


async def _find_token(
    db: AsyncSession, raw: str, purpose: TokenPurpose, *, lock: bool = False
) -> tuple[EmployeeToken, Employee] | None:
    stmt = (
        select(EmployeeToken, Employee)
        .join(Employee, Employee.id == EmployeeToken.employee_id)
        .where(
            EmployeeToken.token_hash == hash_token(raw),
            EmployeeToken.purpose == purpose,
            EmployeeToken.used_at.is_(None),
            EmployeeToken.expires_at > _now(),
        )
    )
    if lock:
        stmt = stmt.with_for_update(of=EmployeeToken)
    row = (await db.execute(stmt)).first()
    return None if row is None else (row[0], row[1])


OUTRANKED = (
    "This employee holds permissions you don't. Ask someone who holds at least the same"
    " access to do this."
)


async def _require_outranks(db: AsyncSession, actor: Actor, emp: Employee) -> None:
    if not await access.holds_everything_of(db, actor, emp.id):
        raise EmployeeError(OUTRANKED)


def _link(settings: Settings, path: str, raw: str) -> str:
    # Token in the URL fragment: browsers never send it to servers or in Referer headers.
    return f"{settings.public_base_url.rstrip('/')}/{path}#token={raw}"


async def _deliver(
    settings: Settings, emp: Employee, subject: str, intro: str, link: str, valid_for: str
) -> bool:
    body = (
        f"Hello {emp.display_name},\n\n{intro}\n\n{link}\n\n"
        f"This link works once and expires in {valid_for}. If you didn't expect this "
        "email, you can ignore it.\n\n- DataCore\n"
    )
    return await send_mail(settings, emp.email, subject, body)


# ---- Invitations --------------------------------------------------------------------


async def invite(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    *,
    email: str,
    display_name: str,
    role_key: str | None,
) -> LinkResult:
    await access.check(db, actor, "employee.invite")
    if role_key:
        await access.check(db, actor, "access.grant")
    try:
        email = normalize_email(email)
    except ValueError:
        raise EmployeeError("Enter a valid email address.") from None
    name = display_name.strip()[:200]
    if not name:
        raise EmployeeError("Enter a name.")
    if (await db.execute(select(Employee.id).where(Employee.email == email))).first():
        raise EmployeeError("An employee with that email already exists.")
    emp = Employee(email=email, display_name=name, status="invited")
    db.add(emp)
    await db.flush()
    raw = _new_token(db, emp, "invite", timedelta(hours=settings.invite_valid_hours), actor.id)
    await _audit(
        db,
        actor,
        "employee.invite",
        emp,
        after={"email": email, "display_name": name, "role": role_key},
    )
    await db.commit()
    if role_key:
        try:
            await access.add_grant(db, actor, emp, role_key=role_key)
        except access.AccessError as exc:
            raise EmployeeError(f"Invited, but the role wasn't assigned: {exc.message}") from None
    link = _link(settings, "invite", raw)
    delivered = await _deliver(
        settings,
        emp,
        "You're invited to DataCore",
        "You've been invited to DataCore. Set your password here:",
        link,
        f"{settings.invite_valid_hours} hours",
    )
    return LinkResult(emp, delivered, None if delivered else link)


async def resend_invite(
    db: AsyncSession, settings: Settings, actor: Actor, employee_id: UUID
) -> LinkResult:
    await access.check(db, actor, "employee.invite")
    emp = await get_employee(db, employee_id)
    if emp.status != "invited":
        raise EmployeeError("Only pending invitations can be resent.")
    await _require_outranks(db, actor, emp)
    await _invalidate_tokens(db, emp.id, "invite")
    raw = _new_token(db, emp, "invite", timedelta(hours=settings.invite_valid_hours), actor.id)
    await _audit(db, actor, "employee.invite_resent", emp)
    await db.commit()
    link = _link(settings, "invite", raw)
    delivered = await _deliver(
        settings,
        emp,
        "You're invited to DataCore",
        "You've been invited to DataCore. Set your password here:",
        link,
        f"{settings.invite_valid_hours} hours",
    )
    return LinkResult(emp, delivered, None if delivered else link)


async def inspect_token(db: AsyncSession, raw: str, purpose: TokenPurpose) -> Employee | None:
    found = await _find_token(db, raw, purpose)
    if found is None:
        return None
    _, emp = found
    if purpose == "invite" and emp.status != "invited":
        return None
    if purpose == "reset" and emp.status != "active":
        return None
    return emp


async def accept_invite(db: AsyncSession, raw: str, password: str) -> Employee:
    found = await _find_token(db, raw, "invite", lock=True)
    if found is None or found[1].status != "invited":
        raise EmployeeError("This invitation link is invalid or has expired.")
    token, emp = found
    check_policy(password, email=emp.email)  # PasswordPolicyError propagates
    emp.password_hash = hash_password(password)
    emp.password_changed_at = _now()
    emp.status = "active"
    token.used_at = _now()
    await _audit(db, _actor_of(emp), "employee.invite_accepted", emp)
    await db.commit()
    return emp


# ---- Password reset -----------------------------------------------------------------


async def request_reset(db: AsyncSession, settings: Settings, email: str) -> None:
    """Self-service. Behaves the same whether or not the account exists."""
    try:
        email = normalize_email(email)
    except ValueError:
        return
    emp = (await db.execute(select(Employee).where(Employee.email == email))).scalar_one_or_none()
    if emp is None or emp.status != "active" or emp.password_hash is None:
        return
    await _invalidate_tokens(db, emp.id, "reset")
    raw = _new_token(db, emp, "reset", timedelta(minutes=settings.reset_valid_minutes), None)
    await _audit(db, _actor_of(emp), "auth.password_reset_requested", emp)
    await db.commit()
    await _deliver(
        settings,
        emp,
        "Reset your DataCore password",
        "Someone asked to reset your DataCore password. Choose a new one here:",
        _link(settings, "reset-password", raw),
        f"{settings.reset_valid_minutes} minutes",
    )


async def issue_reset(
    db: AsyncSession, settings: Settings, actor: Actor, employee_id: UUID
) -> LinkResult:
    await access.check(db, actor, "employee.password_reset")
    emp = await get_employee(db, employee_id)
    if actor.id == emp.id:
        raise EmployeeError("Use 'change password' for your own account.")
    if emp.status != "active":
        raise EmployeeError("Only active employees can reset a password.")
    await _require_outranks(db, actor, emp)
    await _invalidate_tokens(db, emp.id, "reset")
    raw = _new_token(db, emp, "reset", timedelta(minutes=settings.reset_valid_minutes), actor.id)
    await _audit(
        db, actor, "employee.password_reset_issued", emp, delivered=mail_configured(settings)
    )
    await db.commit()
    link = _link(settings, "reset-password", raw)
    delivered = await _deliver(
        settings,
        emp,
        "Reset your DataCore password",
        "An administrator started a password reset for your account. Choose a new one here:",
        link,
        f"{settings.reset_valid_minutes} minutes",
    )
    return LinkResult(emp, delivered, None if delivered else link)


async def complete_reset(db: AsyncSession, raw: str, password: str) -> Employee:
    found = await _find_token(db, raw, "reset", lock=True)
    if found is None or found[1].status != "active":
        raise EmployeeError("This reset link is invalid or has expired.")
    token, emp = found
    check_policy(password, email=emp.email)
    emp.password_hash = hash_password(password)
    emp.password_changed_at = _now()
    emp.failed_login_count = 0
    emp.locked_until = None
    token.used_at = _now()
    await _invalidate_tokens(db, emp.id, "reset")
    revoked = await revoke_sessions(db, emp.id, "password_reset")
    # MFA is untouched: the next sign-in still needs the second factor.
    await _audit(db, _actor_of(emp), "auth.password_reset", emp, sessions_revoked=revoked)
    await db.commit()
    return emp


async def change_password(
    db: AsyncSession, settings: Settings, emp: Employee, session_id: UUID, current: str, new: str
) -> None:
    from app.auth.service import check_current_password

    if not await check_current_password(db, settings, emp, current):
        await _audit(
            db, _actor_of(emp), "auth.password_change", emp, "denied", reason="bad_password"
        )
        await db.commit()
        raise EmployeeError("Current password is incorrect.")
    if current == new:
        raise EmployeeError("Choose a different password.")
    check_policy(new, email=emp.email)
    emp.password_hash = hash_password(new)
    emp.password_changed_at = _now()
    revoked = await revoke_sessions(db, emp.id, "password_change", keep=session_id)
    await _audit(db, _actor_of(emp), "auth.password_change", emp, sessions_revoked=revoked)
    await db.commit()


# ---- Status, lockout, MFA reset -----------------------------------------------------


async def update_details(
    db: AsyncSession, actor: Actor, employee_id: UUID, display_name: str
) -> Employee:
    await access.check(db, actor, "employee.update")
    emp = await get_employee(db, employee_id)
    name = display_name.strip()[:200]
    if not name:
        raise EmployeeError("Enter a name.")
    before = {"display_name": emp.display_name}
    emp.display_name = name
    await _audit(db, actor, "employee.update", emp, before=before, after={"display_name": name})
    await db.commit()
    return emp


async def set_active(db: AsyncSession, actor: Actor, employee_id: UUID, active: bool) -> Employee:
    await access.check(db, actor, "employee.disable")
    emp = await get_employee(db, employee_id)
    if actor.id == emp.id:
        raise EmployeeError("You can't change your own status.")
    before = {"status": emp.status}
    if active:
        if emp.status != "disabled":
            raise EmployeeError("Employee isn't disabled.")
        emp.status = "active" if emp.password_hash else "invited"
    else:
        if emp.status == "disabled":
            raise EmployeeError("Employee is already disabled.")
        emp.status = "disabled"
        await db.flush()
        if await access.access_admins_remaining(db) == 0:
            await db.rollback()
            raise EmployeeError("This would leave nobody able to manage access.")
        await revoke_sessions(db, emp.id, "employee_disabled")
        await _invalidate_tokens(db, emp.id, "invite")
        await _invalidate_tokens(db, emp.id, "reset")
    await _audit(
        db,
        actor,
        "employee.enable" if active else "employee.disable",
        emp,
        before=before,
        after={"status": emp.status},
    )
    await db.commit()
    return emp


async def unlock(db: AsyncSession, actor: Actor, employee_id: UUID) -> Employee:
    await access.check(db, actor, "employee.unlock")
    emp = await get_employee(db, employee_id)
    emp.locked_until = None
    emp.failed_login_count = 0
    await _audit(db, actor, "employee.unlock", emp)
    await db.commit()
    return emp


async def reset_mfa(db: AsyncSession, actor: Actor, employee_id: UUID) -> Employee:
    """Lost-device recovery: removes every factor and signs the employee out. Their next
    sign-in must enrol a new factor (if policy requires one)."""
    await access.check(db, actor, "employee.mfa_reset")
    emp = await get_employee(db, employee_id)
    if actor.id == emp.id:
        raise EmployeeError("You can't reset your own MFA. Ask another administrator.")
    await _require_outranks(db, actor, emp)
    for model in (MfaTotp, WebAuthnCredential, MfaRecoveryCode):
        await db.execute(delete(model).where(model.employee_id == emp.id))
    revoked = await revoke_sessions(db, emp.id, "mfa_reset")
    await _audit(db, actor, "employee.mfa_reset", emp, sessions_revoked=revoked)
    await db.commit()
    return emp


# ---- Sessions and activity ----------------------------------------------------------


async def list_sessions(db: AsyncSession, employee_id: UUID) -> list[AuthSession]:
    now = _now()
    return list(
        (
            await db.execute(
                select(AuthSession)
                .where(
                    AuthSession.employee_id == employee_id,
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > now,
                )
                .order_by(AuthSession.last_seen_at.desc())
            )
        ).scalars()
    )


async def revoke_own_session(db: AsyncSession, emp: Employee, session_id: UUID) -> None:
    result = await db.execute(
        update(AuthSession)
        .where(
            AuthSession.id == session_id,
            AuthSession.employee_id == emp.id,  # only your own sessions
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=_now(), revoked_reason="user_revoked")
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise EmployeeError("Session not found.")
    await _audit(db, _actor_of(emp), "auth.session_revoke", emp, session_id=str(session_id))
    await db.commit()


async def admin_revoke_sessions(db: AsyncSession, actor: Actor, employee_id: UUID) -> int:
    await access.check(db, actor, "employee.session.revoke")
    emp = await get_employee(db, employee_id)
    count = await revoke_sessions(db, emp.id, "admin_revoked")
    await _audit(db, actor, "employee.sessions_revoked", emp, count=count)
    await db.commit()
    return count


async def activity(db: AsyncSession, employee_id: UUID, limit: int = 50) -> list[AuditEvent]:
    """Events by or about the employee, newest first."""
    return list(
        (
            await db.execute(
                select(AuditEvent)
                .where(
                    or_(
                        AuditEvent.actor_id == employee_id,
                        AuditEvent.target == f"employee:{employee_id}",
                    )
                )
                .order_by(AuditEvent.id.desc())
                .limit(min(max(limit, 1), 200))
            )
        ).scalars()
    )


async def count_employees(db: AsyncSession) -> int:
    return int((await db.execute(select(func.count()).select_from(Employee))).scalar_one())
