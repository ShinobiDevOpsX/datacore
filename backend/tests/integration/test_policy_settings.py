"""Policies editable on the Settings page (Phase 16c, D-121) against disposable PostgreSQL 17
and Redis. Every test removes its policy rows, since they apply to the whole database."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api import settings_api
from app.core import rpc
from app.modules.audit.models import AuditEvent
from app.modules.settings.models import PolicySetting
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _ok
from tests.integration.test_mfa_flow import PASSWORD, Browser

pytestmark = pytest.mark.integration


@pytest.fixture
def clean(engine: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:  # noqa: F811
    # No worker here: the page shows "no worker answered" after a short wait.
    monkeypatch.setattr(rpc, "dispatch", lambda task, payload: None)
    monkeypatch.setattr(settings_api, "DESCRIBE_WAIT", 0.3)

    def wipe() -> None:
        with Session(engine) as s:
            s.execute(delete(PolicySetting))
            s.commit()

    wipe()
    yield
    wipe()


def _refused(r: Any, text: str) -> None:
    assert r.status_code == 400, r.text
    assert text in r.json()["error"]["message"], r.text


def _put(b: Browser, key: str, value: Any) -> Any:
    return b.c.put(
        f"/api/settings/policies/{key}", json={"value": value}, headers={"x-csrf-token": b.csrf}
    )


def _policy(b: Browser, key: str) -> dict[str, Any]:
    page = _ok(b.get("/api/settings"))
    return next(p for p in page["policies"] if p["key"] == key)


def _login(b: Browser, email: str, password: str) -> int:
    return int(b.c.post("/api/auth/login", json={"email": email, "password": password}).status_code)


def test_policy_changes_apply_at_once_and_are_audited(engine: Any, clean: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, victim = make(engine)
    with Browser() as a, Browser() as v:
        signed_in(a, admin)
        assert _ok(a.get("/api/settings"))["can_manage"] is True
        before = _policy(a, "lockout_threshold")
        assert before["editable"] and before["source"] == "config"
        assert (before["minimum"], before["maximum"]) == (3, 50)

        changed = _ok(_put(a, "lockout_threshold", 3))
        assert changed["raw"] == 3 and changed["source"] == "ui"
        # The next sign-in already uses it: three wrong passwords lock the account.
        for _ in range(3):
            assert _login(v, victim, "wrong password entirely") == 401
        assert _login(v, victim, PASSWORD) == 401

        _ok(_put(a, "default_result_limit", 250))
        assert _ok(a.get("/api/sql/defaults"))["row_limit"] == 250

        reset = _ok(_put(a, "lockout_threshold", None))
        assert reset["source"] == "config" and reset["raw"] == before["raw"]

        _refused(_put(a, "lockout_threshold", 2), "from 3 to 50")
        _refused(_put(a, "session_idle_minutes", 100000), "from 5 to 720")
        _refused(_put(a, "smtp_host", 1), "can't be changed")
        _refused(_put(a, "mfa_required", 0), "only through an approval")
        assert _put(a, "lockout_threshold", "ten").status_code == 422

    with Session(engine) as s:
        events = s.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.action == "settings.policy.set",
                AuditEvent.target == "policy:lockout_threshold",
            )
            .order_by(AuditEvent.occurred_at)
        ).all()
        assert [(e.before, e.after) for e in events[-2:]] == [
            ({"value": before["raw"]}, {"value": 3}),
            ({"value": 3}, {"value": before["raw"]}),
        ]


def test_only_settings_managers_change_policies(engine: Any, clean: None) -> None:  # noqa: F811
    _, reader = make(engine, perms=("settings.read",))
    with Browser() as r:
        signed_in(r, reader)
        page = _ok(r.get("/api/settings"))
        assert page["can_manage"] is False
        assert _put(r, "lockout_threshold", 5).status_code == 403
        r2 = r.post("/api/settings/two-factor/request", {"required": False, "reason": "testing"})
        assert r2.status_code == 403


def test_two_factor_switch_needs_another_admins_approval(engine: Any, clean: None) -> None:  # noqa: F811
    _, requester = make(engine, "admin")
    _, approver = make(engine, "admin")
    _, plain = make(engine)
    with Browser() as a, Browser() as b:
        signed_in(a, requester)
        signed_in(b, approver)
        assert _policy(a, "mfa_required")["needs_approval"] is True
        _refused(
            a.post("/api/settings/two-factor/request", {"required": True, "reason": "keep it"}),
            "already required",
        )
        req = _ok(
            a.post(
                "/api/settings/two-factor/request",
                {"required": False, "reason": "pilot without two-factor"},
            ),
            201,
        )
        rid = req["id"]
        assert req["state"] == "pending" and req["needed"] == 1
        assert [m["id"] for m in _ok(a.get("/api/settings"))["mfa_requests"]] == [rid]

        # Not usable before approval, and never approvable by the requester.
        _refused(
            a.post("/api/settings/two-factor/apply", {"request_id": rid, "required": False}),
            "not approved",
        )
        assert a.post(f"/api/approvals/{rid}/approve", {"comment": ""}).status_code == 403

        listed = {r["id"]: r for r in _ok(b.get("/api/approvals"))}
        assert listed[rid]["environment"] == "Whole organization"
        assert listed[rid]["environment_id"] is None and listed[rid]["can_decide"]
        assert (
            _ok(b.post(f"/api/approvals/{rid}/approve", {"comment": "ok"}))["state"] == "approved"
        )

        # The approval binds the exact value.
        _refused(
            a.post("/api/settings/two-factor/apply", {"request_id": rid, "required": True}),
            "changed since it was approved",
        )
        _ok(a.post("/api/settings/two-factor/apply", {"request_id": rid, "required": False}))
        assert _policy(a, "mfa_required")["raw"] is False
        _refused(
            a.post("/api/settings/two-factor/apply", {"request_id": rid, "required": False}),
            "used",
        )

        # Applied at once: someone without an MFA-requiring role now skips the second step.
        with Browser() as p:
            assert p.login(plain)["mfa"]["state"] == "complete"
            assert p.get("/api/environments").status_code == 200
            back = _ok(
                a.post(
                    "/api/settings/two-factor/request",
                    {"required": True, "reason": "pilot over"},
                ),
                201,
            )
            _ok(b.post(f"/api/approvals/{back['id']}/approve", {"comment": "ok"}))
            _ok(
                a.post(
                    "/api/settings/two-factor/apply",
                    {"request_id": back["id"], "required": True},
                )
            )
            # The session that skipped two-factor loses access on its next request.
            gone = p.get("/api/environments")
            assert gone.status_code == 403 and gone.json()["error"]["code"] == "mfa_required"
            assert p.get("/api/auth/me").json()["mfa"]["state"] != "complete"

    with Session(engine) as s:
        actions = s.scalars(select(AuditEvent.action).where(AuditEvent.approval_ref == rid)).all()
        assert {"approval.request", "approval.approve", "approval.use"} <= set(actions)
        assert "settings.policy.set" in actions


def test_org_kind_is_not_an_environment_policy(engine: Any, clean: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as a:
        signed_in(a, admin)
        kinds = {k["key"] for k in _ok(a.get("/api/approvals/kinds"))}
        assert "org_two_factor" not in kinds and "sql_write" in kinds
        env_id = _ok(a.get("/api/approval-policies"))["environments"][0]["environment_id"]
        r = a.post(
            "/api/approval-policies",
            {"environment_id": env_id, "kind": "org_two_factor", "mode": "none"},
        )
        _refused(r, "Unknown kind")
