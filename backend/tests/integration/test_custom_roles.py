"""Custom roles (Phase 16b, D-119) against disposable PostgreSQL 17 and Redis."""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditEvent
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration


def _name(prefix: str = "Role") -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def _delete(b: Browser, path: str) -> Any:
    return b.c.delete(path, headers={"x-csrf-token": b.csrf})


def _refused(r: Any, text: str) -> None:
    assert r.status_code == 400, r.text
    assert text in r.json()["error"]["message"], r.text


def _perms(b: Browser) -> list[str]:
    return list(_ok(b.get("/api/auth/me"))["permissions"])


def test_custom_role_lifecycle_takes_effect_immediately(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    target_id, target = make(engine)
    name = _name("Support")
    with Browser() as a, Browser() as t:
        signed_in(a, admin)
        signed_in(t, target)
        role = _ok(
            a.post(
                "/api/roles",
                {
                    "name": f"  {name}  ",
                    "description": "Reads employees and audit",
                    "permissions": ["employee.read", "audit.read"],
                },
            ),
            201,
        )
        assert role["name"] == name and role["key"].startswith("custom.")
        assert role["permissions"] == ["audit.read", "employee.read"]
        assert not role["built_in"] and not role["archived"] and role["holders"] == 0
        rid = role["id"]
        _refused(
            a.post("/api/roles", {"name": name.upper(), "permissions": ["audit.read"]}),
            "already exists",
        )

        grant = _ok(a.post(f"/api/employees/{target_id}/grants", {"role": role["key"]}), 201)
        assert {"employee.read", "audit.read"} <= set(_perms(t))
        listed = {r["id"]: r for r in _ok(a.get("/api/roles"))}
        assert listed[rid]["holders"] == 1

        # Editing the role changes what holders can do on their next request.
        changed = _ok(a.patch(f"/api/roles/{rid}", {"permissions": ["employee.read"]}))
        assert changed["permissions"] == ["employee.read"]
        assert "audit.read" not in _perms(t) and "employee.read" in _perms(t)

        # Archived: no new grants, existing holders keep it, no edits until restored.
        assert _ok(a.post(f"/api/roles/{rid}/archive"))["archived"] is True
        other_id, _ = make(engine)
        _refused(a.post(f"/api/employees/{other_id}/grants", {"role": role["key"]}), "archived")
        assert "employee.read" in _perms(t)
        _refused(a.patch(f"/api/roles/{rid}", {"name": _name()}), "Restore it")
        _refused(_delete(a, f"/api/roles/{rid}"), "1 person has this role")
        assert _ok(a.post(f"/api/roles/{rid}/restore"))["archived"] is False

        # Deleted only once nobody holds it.
        assert a.post(f"/api/employees/{target_id}/grants/{grant['id']}/revoke").status_code == 204
        assert "employee.read" not in _perms(t)
        assert _delete(a, f"/api/roles/{rid}").status_code == 204
        assert rid not in {r["id"] for r in _ok(a.get("/api/roles"))}

    with Session(engine) as s:
        actions = list(
            s.execute(
                select(AuditEvent.action)
                .where(AuditEvent.target == f"role:{rid}", AuditEvent.outcome == "success")
                .order_by(AuditEvent.occurred_at)
            ).scalars()
        )
        assert actions == [
            "role.create",
            "role.update",
            "role.archive",
            "role.restore",
            "role.delete",
        ]
        update = s.execute(
            select(AuditEvent).where(
                AuditEvent.target == f"role:{rid}", AuditEvent.action == "role.update"
            )
        ).scalar_one()
        assert update.before is not None and update.after is not None
        assert update.before["permissions"] == ["audit.read", "employee.read"]
        assert update.after["permissions"] == ["employee.read"]


def test_no_escalation_through_roles(engine: Any) -> None:  # noqa: F811
    _, viewer = make(engine, "viewer")
    _, manager = make(engine, perms=("role.manage", "employee.read"))
    _, admin = make(engine, "admin")
    with Browser() as v:
        signed_in(v, viewer)
        assert (
            v.post("/api/roles", {"name": _name(), "permissions": ["employee.read"]}).status_code
            == 403
        )
    with Browser() as a:
        signed_in(a, admin)
        builtin = {r["key"]: r for r in _ok(a.get("/api/roles"))}["viewer"]
        _refused(a.patch(f"/api/roles/{builtin['id']}", {"name": _name()}), "Built-in")
        _refused(_delete(a, f"/api/roles/{builtin['id']}"), "Built-in")
        wide = _ok(
            a.post("/api/roles", {"name": _name(), "permissions": ["employee.read", "audit.read"]}),
            201,
        )
    with Browser() as m:
        signed_in(m, manager)
        _refused(
            m.post(
                "/api/roles", {"name": _name(), "permissions": ["employee.read", "access.grant"]}
            ),
            "Missing: access.grant",
        )
        _refused(
            m.post("/api/roles", {"name": _name(), "permissions": ["no.such"]}),
            "Unknown permission",
        )
        assert m.post("/api/roles", {"name": _name(), "permissions": []}).status_code == 422
        mine = _ok(m.post("/api/roles", {"name": _name(), "permissions": ["employee.read"]}), 201)
        _refused(
            m.patch(f"/api/roles/{mine['id']}", {"permissions": ["employee.read", "audit.read"]}),
            "Missing: audit.read",
        )
        # Can't touch a role whose permissions you don't all hold, even to narrow or delete it.
        _refused(
            m.patch(f"/api/roles/{wide['id']}", {"permissions": ["employee.read"]}),
            "Missing: audit.read",
        )
        _refused(_delete(m, f"/api/roles/{wide['id']}"), "Missing: audit.read")
        assert _delete(m, f"/api/roles/{mine['id']}").status_code == 204
        assert m.patch(f"/api/roles/{uuid.uuid4()}", {"name": _name()}).status_code == 400


def test_cannot_change_a_role_you_hold(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    holder_id, holder = make(engine, "admin")
    with Browser() as a:
        signed_in(a, admin)
        role = _ok(a.post("/api/roles", {"name": _name(), "permissions": ["employee.read"]}), 201)
        _ok(a.post(f"/api/employees/{holder_id}/grants", {"role": role["key"]}), 201)
    with Browser() as h:
        signed_in(h, holder)
        _refused(
            h.patch(f"/api/roles/{role['id']}", {"permissions": ["audit.read"]}), "hold yourself"
        )
        _refused(h.post(f"/api/roles/{role['id']}/archive"), "hold yourself")


def test_turning_on_role_mfa_ends_sessions_that_skipped_it(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    target_id, target = make(engine)
    with Browser(mfa_required=False) as a, Browser(mfa_required=False) as t:
        signed_in(a, admin)
        role = _ok(
            a.post(
                "/api/roles",
                {"name": _name(), "permissions": ["employee.read"], "mfa_required": False},
            ),
            201,
        )
        _ok(a.post(f"/api/employees/{target_id}/grants", {"role": role["key"]}), 201)
        assert t.login(target)["mfa"]["state"] == "complete"
        assert t.get("/api/auth/me").status_code == 200
        assert _ok(a.patch(f"/api/roles/{role['id']}", {"mfa_required": True}))["mfa_required"]
        assert t.get("/api/auth/me").status_code == 401
