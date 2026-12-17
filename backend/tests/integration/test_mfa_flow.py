"""MFA flows end to end against disposable PostgreSQL 17 and Redis (Phase 2b)."""

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.auth import totp
from app.auth.mfa_models import MfaRecoveryCode, MfaTotp
from app.core.config import get_settings
from app.main import create_app
from app.modules.employees.service import create_employee_sync
from tests.integration.softauthn import SoftAuthenticator

pytestmark = pytest.mark.integration

DB_URL = os.environ.get("TEST_DATABASE_URL")
REDIS_URL = os.environ.get("TEST_REDIS_URL")
if not (DB_URL and REDIS_URL):
    pytest.skip("TEST_DATABASE_URL and TEST_REDIS_URL required", allow_module_level=True)

PASSWORD = "correct horse battery staple"
COOKIE = "__Host-datacore_session"
FULL_ROUTE = "/api/auth/mfa/passkeys"  # any route behind the full-session dependency


@pytest.fixture(scope="module")
def engine() -> Iterator[Any]:
    eng = create_engine(DB_URL)  # type: ignore[arg-type]
    yield eng
    eng.dispose()


class Browser:
    """TestClient that tracks the CSRF token like the frontend does."""

    def __init__(self, **overrides: Any) -> None:
        base: dict[str, Any] = {
            "login_rate_per_ip": 1000,
            "login_rate_per_account": 1000,
            "mfa_rate_per_account": 1000,
        }
        base.update(overrides)
        settings = get_settings().model_copy(update=base)
        self.c = TestClient(create_app(settings), base_url="https://testserver")
        self.csrf = ""

    def __enter__(self) -> "Browser":
        self.c.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self.c.__exit__(*exc)

    def login(self, email: str) -> dict[str, Any]:
        r = self.c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        self.csrf = r.json()["csrf_token"]
        return r.json()

    def post(self, path: str, json: Any = None) -> Any:
        r = self.c.post(path, json=json, headers={"x-csrf-token": self.csrf})
        if r.status_code == 200 and "session" in r.json():
            self.csrf = r.json()["session"]["csrf_token"]
        return r

    def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        return self.c.get(path, params=params)

    def patch(self, path: str, json: Any = None) -> Any:
        return self.c.patch(path, json=json, headers={"x-csrf-token": self.csrf})


def new_email(engine: Any) -> str:
    email = f"mfa-{uuid.uuid4().hex[:10]}@example.com"
    with Session(engine) as s:
        create_employee_sync(s, email=email, display_name="MFA User", password=PASSWORD)
        s.commit()
    return email


def enroll_totp(b: Browser) -> tuple[str, list[str]]:
    secret = b.post("/api/auth/mfa/totp/setup").json()["secret"]
    r = b.post("/api/auth/mfa/totp/confirm", {"code": totp.code_at(secret, totp.current_step())})
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


def next_code(secret: str) -> str:
    # The current step was consumed at enrolment; the next one is inside the drift window.
    return totp.code_at(secret, totp.current_step() + 1)


def test_policy_forces_enrolment_before_access(engine: Any) -> None:
    with Browser() as b:
        body = b.login(new_email(engine))
        assert body["mfa"] == {
            "state": "enroll",
            "required": True,
            "totp": False,
            "passkeys": 0,
            "recovery_remaining": 0,
        }
        r = b.get(FULL_ROUTE)
        assert r.status_code == 403 and r.json()["error"]["code"] == "mfa_required"
        assert b.get("/api/auth/me").status_code == 200  # can still see its own state


def test_totp_enrolment_rotates_session_and_issues_recovery_codes(engine: Any) -> None:
    with Browser() as b:
        b.login(new_email(engine))
        pending = b.c.cookies.get(COOKIE)
        setup = b.post("/api/auth/mfa/totp/setup").json()
        assert setup["qr_svg_data_uri"].startswith("data:image/svg+xml")
        bad = b.post("/api/auth/mfa/totp/confirm", {"code": "000000"})
        assert bad.status_code == 400
        _, codes = enroll_totp(b)
        assert len(codes) == 10 and len(set(codes)) == 10
        assert b.c.cookies.get(COOKIE) != pending
        assert b.get(FULL_ROUTE).status_code == 200
        me = b.get("/api/auth/me").json()["mfa"]
        assert me["state"] == "complete" and me["totp"] and me["recovery_remaining"] == 10
    with Browser() as attacker:  # the pre-MFA token is dead
        attacker.c.cookies.set(COOKIE, pending or "")
        assert attacker.get("/api/auth/me").status_code == 401


def test_secrets_are_not_stored_in_plaintext(engine: Any) -> None:
    email = new_email(engine)
    with Browser() as b:
        b.login(email)
        secret, codes = enroll_totp(b)
    with Session(engine) as s:
        emp_id = s.execute(text("SELECT id FROM employee WHERE email=:e"), {"e": email}).scalar()
        row = s.get(MfaTotp, emp_id)
        hashes = (
            s.execute(
                select(MfaRecoveryCode.code_hash).where(MfaRecoveryCode.employee_id == emp_id)
            )
            .scalars()
            .all()
        )
        audit = s.execute(text("SELECT detail::text FROM audit_event")).scalars().all()
    assert row is not None and secret not in row.secret_encrypted
    for code in codes:
        raw = code.replace("-", "")
        assert all(raw not in h for h in hashes)
        assert all(raw not in (a or "") for a in audit)
    assert all(secret not in (a or "") for a in audit)


def test_verify_step_cannot_enrol_or_reach_protected_routes(engine: Any) -> None:
    email = new_email(engine)
    with Browser() as b:
        b.login(email)
        enroll_totp(b)
    with Browser() as attacker:  # knows the password only
        assert attacker.login(email)["mfa"]["state"] == "verify"
        for path in (
            "/api/auth/mfa/totp/setup",
            "/api/auth/mfa/passkeys/register/options",
        ):
            r = attacker.post(path)
            assert r.status_code == 403 and r.json()["error"]["code"] == "mfa_state"
        assert attacker.get(FULL_ROUTE).status_code == 403


def test_totp_verify_and_replay_protection(engine: Any) -> None:
    email = new_email(engine)
    with Browser() as b:
        b.login(email)
        secret, _ = enroll_totp(b)
    code = next_code(secret)
    with Browser() as b:
        b.login(email)
        assert b.post("/api/auth/mfa/totp/verify", {"code": "123456"}).status_code == 400
        assert b.post("/api/auth/mfa/totp/verify", {"code": code}).status_code == 200
        assert b.get(FULL_ROUTE).status_code == 200
    with Browser() as b:
        b.login(email)
        r = b.post("/api/auth/mfa/totp/verify", {"code": code})
        assert r.status_code == 400 and r.json()["error"]["code"] == "mfa_invalid"


def test_recovery_code_is_single_use(engine: Any) -> None:
    email = new_email(engine)
    with Browser() as b:
        b.login(email)
        _, codes = enroll_totp(b)
    with Browser() as b:
        b.login(email)
        assert (
            b.post("/api/auth/mfa/recovery/verify", {"code": codes[0].lower()}).status_code == 200
        )
        assert b.get("/api/auth/me").json()["mfa"]["recovery_remaining"] == 9
    with Browser() as b:
        b.login(email)
        assert b.post("/api/auth/mfa/recovery/verify", {"code": codes[0]}).status_code == 400


def test_repeated_failures_revoke_pending_session(engine: Any) -> None:
    email = new_email(engine)
    with Browser() as b:
        b.login(email)
        enroll_totp(b)
    with Browser(mfa_max_failures_per_session=3) as b:
        b.login(email)
        for _ in range(2):
            assert b.post("/api/auth/mfa/totp/verify", {"code": "000000"}).status_code == 400
        r = b.post("/api/auth/mfa/totp/verify", {"code": "000000"})
        assert r.status_code == 401 and r.json()["error"]["code"] == "mfa_locked"
        assert b.get("/api/auth/me").status_code == 401


def test_mfa_rate_limit(engine: Any) -> None:
    email = new_email(engine)
    with Browser() as b:
        b.login(email)
        enroll_totp(b)
    with Browser(mfa_rate_per_account=2) as b:
        b.login(email)
        b.post("/api/auth/mfa/totp/verify", {"code": "000000"})
        b.post("/api/auth/mfa/totp/verify", {"code": "000000"})
        r = b.post("/api/auth/mfa/totp/verify", {"code": "000000"})
        assert r.status_code == 429


def test_passkey_enrol_and_sign_in(engine: Any) -> None:
    email = new_email(engine)
    key = SoftAuthenticator()
    with Browser() as b:
        b.login(email)
        opts = b.post("/api/auth/mfa/passkeys/register/options").json()
        assert opts["rp"]["id"] == "localhost"
        r = b.post(
            "/api/auth/mfa/passkeys/register", {"credential": key.register(opts), "name": "Laptop"}
        )
        assert r.status_code == 200, r.text
        assert len(r.json()["recovery_codes"]) == 10
        assert [p["name"] for p in b.get(FULL_ROUTE).json()] == ["Laptop"]
    with Browser() as b:
        assert b.login(email)["mfa"]["state"] == "verify"
        opts = b.post("/api/auth/mfa/passkeys/authenticate/options").json()
        r = b.post("/api/auth/mfa/passkeys/authenticate", {"credential": key.assert_(opts)})
        assert r.status_code == 200, r.text
        assert b.get(FULL_ROUTE).status_code == 200


def test_passkey_rejections(engine: Any) -> None:
    email, other_email = new_email(engine), new_email(engine)
    key, other_key = SoftAuthenticator(), SoftAuthenticator()
    for em, k in ((email, key), (other_email, other_key)):
        with Browser() as b:
            b.login(em)
            opts = b.post("/api/auth/mfa/passkeys/register/options").json()
            assert (
                b.post(
                    "/api/auth/mfa/passkeys/register", {"credential": k.register(opts)}
                ).status_code
                == 200
            )

    def attempt(b: Browser, make: Any) -> int:
        opts = b.post("/api/auth/mfa/passkeys/authenticate/options").json()
        return int(
            b.post("/api/auth/mfa/passkeys/authenticate", {"credential": make(opts)}).status_code
        )

    with Browser() as b:
        b.login(email)
        # Phishing origin, another employee's passkey, and a cloned (non-increasing) counter.
        assert attempt(b, lambda o: key.assert_(o, origin="https://evil.example")) == 400
        assert attempt(b, other_key.assert_) == 400
        assert attempt(b, lambda o: key.assert_(o, counter=1)) == 400
        # A challenge can't be reused.
        opts = b.post("/api/auth/mfa/passkeys/authenticate/options").json()
        cred = key.assert_(opts)
        assert (
            b.post("/api/auth/mfa/passkeys/authenticate", {"credential": cred}).status_code == 200
        )
    with Browser() as b:
        b.login(email)
        r = b.post("/api/auth/mfa/passkeys/authenticate", {"credential": key.assert_(opts)})
        assert r.status_code == 400  # no challenge issued for this session


def test_removal_requires_password_and_keeps_one_method(engine: Any) -> None:
    email = new_email(engine)
    key = SoftAuthenticator()
    with Browser() as b:
        b.login(email)
        enroll_totp(b)
        assert (
            b.post("/api/auth/mfa/totp/remove", {"password": "wrong password"}).status_code == 400
        )
        r = b.post("/api/auth/mfa/totp/remove", {"password": PASSWORD})
        assert r.status_code == 400 and "last" in r.json()["error"]["message"]
        opts = b.post("/api/auth/mfa/passkeys/register/options").json()
        b.post("/api/auth/mfa/passkeys/register", {"credential": key.register(opts)})
        assert b.post("/api/auth/mfa/totp/remove", {"password": PASSWORD}).status_code == 200
        pk = b.get(FULL_ROUTE).json()[0]["id"]
        r = b.post(f"/api/auth/mfa/passkeys/{pk}/remove", {"password": PASSWORD})
        assert r.status_code == 400  # it's the last one now


def test_cannot_remove_another_employees_passkey(engine: Any) -> None:
    victim, attacker_email = new_email(engine), new_email(engine)
    with Browser() as b:
        b.login(victim)
        opts = b.post("/api/auth/mfa/passkeys/register/options").json()
        b.post(
            "/api/auth/mfa/passkeys/register", {"credential": SoftAuthenticator().register(opts)}
        )
        b.post("/api/auth/mfa/passkeys/register/options")
        victim_pk = b.get(FULL_ROUTE).json()[0]["id"]
    with Browser() as a:
        a.login(attacker_email)
        enroll_totp(a)
        r = a.post(f"/api/auth/mfa/passkeys/{victim_pk}/remove", {"password": PASSWORD})
        assert r.status_code == 400 and r.json()["error"]["message"] == "Passkey not found."


def test_recovery_regeneration_requires_password(engine: Any) -> None:
    with Browser() as b:
        b.login(new_email(engine))
        _, first = enroll_totp(b)
        assert (
            b.post("/api/auth/mfa/recovery/regenerate", {"password": "nope nope"}).status_code
            == 400
        )
        r = b.post("/api/auth/mfa/recovery/regenerate", {"password": PASSWORD})
        assert r.status_code == 200 and set(r.json()["recovery_codes"]).isdisjoint(first)


def test_optional_policy_allows_access_without_mfa(engine: Any) -> None:
    with Browser(mfa_required=False) as b:
        assert b.login(new_email(engine))["mfa"]["state"] == "complete"
        assert b.get(FULL_ROUTE).status_code == 200
