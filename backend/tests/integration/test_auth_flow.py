"""End-to-end auth flow against a disposable PostgreSQL 17 and Redis (Phase 2a)."""

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import Session

from app.auth.models import AuthSession
from app.core.config import get_settings
from app.core.ratelimit import RateLimiter
from app.main import create_app
from app.modules.audit.models import AuditEvent
from app.modules.employees.models import Employee
from app.modules.employees.service import create_employee_sync

pytestmark = pytest.mark.integration

DB_URL = os.environ.get("TEST_DATABASE_URL")
REDIS_URL = os.environ.get("TEST_REDIS_URL")
if not (DB_URL and REDIS_URL):
    pytest.skip("TEST_DATABASE_URL and TEST_REDIS_URL required", allow_module_level=True)

PASSWORD = "correct horse battery staple"
COOKIE = "__Host-datacore_session"


@pytest.fixture(scope="module")
def engine() -> Iterator[Any]:
    eng = create_engine(DB_URL)  # type: ignore[arg-type]
    yield eng
    eng.dispose()


def make_employee(engine: Any, status: str = "active") -> str:
    email = f"user-{uuid.uuid4().hex[:10]}@example.com"
    with Session(engine) as s:
        emp = create_employee_sync(s, email=email, display_name="Test User", password=PASSWORD)
        emp.status = status
        s.commit()
    return email


def client_for(**overrides: Any) -> TestClient:
    base = {"login_rate_per_ip": 1000, "login_rate_per_account": 1000}
    base.update(overrides)
    settings = get_settings().model_copy(update=base)
    return TestClient(create_app(settings), base_url="https://testserver")


@pytest.fixture
def client() -> Iterator[TestClient]:
    with client_for() as c:
        yield c


def login(c: TestClient, email: str, password: str = PASSWORD, **headers: str) -> Any:
    return c.post("/api/auth/login", json={"email": email, "password": password}, headers=headers)


def test_login_sets_hardened_cookie_and_stores_only_token_hash(
    client: TestClient, engine: Any
) -> None:
    email = make_employee(engine)
    r = login(client, email)
    assert r.status_code == 200
    body = r.json()
    assert body["employee"]["email"] == email and len(body["csrf_token"]) == 64
    assert "password" not in r.text
    cookie = r.headers["set-cookie"]
    for attr in (f"{COOKIE}=", "HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert attr in cookie
    assert "Domain" not in cookie
    raw = client.cookies.get(COOKIE)
    assert raw
    with Session(engine) as s:
        hashes = s.execute(select(AuthSession.token_hash)).scalars().all()
    assert raw not in hashes


def test_wrong_password_and_unknown_user_look_identical(client: TestClient, engine: Any) -> None:
    email = make_employee(engine)
    a = login(client, email, "wrong password entirely")
    b = login(client, f"nobody-{uuid.uuid4().hex}@example.com")
    assert a.status_code == b.status_code == 401
    strip = lambda r: {k: v for k, v in r.json()["error"].items() if k != "request_id"}  # noqa: E731
    assert (
        strip(a) == strip(b) == {"code": "unauthenticated", "message": "Invalid email or password."}
    )


def test_disabled_employee_cannot_login(client: TestClient, engine: Any) -> None:
    email = make_employee(engine, status="disabled")
    assert login(client, email).status_code == 401


def test_lockout_after_consecutive_failures(engine: Any) -> None:
    email = make_employee(engine)
    with client_for(lockout_threshold=3) as c:
        for _ in range(3):
            assert login(c, email, "nope nope nope").status_code == 401
        assert login(c, email).status_code == 401  # locked even with right password
    with Session(engine) as s:
        emp = s.execute(select(Employee).where(Employee.email == email)).scalar_one()
        assert emp.locked_until is not None
        reasons = [
            e.detail["reason"]
            for e in s.execute(
                select(AuditEvent).where(AuditEvent.target == f"employee:{emp.id}")
            ).scalars()
            if e.detail
        ]
    assert reasons[-1] == "locked"


def test_per_account_rate_limit(engine: Any) -> None:
    email = make_employee(engine)
    with client_for(login_rate_per_account=2) as c:
        assert login(c, email, "bad bad bad bad").status_code == 401
        assert login(c, email, "bad bad bad bad").status_code == 401
        r = login(c, email)
        assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"


def test_rate_limiter_outage_fails_closed(engine: Any) -> None:
    email = make_employee(engine)
    with client_for() as c:
        from redis.asyncio import Redis

        c.app.state.rate_limiter = RateLimiter(  # type: ignore[attr-defined]
            Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
        )
        assert login(c, email).status_code == 503


def test_me_requires_session(client: TestClient, engine: Any) -> None:
    assert client.get("/api/auth/me").status_code == 401
    email = make_employee(engine)
    login(client, email)
    assert client.get("/api/auth/me").json()["employee"]["email"] == email


def test_logout_requires_valid_csrf_and_revokes(client: TestClient, engine: Any) -> None:
    email = make_employee(engine)
    csrf = login(client, email).json()["csrf_token"]
    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/logout", headers={"x-csrf-token": "0" * 64}).status_code == 403
    r = client.post("/api/auth/logout", headers={"x-csrf-token": csrf})
    assert r.status_code == 204
    assert f'{COOKIE}=""' in r.headers["set-cookie"] or "Max-Age=0" in r.headers["set-cookie"]
    assert client.get("/api/auth/me").status_code == 401


def test_revoked_session_token_cannot_be_replayed(engine: Any) -> None:
    email = make_employee(engine)
    with client_for() as c:
        csrf = login(c, email).json()["csrf_token"]
        stolen = c.cookies.get(COOKIE)
        c.post("/api/auth/logout", headers={"x-csrf-token": csrf})
    with client_for() as attacker:
        attacker.cookies.set(COOKIE, stolen or "")
        assert attacker.get("/api/auth/me").status_code == 401


def test_csrf_token_from_other_session_rejected(engine: Any) -> None:
    with client_for() as a, client_for() as b:
        csrf_a = login(a, make_employee(engine)).json()["csrf_token"]
        login(b, make_employee(engine))
        assert b.post("/api/auth/logout", headers={"x-csrf-token": csrf_a}).status_code == 403


def test_cross_site_requests_rejected(client: TestClient, engine: Any) -> None:
    email = make_employee(engine)
    assert login(client, email, **{"sec-fetch-site": "cross-site"}).status_code == 403
    csrf = login(client, email).json()["csrf_token"]
    r = client.post(
        "/api/auth/logout", headers={"x-csrf-token": csrf, "sec-fetch-site": "cross-site"}
    )
    assert r.status_code == 403


def test_foreign_origin_rejected(client: TestClient, engine: Any) -> None:
    # Browsers without Fetch Metadata still send Origin; only DataCore's own may write (14e).
    email = make_employee(engine)
    for bad in ("https://evil.example", "null", "http://localhost:8080.evil.example"):
        assert login(client, email, origin=bad).status_code == 403, bad
    assert login(client, email, origin="http://localhost:8080").status_code == 200


@pytest.mark.parametrize("field", ["last_seen_at", "expires_at"])
def test_idle_and_absolute_expiry(client: TestClient, engine: Any, field: str) -> None:
    email = make_employee(engine)
    login(client, email)
    past = datetime.now(UTC) - timedelta(days=1)
    with Session(engine) as s:
        emp_id = s.execute(select(Employee.id).where(Employee.email == email)).scalar_one()
        s.execute(
            update(AuthSession).where(AuthSession.employee_id == emp_id).values({field: past})
        )
        s.commit()
    assert client.get("/api/auth/me").status_code == 401


def test_disabling_employee_kills_existing_session(client: TestClient, engine: Any) -> None:
    email = make_employee(engine)
    login(client, email)
    with Session(engine) as s:
        s.execute(update(Employee).where(Employee.email == email).values(status="disabled"))
        s.commit()
    assert client.get("/api/auth/me").status_code == 401


def test_audit_records_logins_without_secrets(client: TestClient, engine: Any) -> None:
    email = make_employee(engine)
    login(client, email, "a wrong password here")
    login(client, email)
    with Session(engine) as s:
        rows = s.execute(
            text(
                "SELECT outcome, detail::text FROM audit_event WHERE action = 'auth.login'"
                " AND detail->>'email' = :e OR (action = 'auth.login' AND target ="
                " (SELECT 'employee:' || id FROM employee WHERE email = :e))"
            ),
            {"e": email},
        ).all()
    outcomes = {r[0] for r in rows}
    assert {"success", "denied"} <= outcomes
    assert all(PASSWORD not in r[1] and "a wrong password here" not in r[1] for r in rows)
