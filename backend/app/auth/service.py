"""Login, session resolution and logout (SEC §2). Route handlers stay thin and call these."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.mfa_models import MfaTotp, WebAuthnCredential
from app.auth.models import AuthSession
from app.auth.passwords import hash_password, needs_rehash, verify_password
from app.auth.tokens import hash_token, new_session_token
from app.core.config import Settings
from app.modules.access.authz import Actor
from app.modules.access.service import mfa_required_for
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.employees.models import Employee
from app.modules.employees.service import get_by_email

LoginFailure = Literal["bad_credentials", "locked", "disabled"]


@dataclass(frozen=True)
class LoginResult:
    employee: Employee | None
    token: str | None  # raw cookie value; returned once, never stored
    failure: LoginFailure | None


@dataclass(frozen=True)
class Principal:
    employee: Employee
    session: AuthSession

    @property
    def actor(self) -> Actor:
        return Actor(id=self.employee.id, kind="employee")


def _now() -> datetime:
    return datetime.now(UTC)


FULL_STATES = ("complete", "optional")


def is_fully_authenticated(settings: Settings, session: AuthSession) -> bool:
    """`optional` sessions lose access if policy starts requiring MFA mid-session."""
    if session.mfa_state == "complete":
        return True
    return session.mfa_state == "optional" and not settings.mfa_required


async def check_current_password(
    db: AsyncSession, settings: Settings, emp: Employee, password: str
) -> bool:
    """Re-checks a signed-in employee's password before a sensitive account change (KI-151).
    Wrong answers count towards the same lockout as sign-in; reaching it locks the account
    and ends all of its sessions, and nothing is checked while it is locked. Does not
    commit: the caller commits after recording the outcome."""
    now = _now()
    if emp.locked_until and emp.locked_until > now:
        return False
    if verify_password(emp.password_hash, password):
        emp.failed_login_count = 0
        return True
    emp.failed_login_count += 1
    if emp.failed_login_count >= settings.lockout_threshold:
        emp.locked_until = now + timedelta(minutes=settings.lockout_minutes)
        emp.failed_login_count = 0
        await db.execute(
            update(AuthSession)
            .where(AuthSession.employee_id == emp.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason="password_guessing")
        )
    return False


async def has_mfa_method(db: AsyncSession, employee_id: UUID) -> bool:
    """A confirmed authenticator app or at least one passkey. Recovery codes are only a
    backup and don't count."""
    totp = exists().where(MfaTotp.employee_id == employee_id, MfaTotp.confirmed_at.is_not(None))
    key = exists().where(WebAuthnCredential.employee_id == employee_id)
    return bool((await db.execute(select(totp | key))).scalar())


def create_session(
    db: AsyncSession,
    settings: Settings,
    employee_id: UUID,
    *,
    state: str,
    ip: str | None,
    user_agent: str | None,
) -> tuple[str, AuthSession]:
    """Always a new random token (no fixation). Sessions still awaiting MFA are short-lived."""
    now = _now()
    lifetime = (
        timedelta(hours=settings.session_absolute_hours)
        if state in FULL_STATES
        else timedelta(minutes=settings.mfa_pending_minutes)
    )
    token = new_session_token()
    sess = AuthSession(
        token_hash=hash_token(token),
        employee_id=employee_id,
        last_seen_at=now,
        expires_at=now + lifetime,
        ip=ip,
        user_agent=(user_agent or "")[:256] or None,
        mfa_state=state,
    )
    db.add(sess)
    return token, sess


async def upgrade_session(
    db: AsyncSession, settings: Settings, principal: Principal, *, method: str
) -> tuple[str, AuthSession]:
    """Completes MFA: revokes the pending session and issues a new full one (new token,
    so a token seen before MFA is worthless afterwards). Caller commits."""
    old = principal.session
    old.revoked_at = _now()
    old.revoked_reason = "mfa_upgrade"
    token, sess = create_session(
        db,
        settings,
        principal.employee.id,
        state="complete",
        ip=str(old.ip) if old.ip else None,
        user_agent=old.user_agent,
    )
    await arecord_event(
        db,
        AuditInput(
            actor=principal.actor,
            action="auth.mfa.verify",
            outcome="success",
            target=f"employee:{principal.employee.id}",
            detail={"method": method, "from_state": old.mfa_state},
        ),
    )
    return token, sess


async def login(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    ip: str | None,
    user_agent: str | None,
) -> LoginResult:
    emp = await get_by_email(db, email)
    # Always run exactly one Argon2 verification, found or not (timing equalization).
    ok = verify_password(emp.password_hash if emp else None, password)
    now = _now()

    failure: LoginFailure | None = None
    if emp is None or not ok:
        failure = "bad_credentials"
    elif emp.status != "active":
        failure = "disabled"
    elif emp.locked_until and emp.locked_until > now:
        failure = "locked"

    if failure is not None:
        if emp is not None and failure == "bad_credentials":
            emp.failed_login_count += 1
            if emp.failed_login_count >= settings.lockout_threshold:
                emp.locked_until = now + timedelta(minutes=settings.lockout_minutes)
                emp.failed_login_count = 0
        await arecord_event(
            db,
            AuditInput(
                actor=Actor(id=emp.id, kind="employee") if emp else Actor.anonymous(),
                action="auth.login",
                outcome="denied",
                target=f"employee:{emp.id}" if emp else None,
                detail={"reason": failure, "email": email.strip().lower()[:320], "ip": ip},
            ),
        )
        await db.commit()
        return LoginResult(None, None, failure)

    assert emp is not None and emp.password_hash is not None
    if needs_rehash(emp.password_hash):
        emp.password_hash = hash_password(password)
    emp.failed_login_count = 0
    emp.locked_until = None
    emp.last_login_at = now

    if await has_mfa_method(db, emp.id):
        state = "verify"
    elif await mfa_required_for(db, settings, emp.id):
        state = "enroll"
    else:
        state = "optional"
    token, _ = create_session(db, settings, emp.id, state=state, ip=ip, user_agent=user_agent)
    await arecord_event(
        db,
        AuditInput(
            actor=Actor(id=emp.id, kind="employee"),
            action="auth.login",
            outcome="success",
            target=f"employee:{emp.id}",
            detail={"method": "password", "ip": ip, "mfa_state": state},
        ),
    )
    await db.commit()
    return LoginResult(emp, token, None)


async def resolve_session(db: AsyncSession, settings: Settings, token: str) -> Principal | None:
    now = _now()
    row = (
        await db.execute(
            select(AuthSession, Employee)
            .join(Employee, Employee.id == AuthSession.employee_id)
            .where(AuthSession.token_hash == hash_token(token))
        )
    ).first()
    if row is None:
        return None
    sess, emp = row
    idle_deadline = sess.last_seen_at + timedelta(minutes=settings.session_idle_minutes)
    if sess.revoked_at is not None or sess.expires_at <= now or idle_deadline <= now:
        return None
    if emp.status != "active":
        return None
    if (now - sess.last_seen_at).total_seconds() > 60:  # throttle writes
        sess.last_seen_at = now
        await db.commit()
    return Principal(emp, sess)


async def logout(db: AsyncSession, principal: Principal) -> None:
    await db.execute(
        update(AuthSession)
        .where(AuthSession.id == principal.session.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now(), revoked_reason="logout")
    )
    await arecord_event(
        db,
        AuditInput(
            actor=principal.actor,
            action="auth.logout",
            outcome="success",
            target=f"session:{principal.session.id}",
        ),
    )
    await db.commit()
