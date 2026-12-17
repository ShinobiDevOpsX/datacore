"""Engine changes and SQL writes that go through approval (Phase 13b, D-097), against the
disposable PostgreSQL 14 target."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.approvals.plans import engine_kind
from app.modules.audit.models import AuditEvent
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import worker_settings  # noqa: F401
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_postgres_admin import _endpoint_with_login, _has, in_process_worker  # noqa: F401
from tests.integration.test_postgres_explorer import _pg14
from tests.integration.test_sql_workspace import worker  # noqa: F401
from tests.integration.test_sql_write import Writer, _ep, _pg, items  # noqa: F401
from tests.integration.test_transfers import _msg, _ok

pytestmark = pytest.mark.integration
USER = "dc13b_user"


@pytest.fixture
def clean() -> Iterator[None]:
    with _pg14() as c:
        c.execute(f"DROP ROLE IF EXISTS {USER}, {USER}2")
    yield
    with _pg14() as c:
        c.execute(f"DROP ROLE IF EXISTS {USER}, {USER}2")


def _approve(b: Browser, rid: str) -> None:
    assert _ok(b.post(f"/api/approvals/{rid}/approve", {"comment": "ok"}))["state"] == "approved"


def test_engine_change_with_approval(
    engine: Any,  # noqa: F811
    worker_settings: Any,  # noqa: F811
    in_process_worker: None,  # noqa: F811
    clean: None,
) -> None:
    _, admin = make(engine, "admin")
    _, approver = make(engine, "admin")
    with Browser() as a, Browser() as ap:
        signed_in(a, admin)
        signed_in(ap, approver)
        prod = _endpoint_with_login(a, production=True)
        url = f"/api/endpoints/{prod['id']}/postgres/changes/create_user"
        body = {"params": {"name": USER}}
        res = a.post(url, body)
        assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
        res = a.post(url, {**body, "reason": "New reporting service"})
        assert res.status_code == 202, res.text
        rid = res.json()["approval"]["id"]
        det = _ok(a.get(f"/api/approvals/{rid}"))
        assert det["plan"] == {"engine": "postgres", "op": "create_user", "params": {"name": USER}}
        assert det["kind"] == "access_change" and det["target"].endswith(prod["name"])
        assert "Create user" in det["summary"]
        res = a.post(url, {**body, "approval_id": rid})
        assert res.status_code == 400 and "pending" in _msg(res)
        _approve(ap, rid)
        res = a.post(url, {"params": {"name": USER + "2"}, "approval_id": rid})
        assert res.status_code == 400 and "changed" in _msg(res)
        res = ap.post(url, {**body, "approval_id": rid})  # only the requester runs it
        assert res.status_code == 400 and "not found" in _msg(res)
        out = _ok(a.post(url, {**body, "approval_id": rid}))
        assert out.get("password")  # shown once, as before
        assert _has("SELECT 1 FROM pg_roles WHERE rolname = 'dc13b_user'")
        res = a.post(url, {**body, "approval_id": rid})
        assert res.status_code == 400 and "used" in _msg(res)
        assert _ok(a.get(f"/api/approvals/{rid}"))["state"] == "used"

        # A policy of "none" lets it through; a non-production policy can require approval.
        env_id = _ok(a.get(f"/api/approvals/{rid}"))["environment_id"]
        _ok(
            a.post(
                "/api/approval-policies",
                {"environment_id": env_id, "kind": "access_change", "mode": "none"},
            )
        )
        assert _ok(a.post(url, {"params": {"name": USER + "2"}}))["password"]
        dev = _endpoint_with_login(a)
        dev_env = next(
            e["environment_id"]
            for e in _ok(a.get("/api/postgres/endpoints"))
            if e["id"] == dev["id"]
        )
        _ok(
            a.post(
                "/api/approval-policies",
                {"environment_id": dev_env, "kind": "access_change", "mode": "single"},
            )
        )
        res = a.post(
            f"/api/endpoints/{dev['id']}/postgres/changes/set_login",
            {"params": {"name": USER, "enabled": False}},
        )
        assert res.status_code == 409

    with Session(engine) as s:
        used = s.scalars(
            select(AuditEvent).where(
                AuditEvent.approval_ref == rid, AuditEvent.action == "approval.use"
            )
        ).all()
        assert [e.outcome for e in used].count("success") == 1
        assert {e.outcome for e in used} == {"success"}  # refusals above stopped at the API
        ok = s.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "postgres.create_user",
                AuditEvent.outcome == "success",
                AuditEvent.job_id == next(e.job_id for e in used if e.outcome == "success"),
            )
        ).all()
        assert len(ok) == 1


def test_sql_write_with_approval(engine: Any, worker: None, items: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, approver = make(engine, "admin")
    _, approver2 = make(engine, "admin")
    sql = "UPDATE dc8w_items SET n = 7 WHERE id = 2"
    with Browser() as a, Browser() as ap, Browser() as ap2:
        for b, e in ((a, admin), (ap, approver), (ap2, approver2)):
            signed_in(b, e)
        prod = _ep(a, "postgresql", production=True)
        w = Writer(a, prod)
        assert w.preview(sql)["approval"] == {"kind": "sql_write", "mode": "single"}
        res = w.execute(sql, 409)
        assert res["error"]["code"] == "approval_required"
        req = a.post(
            "/api/sql/write/request",
            {"endpoint_id": prod["id"], "sql": sql, "reason": "Fix a bad counter"},
        )
        assert req.status_code == 202, req.text
        rid = req.json()["approval"]["id"]
        det = _ok(a.get(f"/api/approvals/{rid}"))
        assert (
            det["plan"]["sql"] == sql
            and det["plan"]["statement"] == "UPDATE"
            and det["plan"]["database"] == "postgres"
        )
        _approve(ap, rid)
        assert "changed" in _msg_of(w.execute(sql.replace("7", "8"), 400, approval_id=rid))
        out = w.execute(sql, approval_id=rid)
        assert out["affected_rows"] == 1, out
        with _pg() as c:
            row = c.execute("SELECT n FROM dc8w_items WHERE id = 2").fetchone()
            assert row and row[0] == 7
        assert "used" in _msg_of(w.execute(sql, 400, approval_id=rid))

        # Destructive statements need two approvers by default.
        drop = "DELETE FROM dc8w_items"
        assert w.preview(drop)["approval"]["mode"] == "dual"
        rid2 = a.post(
            "/api/sql/write/request",
            {"endpoint_id": prod["id"], "sql": drop, "reason": "Reset the test table"},
        ).json()["approval"]["id"]
        _approve_once = _ok(ap.post(f"/api/approvals/{rid2}/approve", {}))
        assert _approve_once["state"] == "pending"
        assert "pending" in _msg_of(w.execute(drop, 400, approval_id=rid2))
        _approve(ap2, rid2)
        assert w.execute(drop, approval_id=rid2)["affected_rows"] == 5
        # Non-production needs nothing, as before.
        dev = _ep(a, "postgresql")
        res = a.post(
            "/api/sql/write/request",
            {"endpoint_id": dev["id"], "sql": sql, "reason": "Not needed here"},
        )
        assert res.status_code == 400 and "doesn't need approval" in _msg(res)


def _msg_of(body: Any) -> str:
    return str(body["error"]["message"])


def test_kinds() -> None:
    assert engine_kind("postgres", "rotate_password", {}) == "credential_rotation"
    assert engine_kind("kafka", "delete_topic", {}) == "kafka_topic_delete"
    assert (
        engine_kind("kafka", "set_topic_config", {"configs": {"retention.ms": "1"}})
        == "retention_reduction"
    )
    assert (
        engine_kind("kafka", "set_topic_config", {"configs": {"max.message.bytes": "1"}})
        == "data_change"
    )
    assert engine_kind("clickhouse", "set_ttl", {}) == "retention_reduction"
    assert engine_kind("redis", "delete_key", {}) == "data_change"
    assert engine_kind("redis", "acl_set_rules", {}) == "access_change"
