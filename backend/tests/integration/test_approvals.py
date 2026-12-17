"""Approvals, policies, audit viewer and the limited app role (Phase 13a, D-095)."""
# ruff: noqa: E501  (long literal rows in test setup)

import asyncio
import csv
import io
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session

from app.core.db_role import RoleError, ensure_app_role
from app.modules.access.authz import Actor
from app.modules.approvals import service as approvals
from app.modules.approvals.models import ApprovalRequest
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import AuditInput, record_event
from tests.integration.test_access_flow import DB_URL, engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_monitoring import _grant
from tests.integration.test_transfers import _msg, _ok

pytestmark = pytest.mark.integration

PLAN = {"op": "grant", "role": "app_reader", "privilege": "SELECT", "table": "public.orders"}


def _request(emp_id: str, env_id: str, kind: str = "access_change", **kw: Any) -> Any:
    """Creates a request through the service, as a module will (13b/13c)."""

    async def go() -> Any:
        eng = create_async_engine(DB_URL)  # type: ignore[arg-type]
        try:
            async with AsyncSession(eng, expire_on_commit=False) as db:
                req = await approvals.request_approval(
                    db,
                    Actor(id=uuid.UUID(emp_id), kind="employee"),
                    kind=kind,
                    environment_id=uuid.UUID(env_id),
                    endpoint_id=None,
                    target="Prod / pg / main",
                    summary=kw.get("summary", "Grant SELECT on public.orders to app_reader"),
                    plan=kw.get("plan", PLAN),
                    reason=kw.get("reason", "Reporting needs read access."),
                )
                await db.commit()
                return req
        finally:
            await eng.dispose()

    return asyncio.run(go())


def _consume(engine: Any, emp_id: str, rid: Any, env_id: str, plan: Any = PLAN,  # noqa: F811
             kind: str = "access_change") -> str | None:  # fmt: skip
    with Session(engine) as s:
        try:
            approvals.consume(
                s, Actor(id=uuid.UUID(emp_id), kind="employee"), uuid.UUID(str(rid)),
                kind=kind, environment_id=uuid.UUID(env_id), endpoint_id=None, plan=plan,
                job_id=uuid.uuid4(),
            )  # fmt: skip
        except approvals.ApprovalError as exc:
            s.commit()  # the denied use is audited
            return exc.message
        s.commit()
        return None


def _refused(fn: Any) -> str:
    with pytest.raises(approvals.ApprovalError) as e:
        fn()
    return e.value.message


def test_approval_flow(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    a2_id, admin2 = make(engine, "admin")
    req_id, requester = make(engine, "editor")
    out_id, outsider = make(engine, "viewer")
    with Browser() as a, Browser() as a2, Browser() as r, Browser() as o:
        for b, e in ((a, admin), (a2, admin2), (r, requester), (o, outsider)):
            signed_in(b, e)
        prod = _env(a, is_production=True)
        dev = _env(a)
        # Policies: production defaults, non-production none.
        pol = _ok(a.get("/api/approval-policies"))
        assert pol["can_manage"] is True
        p = next(e for e in pol["environments"] if e["environment_id"] == prod["id"])
        assert (
            p["modes"]["access_change"] == "single" and p["modes"]["kafka_topic_delete"] == "dual"
        )
        d = next(e for e in pol["environments"] if e["environment_id"] == dev["id"])
        assert set(d["modes"].values()) == {"none"}
        assert "doesn't need approval" in _refused(lambda: _request(req_id, dev["id"]))
        assert "secret" in _refused(
            lambda: _request(req_id, prod["id"], plan={"op": "rotate", "password": "x"})
        )
        assert "reason" in _refused(lambda: _request(req_id, prod["id"], reason="no"))

        req = _request(req_id, prod["id"])
        assert req.state == "pending" and req.required == 1
        assert _request(req_id, prod["id"]).id == req.id  # same plan: same request
        url = f"/api/approvals/{req.id}"
        mine = _ok(r.get("/api/approvals"))
        row = next(x for x in mine if x["id"] == str(req.id))
        assert row["mine"] and not row["can_decide"] and row["kind_label"].startswith("User")
        res = r.post(f"{url}/approve", {"comment": ""})
        assert res.status_code == 403 and "own request" in _msg(res)
        assert o.get(url).status_code == 404
        assert all(x["id"] != str(req.id) for x in _ok(o.get("/api/approvals")))
        assert o.post(f"{url}/approve", {}).status_code == 404
        res = a.post(f"{url}/reject", {"comment": ""})
        assert res.status_code == 400 and "why" in _msg(res)
        assert _ok(a.get(url))["plan"] == PLAN  # approvers see the exact plan
        assert _ok(a.get(url))["can_decide"] is True

        # Not approved yet: unusable.
        assert "pending" in (_consume(engine, req_id, req.id, prod["id"]) or "")
        det = _ok(a.post(f"{url}/approve", {"comment": "ok"}))
        assert det["state"] == "approved" and det["approvals"] == 1
        assert det["decisions"][0]["comment"] == "ok"
        exp = datetime.fromisoformat(det["expires_at"])
        assert timedelta(hours=23) < exp - datetime.now(UTC) <= timedelta(hours=24)
        res = a2.post(f"{url}/approve", {})
        assert res.status_code == 400 and "approved" in _msg(res)
        # Only the requester, only this exact plan, only once.
        assert "not found" in (_consume(engine, a2_id, req.id, prod["id"]) or "")
        changed = {**PLAN, "table": "public.users"}
        assert "changed" in (_consume(engine, req_id, req.id, prod["id"], plan=changed) or "")
        assert "different" in (
            _consume(engine, req_id, req.id, prod["id"], kind="data_change") or ""
        )
        assert _consume(engine, req_id, req.id, prod["id"]) is None
        assert "used" in (_consume(engine, req_id, req.id, prod["id"]) or "")
        assert _ok(r.get(url))["state"] == "used"

        # Dual approval needs two different approvers.
        topic = {"op": "delete_topic", "topic": "orders.v1"}
        dual = _request(req_id, prod["id"], kind="kafka_topic_delete", plan=topic)
        durl = f"/api/approvals/{dual.id}"
        det = _ok(a.post(f"{durl}/approve", {}))
        assert det["state"] == "pending" and det["approvals"] == 1 and det["required"] == 2
        res = a.post(f"{durl}/approve", {})
        assert res.status_code == 400 and "already decided" in _msg(res)
        assert _ok(a2.post(f"{durl}/approve", {}))["state"] == "approved"

        # A policy tightened while pending raises what's needed; after approval, use fails.
        pending = _request(req_id, prod["id"], plan={**PLAN, "table": "public.a"})
        used_later = _request(req_id, prod["id"], plan={**PLAN, "table": "public.b"},
                              kind="credential_rotation")  # fmt: skip
        _ok(a.post(f"/api/approvals/{used_later.id}/approve", {}))
        assert r.post("/api/approval-policies",
                      {"environment_id": prod["id"], "kind": "access_change", "mode": "dual"}
                      ).status_code == 403  # fmt: skip
        for kind in ("access_change", "credential_rotation"):
            _ok(a.post("/api/approval-policies",
                       {"environment_id": prod["id"], "kind": kind, "mode": "dual"}))  # fmt: skip
        res = a.post("/api/approval-policies",
                     {"environment_id": prod["id"], "kind": "bogus", "mode": "dual"})  # fmt: skip
        assert res.status_code == 400
        det = _ok(a.post(f"/api/approvals/{pending.id}/approve", {}))
        assert det["state"] == "pending" and det["required"] == 2
        assert "policy changed" in (
            _consume(engine, req_id, used_later.id, prod["id"], plan={**PLAN, "table": "public.b"},
                     kind="credential_rotation") or ""
        )  # fmt: skip

        # Cancel: requester only.
        res = a.post(f"/api/approvals/{pending.id}/cancel")
        assert res.status_code == 403
        assert _ok(r.post(f"/api/approvals/{pending.id}/cancel"))["state"] == "cancelled"
        res = a.post(f"/api/approvals/{pending.id}/approve", {})
        assert res.status_code == 400 and "cancelled" in _msg(res)

        # Expiry.
        stale = _request(req_id, prod["id"], plan={**PLAN, "table": "public.c"})
        with Session(engine) as s:
            s.execute(update(ApprovalRequest).where(ApprovalRequest.id == stale.id)
                      .values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))  # fmt: skip
            s.commit()
        assert _ok(r.get(f"/api/approvals/{stale.id}"))["state"] == "expired"
        closed = _ok(r.get("/api/approvals?state=closed"))
        assert {str(stale.id), str(pending.id), str(req.id)} <= {x["id"] for x in closed}

        # Environment-scoped approvers.
        _grant(engine, out_id, "viewer", prod["id"])
        with Session(engine) as s:
            from app.modules.access.models import AccessGrant
            from app.modules.access.service import encode_scope
            from app.modules.environments.service import env_scope

            s.add(AccessGrant(employee_id=uuid.UUID(out_id), permission="approval.decide",
                              effect="allow", scope_path=encode_scope(env_scope(uuid.UUID(dev["id"])))))  # fmt: skip
            s.commit()
        _ok(a.post("/api/approval-policies",
                   {"environment_id": dev["id"], "kind": "sql_write", "mode": "single"}))  # fmt: skip
        in_dev = _request(
            req_id, dev["id"], kind="sql_write", plan={"sql": "UPDATE t SET x = 1 WHERE id = 2"}
        )
        in_prod = _request(
            req_id, prod["id"], kind="sql_write", plan={"sql": "UPDATE t SET x = 1 WHERE id = 3"}
        )
        assert o.get(f"/api/approvals/{in_prod.id}").status_code == 404
        assert _ok(o.post(f"/api/approvals/{in_dev.id}/approve", {}))["state"] == "approved"

    with Session(engine) as s:
        actions = {
            e.action
            for e in s.scalars(select(AuditEvent).where(AuditEvent.approval_ref == str(req.id)))
        }
        assert {"approval.request", "approval.approve", "approval.use"} <= actions
        denied = s.scalars(
            select(AuditEvent).where(
                AuditEvent.approval_ref == str(req.id), AuditEvent.outcome == "denied"
            )
        ).all()
        assert len(denied) >= 3
        assert s.scalar(select(AuditEvent.id).where(
            AuditEvent.approval_ref == str(stale.id), AuditEvent.action == "approval.expire"))  # fmt: skip
        pol = s.scalars(select(AuditEvent).where(AuditEvent.action == "approval.policy.set",
                                                 AuditEvent.environment_id == uuid.UUID(prod["id"]))).all()  # fmt: skip
        assert {"kind": "access_change", "mode": "single"} in [e.before for e in pol]


def test_notifications(engine: Any) -> None:  # noqa: F811
    _a_id, admin = make(engine, "admin")
    req_id, requester = make(engine, "editor")
    with Browser() as a:
        signed_in(a, admin)
        prod = _env(a, is_production=True)
    req = _request(req_id, prod["id"], plan={**PLAN, "table": "public.n"})

    async def go() -> list[str]:
        eng = create_async_engine(DB_URL)  # type: ignore[arg-type]
        async with AsyncSession(eng) as db:
            emails = await approvals.approver_emails(db, req)
        await eng.dispose()
        return emails

    emails = asyncio.run(go())
    assert admin in emails and requester not in emails


def test_audit_viewer(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, viewer = make(engine, "viewer")
    mark = f"csvtest_{uuid.uuid4().hex[:8]}"
    with Session(engine) as s:
        record_event(s, AuditInput(Actor(id=None, kind="system"), f"{mark}.one", "success",
                                   target="=HYPERLINK(1)"))  # fmt: skip
        for i in range(3):
            record_event(s, AuditInput(Actor(id=None, kind="system"), f"{mark}.two", "failure",
                                       target=f"thing:{i}"))  # fmt: skip
        s.commit()
    with Browser() as a, Browser() as v:
        signed_in(a, admin)
        signed_in(v, viewer)
        assert v.get("/api/audit/events").status_code == 403
        assert v.get("/api/audit/export.csv").status_code == 403
        page = _ok(a.get(f"/api/audit/events?action={mark}.&limit=2"))
        assert len(page["events"]) == 2 and page["next_before_id"]
        rest = _ok(a.get(f"/api/audit/events?action={mark}.&before_id={page['next_before_id']}"))
        assert len(rest["events"]) == 2 and rest["next_before_id"] is None
        assert {e["outcome"] for e in _ok(
            a.get(f"/api/audit/events?action={mark}.&outcome=failure"))["events"]} == {"failure"}  # fmt: skip
        one = _ok(a.get(f"/api/audit/events?action={mark}.&target=thing:1"))["events"]
        assert [e["target"] for e in one] == ["thing:1"]
        assert a.get("/api/audit/events?action=DROP%20TABLE").status_code == 422
        assert isinstance(_ok(a.get("/api/audit/actions")), list)
        res = a.get(f"/api/audit/export.csv?action={mark}.")
        assert res.status_code == 200 and res.headers["content-type"].startswith("text/csv")
        rows = list(csv.DictReader(io.StringIO(res.text)))
        assert len(rows) == 4
        assert next(r for r in rows if r["action"] == f"{mark}.one")["target"] == "'=HYPERLINK(1)"
        ver = _ok(a.get("/api/audit/verify"))
        assert ver["intact"] is True and ver["checked"] > 0
    with Session(engine) as s:
        ex = s.scalars(select(AuditEvent).where(AuditEvent.action == "audit.export")
                       .order_by(AuditEvent.id.desc())).first()  # fmt: skip
        assert ex and ex.detail and ex.detail["rows"] == 4
        assert ex.detail["filters"] == {"action": f"{mark}."}


def test_app_role(engine: Any) -> None:  # noqa: F811
    assert DB_URL
    owner_url = DB_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    role = f"dc_app_{uuid.uuid4().hex[:8]}"
    pw = uuid.uuid4().hex + uuid.uuid4().hex
    with psycopg.connect(owner_url) as conn:
        with pytest.raises(RoleError, match="at least"):
            ensure_app_role(conn, role, "short")
        with pytest.raises(RoleError, match="lowercase"):
            ensure_app_role(conn, "Bad-Name", pw)
        owner = conn.execute("SELECT current_user").fetchone()
        assert owner
        with pytest.raises(RoleError, match="differ"):
            ensure_app_role(conn, owner[0], pw)
        ensure_app_role(conn, role, pw)
        ensure_app_role(conn, role, pw)  # repeatable
        stored = conn.execute(
            "SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,)
        ).fetchone()
        assert stored and str(stored[0]).startswith("SCRAM-SHA-256$")
    from urllib.parse import urlsplit

    u = urlsplit(owner_url)
    app_url = f"postgresql://{role}:{pw}@{u.hostname}:{u.port or 5432}{u.path}"
    try:
        with psycopg.connect(app_url, autocommit=True) as c:
            assert c.execute("SELECT count(*) FROM employee").fetchone() is not None
            for stmt, why in (
                ("UPDATE audit_event SET action = 'x' WHERE id = 1", "permission denied"),
                ("DELETE FROM audit_event", "permission denied"),
                ("TRUNCATE audit_event", "permission denied"),
                ("CREATE TABLE sneaky (id int)", "permission denied"),
                ("DROP TRIGGER audit_event_no_update_delete ON audit_event", "must be owner"),
                ("ALTER TABLE employee ADD COLUMN x int", "must be owner"),
                ("UPDATE alembic_version SET version_num = '0001'", "permission denied"),
            ):
                with pytest.raises(psycopg.Error, match=why):
                    c.execute(stmt)
        # Writing ordinary tables and appending audit records works through the app code.
        from sqlalchemy import create_engine

        eng = create_engine(app_url.replace("postgresql://", "postgresql+psycopg://", 1))
        with Session(eng) as s:
            row = record_event(s, AuditInput(Actor(id=None, kind="system"), "role.test", "success"))
            s.commit()
            assert row.id
        eng.dispose()
    finally:
        with psycopg.connect(owner_url, autocommit=True) as conn:
            conn.execute(f'DROP OWNED BY "{role}"')
            conn.execute(f'DROP ROLE "{role}"')
    assert os.environ.get("TEST_DATABASE_URL")
