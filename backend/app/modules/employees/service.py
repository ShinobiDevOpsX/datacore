"""Employee service. Other modules call this, never the ORM model directly."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.auth.passwords import check_policy, hash_password
from app.modules.employees.models import Employee


class EmployeeExists(Exception):
    pass


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    local, sep, domain = email.partition("@")
    if not sep or not local or "." not in domain or len(email) > 320 or " " in email:
        raise ValueError("invalid email address")
    return email


def create_employee_sync(
    session: Session, *, email: str, display_name: str, password: str | None
) -> Employee:
    email = normalize_email(email)
    if session.execute(select(Employee.id).where(Employee.email == email)).first():
        raise EmployeeExists(email)
    emp = Employee(email=email, display_name=display_name.strip()[:200], status="active")
    if password is not None:
        check_policy(password, email=email)
        emp.password_hash = hash_password(password)
        emp.password_changed_at = datetime.now(UTC)
    session.add(emp)
    session.flush()
    return emp


async def get_by_email(session: AsyncSession, email: str) -> Employee | None:
    try:
        email = normalize_email(email)
    except ValueError:
        return None
    return (
        await session.execute(select(Employee).where(Employee.email == email))
    ).scalar_one_or_none()
