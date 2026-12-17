"""First-run setup: create the first admin from the web with a one-time code (D-113).

Setup is open only while no employee exists. The code is issued on the server
(`python -m app.cli setup-code`), so only someone with shell access to the server can create
the first admin; a fresh install reached first by anyone else can't be taken over. The code
is never logged, only its SHA-256 is stored, it expires, and a few wrong tries void it. Once
an employee exists, setup is closed for good: there is no way to reopen it from the UI. If
every admin is lost, the break-glass path is `app.cli grant-role` on the server.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.auth.models import SetupCode
from app.auth.passwords import check_policy, hash_password
from app.modules.access.authz import Actor
from app.modules.access.models import AccessGrant, Role
from app.modules.access.service import ORG_SCOPE, encode_scope
from app.modules.audit.service import AuditInput, arecord_event, record_event
from app.modules.employees.models import Employee
from app.modules.employees.service import normalize_email

CODE_TTL = timedelta(minutes=30)
MAX_FAILED_ATTEMPTS = 5
ADMIN_ROLE = "admin"
# Base32 without look-alike characters (no 0/O, 1/I/L); 20 characters ~ 98 bits.
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_SYSTEM = Actor(id=None, kind="system")


class SetupClosed(Exception):
    """An employee exists: setup is closed."""


class SetupCodeInvalid(Exception):
    """No valid code: wrong, expired, used up, or none issued."""


def _normalize(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _hash(code: str) -> str:
    return hashlib.sha256(_normalize(code).encode()).hexdigest()


def _new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(20))
    return "-".join(raw[i : i + 5] for i in range(0, 20, 5))


async def setup_required(db: AsyncSession) -> bool:
    return not (await db.execute(select(Employee.id).limit(1))).first()


def issue_code(session: Session, now: datetime | None = None) -> tuple[str, datetime]:
    """Replaces any earlier code. Raises SetupClosed once an employee exists."""
    now = now or datetime.now(UTC)
    if session.execute(select(Employee.id).limit(1)).first():
        raise SetupClosed
    code = _new_code()
    expires = now + CODE_TTL
    session.execute(delete(SetupCode))
    session.add(SetupCode(id=1, code_hash=_hash(code), expires_at=expires, failed_attempts=0))
    record_event(
        session,
        AuditInput(
            actor=_SYSTEM,
            action="setup.code_issued",
            outcome="success",
            after={"expires_at": expires.isoformat(), "via": "cli"},
        ),
    )
    session.flush()
    return code, expires


@dataclass
class SetupResult:
    employee: Employee


async def complete_setup(
    db: AsyncSession,
    *,
    code: str,
    email: str,
    display_name: str,
    password: str,
    ip: str | None,
    now: datetime | None = None,
) -> SetupResult:
    """Creates the first employee with the admin role, org-wide, and deletes the code.

    Raises SetupClosed, SetupCodeInvalid, ValueError (bad email) or PasswordPolicyError.
    A wrong code is counted and committed by the caller before raising.
    """
    now = now or datetime.now(UTC)
    # The row lock serializes concurrent attempts; the first to finish deletes the row,
    # so the others find setup closed.
    row = (
        await db.execute(select(SetupCode).where(SetupCode.id == 1).with_for_update())
    ).scalar_one_or_none()
    if await db.scalar(select(func.count()).select_from(Employee)):
        raise SetupClosed
    if row is None or row.expires_at <= now or row.failed_attempts >= MAX_FAILED_ATTEMPTS:
        raise SetupCodeInvalid
    if not hmac.compare_digest(row.code_hash, _hash(code)):
        row.failed_attempts += 1
        await arecord_event(
            db,
            AuditInput(
                actor=_SYSTEM,
                action="setup.complete",
                outcome="denied",
                detail={"reason": "wrong_code", "failed_attempts": row.failed_attempts, "ip": ip},
            ),
        )
        await db.commit()
        raise SetupCodeInvalid

    email = normalize_email(email)
    check_policy(password, email=email)
    role = (await db.execute(select(Role).where(Role.key == ADMIN_ROLE))).scalar_one()
    emp = Employee(
        email=email,
        display_name=display_name.strip()[:200],
        status="active",
        password_hash=hash_password(password),
        password_changed_at=now,
    )
    db.add(emp)
    await db.flush()
    db.add(
        AccessGrant(
            employee_id=emp.id, role_id=role.id, effect="allow", scope_path=encode_scope(ORG_SCOPE)
        )
    )
    await db.delete(row)
    await arecord_event(
        db,
        AuditInput(
            actor=_SYSTEM,
            action="employee.create",
            outcome="success",
            target=f"employee:{emp.id}",
            after={"email": emp.email, "display_name": emp.display_name, "via": "setup"},
        ),
    )
    await arecord_event(
        db,
        AuditInput(
            actor=_SYSTEM,
            action="setup.complete",
            outcome="success",
            target=f"employee:{emp.id}",
            after={"role": ADMIN_ROLE, "scope": "organization", "ip": ip},
        ),
    )
    await db.commit()
    return SetupResult(employee=emp)
