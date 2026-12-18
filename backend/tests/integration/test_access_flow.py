"""RBAC and employee lifecycle against disposable PostgreSQL 17 and Redis (Phase 2c)."""

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import Session

from app.auth import totp
from app.modules.access.authz import Actor, ScopeLevel, ScopePath
from app.modules.access.models import AccessGrant, Role
from app.modules.access.service import ORG_SCOPE, encode_scope
from app.modules.employees.models import Employee, EmployeeToken
from app.modules.employees.service import create_employee_sync
from app.workers.base import DataCoreTask
from tests.integration.test_mfa_flow import PASSWORD, Browser

pytestmark = pytest.mark.integration

DB_URL = os.environ.get("TEST_DATABASE_URL")
if not (DB_URL and os.environ.get("TEST_REDIS_URL")):
    pytest.skip("TEST_DATABASE_URL and TEST_REDIS_URL required", allow_module_level=True)

NEW_PW = "a brand new passphrase here"


@pytest.fixture(scope="module")
def engine() -> Iterator[Any]:
    eng = create_engine(DB_URL)  # type: ignore[arg-type]
    yield eng
    eng.dispose()


def make(engine: Any, *roles: str, perms: tuple[str, ...] = ()) -> tuple[str, str]:
    """Creates an active employee with org-wide role/permission grants. Returns (id, email)."""
    email = f"acc-{uuid.uuid4().hex[:10]}@example.com"
    with Session(engine) as s:
        emp = create_employee_sync(s, email=email, display_name="Access User", password=PASSWORD)
        scope = encode_scope(ORG_SCOPE)
        for key in roles:
            rid = s.execute(select(Role.id).where(Role.key == key)).scalar_one()
            s.add(AccessGrant(employee_id=emp.id, role_id=rid, effect="allow", scope_path=scope))
        for p in perms:
            s.add(AccessGrant(employee_id=emp.id, permission=p, effect="allow", scope_path=scope))
        s.commit()
        return str(emp.id), email


def signed_in(b: Browser, email: str) -> str:
    """Logs in and completes MFA (enrolling TOTP if needed). Returns the TOTP secret."""
    state = b.login(email)["mfa"]["state"]
    if state == "enroll":
        secret = b.post("/api/auth/mfa/totp/setup").json()["secret"]
        r = b.post(
            "/api/auth/mfa/totp/confirm", {"code": totp.code_at(secret, totp.current_step())}
        )
        assert r.status_code == 200, r.text
        return str(secret)
    assert state == "complete", state
    return ""


def test_default_deny(engine: Any) -> None:
    _, email = make(engine)
    with Browser() as b:
        signed_in(b, email)
        assert b.get("/api/auth/me").json()["permissions"] == []
        r = b.get("/api/employees")
        assert r.status_code == 403 and r.json()["error"]["message"] == "Not permitted."


def test_admin_permissions_and_listing(engine: Any) -> None:
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        perms = b.get("/api/auth/me").json()["permissions"]
        assert {"employee.read", "access.grant", "employee.mfa_reset"} <= set(perms)
        rows = b.get("/api/employees").json()
        me = next(r for r in rows if r["email"] == email)
        assert me["roles"] == ["Admin"] and me["mfa_enabled"]
        assert {r["key"] for r in b.get("/api/roles").json()} >= {"viewer", "editor", "admin"}


def test_invitation_lifecycle(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    new_email = f"inv-{uuid.uuid4().hex[:8]}@example.com"
    with Browser() as b:
        signed_in(b, admin_email)
        r = b.post(
            "/api/employees", {"email": new_email, "display_name": "New Hire", "role": "viewer"}
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["delivered"] is False and "/invite#token=" in body["link"]
        token = body["link"].split("#token=")[1]
        dup = b.post("/api/employees", {"email": new_email.upper(), "display_name": "Again"})
        assert dup.status_code == 400
    with Session(engine) as s:
        hashes = s.execute(select(EmployeeToken.token_hash)).scalars().all()
        audit = (
            s.execute(
                text(
                    "SELECT coalesce(detail::text,'') || coalesce(after::text,'') FROM audit_event"
                )
            )
            .scalars()
            .all()
        )
    assert token not in hashes and all(token not in a for a in audit)
    with Browser() as anon:
        info = anon.c.post("/api/auth/invitations/inspect", json={"token": token})
        assert info.json()["email"] == new_email
        weak = anon.c.post(
            "/api/auth/invitations/accept", json={"token": token, "password": "short"}
        )
        assert weak.status_code == 400
        ok = anon.c.post("/api/auth/invitations/accept", json={"token": token, "password": NEW_PW})
        assert ok.status_code == 204
        again = anon.c.post(
            "/api/auth/invitations/accept", json={"token": token, "password": NEW_PW}
        )
        assert again.status_code == 400
        r = anon.c.post("/api/auth/login", json={"email": new_email, "password": NEW_PW})
        assert r.status_code == 200 and r.json()["mfa"]["state"] == "enroll"


def test_invited_user_cannot_log_in_before_accepting(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    email = f"inv-{uuid.uuid4().hex[:8]}@example.com"
    with Browser() as b:
        signed_in(b, admin_email)
        b.post("/api/employees", {"email": email, "display_name": "Pending"})
        r = b.c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 401


def test_no_escalation_and_no_self_service_grants(engine: Any) -> None:
    _, limited = make(engine, perms=("access.grant", "employee.read"))
    target_id, _ = make(engine)
    with Browser() as b:
        signed_in(b, limited)
        r = b.post(f"/api/employees/{target_id}/grants", {"role": "admin"})
        assert r.status_code == 400 and "hold yourself" in r.json()["error"]["message"]
        r = b.post(f"/api/employees/{target_id}/grants", {"permission": "employee.read"})
        assert r.status_code == 201
        my_id = b.get("/api/auth/me").json()["employee"]["id"]
        r = b.post(f"/api/employees/{my_id}/grants", {"permission": "employee.read"})
        assert r.status_code == 400 and "your own" in r.json()["error"]["message"]


def test_org_only_permission_refused_at_environment_scope(engine: Any) -> None:
    import asyncio

    from app.core.db import _async_sessions
    from app.modules.access import service as access
    from app.modules.access.service import AccessError

    admin_id, _ = make(engine, "admin")
    target_id, _ = make(engine)
    env_scope = ScopePath(((ScopeLevel.ORGANIZATION, "default"), (ScopeLevel.ENVIRONMENT, "x")))

    async def go() -> None:
        async with _async_sessions()() as db:
            target = await db.get(Employee, uuid.UUID(target_id))
            assert target is not None
            with pytest.raises(AccessError):
                await access.add_grant(
                    db,
                    Actor(id=uuid.UUID(admin_id), kind="employee"),
                    target,
                    permission="employee.read",
                    scope=env_scope,
                )

    asyncio.run(go())


def test_revocation_is_immediate_and_deny_wins(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine, perms=("employee.read",))
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        signed_in(user, user_email)
        assert user.get("/api/employees").status_code == 200
        grant = admin.get(f"/api/employees/{user_id}/grants").json()[0]
        r = admin.post(f"/api/employees/{user_id}/grants/{grant['id']}/revoke")
        assert r.status_code == 204
        assert user.get("/api/employees").status_code == 403  # same session, next request
        admin.post(f"/api/employees/{user_id}/grants", {"role": "admin"})
        assert user.get("/api/employees").status_code == 200
        admin.post(
            f"/api/employees/{user_id}/grants", {"permission": "employee.read", "effect": "deny"}
        )
        assert user.get("/api/employees").status_code == 403


def test_grant_ids_are_bound_to_their_employee(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    a_id, _ = make(engine, perms=("employee.read",))
    b_id, _ = make(engine)
    with Browser() as admin:
        signed_in(admin, admin_email)
        grant = admin.get(f"/api/employees/{a_id}/grants").json()[0]
        r = admin.post(f"/api/employees/{b_id}/grants/{grant['id']}/revoke")
        assert r.status_code == 400 and r.json()["error"]["message"] == "Grant not found."


def test_disable_enable(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        signed_in(user, user_email)
        assert admin.post(f"/api/employees/{user_id}/disable").json()["status"] == "disabled"
        assert user.get("/api/auth/me").status_code == 401
        r = user.c.post("/api/auth/login", json={"email": user_email, "password": PASSWORD})
        assert r.status_code == 401
        assert admin.post(f"/api/employees/{user_id}/enable").json()["status"] == "active"
        my_id = admin.get("/api/auth/me").json()["employee"]["id"]
        assert admin.post(f"/api/employees/{my_id}/disable").status_code == 400


def test_unlock(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Session(engine) as s:
        s.execute(
            update(Employee)
            .where(Employee.email == user_email)
            .values(locked_until=datetime.now(UTC) + timedelta(hours=1))
        )
        s.commit()
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        assert (
            user.c.post(
                "/api/auth/login", json={"email": user_email, "password": PASSWORD}
            ).status_code
            == 401
        )
        admin.post(f"/api/employees/{user_id}/unlock")
        assert (
            user.c.post(
                "/api/auth/login", json={"email": user_email, "password": PASSWORD}
            ).status_code
            == 200
        )


def test_admin_mfa_reset(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        signed_in(user, user_email)
        assert admin.post(f"/api/employees/{user_id}/mfa/reset").status_code == 200
        assert user.get("/api/auth/me").status_code == 401
        assert user.login(user_email)["mfa"]["state"] == "enroll"
        my_id = admin.get("/api/auth/me").json()["employee"]["id"]
        assert admin.post(f"/api/employees/{my_id}/mfa/reset").status_code == 400


def test_password_reset_flow(engine: Any) -> None:
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Browser() as anon:
        known = anon.c.post("/api/auth/password/forgot", json={"email": user_email})
        unknown = anon.c.post("/api/auth/password/forgot", json={"email": "nobody@example.com"})
        assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        secret = signed_in(user, user_email)
        link = admin.post(f"/api/employees/{user_id}/password-reset").json()["link"]
        token = link.split("#token=")[1]
        r = user.c.post("/api/auth/password/reset", json={"token": token, "password": NEW_PW})
        assert r.status_code == 204
        assert user.get("/api/auth/me").status_code == 401  # all sessions revoked
        again = user.c.post(
            "/api/auth/password/reset", json={"token": token, "password": NEW_PW + "x"}
        )
        assert again.status_code == 400
        old = user.c.post("/api/auth/login", json={"email": user_email, "password": PASSWORD})
        assert old.status_code == 401
        new = user.c.post("/api/auth/login", json={"email": user_email, "password": NEW_PW})
        assert (
            new.status_code == 200 and new.json()["mfa"]["state"] == "verify"
        )  # MFA still applies
        assert secret


def test_change_password_keeps_current_session(engine: Any) -> None:
    _, email = make(engine)
    with Browser() as a, Browser() as other:
        signed_in(a, email)
        other.login(email)
        bad = a.post(
            "/api/auth/password/change", {"current_password": "nope", "new_password": NEW_PW}
        )
        assert bad.status_code == 400
        ok = a.post(
            "/api/auth/password/change", {"current_password": PASSWORD, "new_password": NEW_PW}
        )
        assert ok.status_code == 204
        assert a.get("/api/auth/me").status_code == 200
        assert other.get("/api/auth/me").status_code == 401


def test_sessions_and_activity(engine: Any) -> None:
    _, email = make(engine)
    other_id, other_email = make(engine)
    with Browser() as a, Browser() as b2, Browser() as stranger:
        signed_in(a, email)
        b2.login(email)
        stranger.login(other_email)
        sessions = a.get("/api/auth/sessions").json()
        assert sum(s["current"] for s in sessions) == 1
        other = next(s for s in sessions if not s["current"])
        assert a.post(f"/api/auth/sessions/{other['id']}/revoke").status_code == 204
        assert b2.get("/api/auth/me").status_code == 401
        with Session(engine) as s:
            foreign = s.execute(
                text("SELECT id FROM auth_session WHERE employee_id=:e AND revoked_at IS NULL"),
                {"e": other_id},
            ).scalar()
        assert a.post(f"/api/auth/sessions/{foreign}/revoke").status_code == 400
        assert stranger.get("/api/auth/me").status_code == 200
        actions = {e["action"] for e in a.get("/api/auth/activity").json()}
        assert "auth.login" in actions and "auth.session_revoke" in actions
        assert a.get(f"/api/employees/{other_id}/activity").status_code == 403


def test_per_role_mfa_policy(engine: Any) -> None:
    _, viewer = make(engine, "viewer")
    _, admin = make(engine, "admin")
    target_id, target = make(engine)
    with Browser(mfa_required=False) as b:
        assert b.login(viewer)["mfa"]["state"] == "complete"
    with Browser(mfa_required=False) as b:
        assert b.login(admin)["mfa"]["state"] == "enroll"
    _, granter = make(engine, "admin")
    with Browser(mfa_required=False) as t, Browser(mfa_required=False) as g:
        assert t.login(target)["mfa"]["state"] == "complete"
        signed_in(g, granter)
        assert g.post(f"/api/employees/{target_id}/grants", {"role": "admin"}).status_code == 201
        assert t.get("/api/auth/me").status_code == 401  # optional session revoked


def test_worker_reads_grants_at_execution_time(engine: Any) -> None:
    class ReadTask(DataCoreTask):
        name = "test.read"
        required_permission = "employee.read"

    task = ReadTask()
    admin_id, admin_email = make(engine, "admin")
    actor = Actor(id=uuid.UUID(admin_id), kind="employee")
    assert any(g.permission == "employee.read" for g in task.load_grants(actor))
    with Session(engine) as s:
        s.execute(update(Employee).where(Employee.email == admin_email).values(status="disabled"))
        s.commit()
    assert task.load_grants(actor) == []
    assert task.load_grants(Actor(id=uuid.uuid4(), kind="employee")) == []


def test_helpdesk_cannot_recover_more_privileged_accounts(engine: Any) -> None:
    """KI-143: password reset, MFA reset and invitation links only for employees who hold
    nothing the helper doesn't."""
    helper_perms = (
        "employee.read", "employee.password_reset", "employee.mfa_reset", "employee.invite",
    )  # fmt: skip
    _, helper = make(engine, perms=helper_perms)
    admin_id, admin_email = make(engine, "admin")
    peer_id, _ = make(engine, perms=("employee.read",))
    with Browser() as a:
        signed_in(a, admin_email)
        invited = a.post(
            "/api/employees",
            {
                "email": f"inv-{uuid.uuid4().hex[:8]}@example.com",
                "display_name": "V",
                "role": "viewer",
            },
        ).json()["employee_id"]
    with Browser() as h:
        signed_in(h, helper)
        for url in (
            f"/api/employees/{admin_id}/password-reset",
            f"/api/employees/{admin_id}/mfa/reset",
            f"/api/employees/{invited}/invite/resend",
        ):
            r = h.post(url)
            assert r.status_code == 400 and "holds permissions you don't" in r.text, (url, r.text)
        # Someone holding no more than the helper: allowed.
        assert h.post(f"/api/employees/{peer_id}/password-reset").status_code == 200
        assert h.post(f"/api/employees/{peer_id}/mfa/reset").status_code == 200
