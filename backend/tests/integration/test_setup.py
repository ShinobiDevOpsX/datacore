"""First-run setup page (D-113): open only with no employees, one-time server-issued code,
closes for good, safe against concurrent attempts. Runs on its own freshly migrated database,
because setup needs an empty employee table."""

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.auth import setup as setup_service
from app.auth.models import SetupCode
from app.core.config import get_settings
from app.core.db import get_session
from app.main import create_app
from app.modules.access.models import AccessGrant, Role
from app.modules.access.service import ORG_SCOPE, encode_scope
from app.modules.audit.models import AuditEvent
from app.modules.employees.models import Employee

pytestmark = pytest.mark.integration

DB_URL = os.environ.get("TEST_DATABASE_URL")
REDIS_URL = os.environ.get("TEST_REDIS_URL")
if not (DB_URL and REDIS_URL):
    pytest.skip("TEST_DATABASE_URL and TEST_REDIS_URL required", allow_module_level=True)

PASSWORD = "correct horse battery staple"
COOKIE = "__Host-datacore_session"


@pytest.fixture(scope="module")
def fresh_url() -> Iterator[str]:
    base = make_url(DB_URL)  # type: ignore[arg-type]
    name = f"dc_setup_{uuid.uuid4().hex[:8]}"
    admin = create_engine(base, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    env = {**os.environ, "DATACORE_DATABASE_URL": url}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env=env,
        capture_output=True,
    )
    try:
        yield url
    finally:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def sync_db(fresh_url: str) -> Iterator[Any]:
    eng = create_engine(fresh_url, poolclass=NullPool)
    with eng.begin() as c:  # each test starts with no employees and no code
        c.execute(text("TRUNCATE employee, setup_code CASCADE"))
    yield eng
    eng.dispose()


@pytest.fixture
def client(fresh_url: str, sync_db: Any) -> Iterator[TestClient]:
    settings = get_settings().model_copy(update={"login_rate_per_ip": 1000})
    app = create_app(settings)

    async def session() -> AsyncIterator[AsyncSession]:
        eng = create_async_engine(fresh_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(eng, expire_on_commit=False)() as s:
                yield s
        finally:
            await eng.dispose()

    app.dependency_overrides[get_session] = session
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def issue(sync_db: Any) -> str:
    with Session(sync_db) as s:
        code, _ = setup_service.issue_code(s)
        s.commit()
    return code


def body(code: str, **kw: str) -> dict[str, str]:
    return {
        "code": code,
        "email": kw.get("email", "First.Admin@Example.com"),
        "display_name": kw.get("display_name", "First Admin"),
        "password": kw.get("password", PASSWORD),
    }


def test_setup_creates_one_admin_and_closes_for_good(client: TestClient, sync_db: Any) -> None:
    assert client.get("/api/setup/status").json() == {"required": True}
    code = issue(sync_db)
    assert len(code) == 23 and code.count("-") == 3

    # Lower case and without dashes is accepted (typing a code from a terminal).
    r = client.post("/api/setup", json=body(code.lower().replace("-", " ")))
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["employee"]["email"] == "first.admin@example.com"
    assert out["mfa"]["state"] in ("enroll", "complete")
    assert COOKIE in r.cookies or COOKIE in client.cookies

    with Session(sync_db) as s:
        emp = s.execute(select(Employee)).scalar_one()
        grant = s.execute(
            select(AccessGrant, Role.key).join(Role, Role.id == AccessGrant.role_id)
        ).one()
        assert grant[1] == "admin" and grant[0].employee_id == emp.id
        assert grant[0].scope_path == encode_scope(ORG_SCOPE) and grant[0].effect == "allow"
        assert s.scalar(select(func.count()).select_from(SetupCode)) == 0  # single use
        actions = set(s.scalars(select(AuditEvent.action)).all())
        assert {"setup.code_issued", "setup.complete", "employee.create"} <= actions
        assert code not in str(s.execute(text("SELECT * FROM audit_event")).all())

    assert client.get("/api/setup/status").json() == {"required": False}
    again = client.post("/api/setup", json=body(code, email="second@example.com"))
    assert again.status_code == 409
    with Session(sync_db) as s, pytest.raises(setup_service.SetupClosed):
        setup_service.issue_code(s)


def test_no_code_or_wrong_code_is_refused_and_counted(client: TestClient, sync_db: Any) -> None:
    assert client.post("/api/setup", json=body("AAAAA-BBBBB-CCCCC-DDDDD")).status_code == 403
    code = issue(sync_db)
    for _ in range(setup_service.MAX_FAILED_ATTEMPTS):
        assert client.post("/api/setup", json=body("AAAAA-BBBBB-CCCCC-DDDDD")).status_code == 403
    # Used up: even the right code no longer works; a new one must be issued.
    assert client.post("/api/setup", json=body(code)).status_code == 403
    with Session(sync_db) as s:
        assert s.scalar(select(func.count()).select_from(Employee)) == 0
    assert client.post("/api/setup", json=body(issue(sync_db))).status_code == 201


def test_expired_code_is_refused(client: TestClient, sync_db: Any) -> None:
    code = issue(sync_db)
    with sync_db.begin() as c:
        c.execute(update(SetupCode).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert client.post("/api/setup", json=body(code)).status_code == 403


def test_weak_password_or_bad_email_keeps_the_code(client: TestClient, sync_db: Any) -> None:
    code = issue(sync_db)
    assert client.post("/api/setup", json=body(code, password="short")).status_code == 422
    assert client.post("/api/setup", json=body(code, email="not-an-email")).status_code == 422
    assert client.post("/api/setup", json=body(code)).status_code == 201


def test_cross_site_setup_is_refused(client: TestClient, sync_db: Any) -> None:
    code = issue(sync_db)
    r = client.post("/api/setup", json=body(code), headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    with Session(sync_db) as s:
        assert s.scalar(select(func.count()).select_from(Employee)) == 0


def test_concurrent_attempts_create_exactly_one_admin(fresh_url: str, sync_db: Any) -> None:
    code = issue(sync_db)

    async def attempt(eng: Any, email: str) -> str:
        async with async_sessionmaker(eng, expire_on_commit=False)() as s:
            try:
                await setup_service.complete_setup(
                    s, code=code, email=email, display_name="X", password=PASSWORD, ip=None
                )
                return "ok"
            except (setup_service.SetupClosed, setup_service.SetupCodeInvalid) as exc:
                return type(exc).__name__

    async def run() -> list[str]:
        eng = create_async_engine(fresh_url, poolclass=NullPool)
        try:
            return list(
                await asyncio.gather(*(attempt(eng, f"a{i}@example.com") for i in range(4)))
            )
        finally:
            await eng.dispose()

    results = asyncio.run(run())
    assert results.count("ok") == 1, results
    with Session(sync_db) as s:
        assert s.scalar(select(func.count()).select_from(Employee)) == 1
