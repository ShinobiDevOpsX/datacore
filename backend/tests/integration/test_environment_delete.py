"""Deleting an environment with everything in it (D-135): typed name, organization-level
only, refused while something runs there, approval for production, history pointing at its
endpoints removed, the audit log kept."""

import hashlib
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.access.models import AccessGrant
from app.modules.audit.models import AuditEvent
from app.modules.environments.models import Cluster, Endpoint, Environment
from app.modules.sql.models import SqlQuery
from app.modules.transfers.models import Transfer
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_monitoring import _grant

pytestmark = pytest.mark.integration


def _refused(r: Any, text: str) -> None:
    assert r.status_code == 400, r.text
    assert text in r.json()["error"]["message"], r.text


def _sql(s: Session, actor: str, ep: str, env: str, state: str) -> None:
    s.add(
        SqlQuery(
            id=uuid.uuid4(), actor_id=uuid.UUID(actor), endpoint_id=uuid.UUID(ep),
            environment_id=uuid.UUID(env), engine="postgresql", mode="read",
            query_text="SELECT 1", query_sha256=hashlib.sha256(b"SELECT 1").hexdigest(),
            state=state,
        )
    )  # fmt: skip


def _transfer(s: Session, actor: str, src: tuple[str, str], dst: tuple[str, str]) -> uuid.UUID:
    tid = uuid.uuid4()
    s.add(
        Transfer(
            id=tid, actor_id=uuid.UUID(actor), engine="postgresql",
            source_endpoint_id=uuid.UUID(src[0]), source_environment_id=uuid.UUID(src[1]),
            target_endpoint_id=uuid.UUID(dst[0]), target_environment_id=uuid.UUID(dst[1]),
            content="data", plan={}, plan_sha256="0" * 64, state="succeeded",
        )
    )  # fmt: skip
    return tid


def test_delete_environment_with_everything_in_it(engine: Any) -> None:  # noqa: F811
    admin_id, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)  # signed in once: a second sign-in would ask for a TOTP code
        _delete_flow(engine, b, admin_id)


def _delete_flow(engine: Any, b: Browser, admin_id: str) -> None:  # noqa: F811
    doomed = _env(b)
    other = _env(b)
    ep = _endpoint(b, _cluster(b, doomed["id"])["id"])
    other_ep = _endpoint(b, _cluster(b, other["id"])["id"])

    helper_id, helper = make(engine)
    _grant(engine, helper_id, "admin", doomed["id"])
    _grant(engine, helper_id, "viewer", other["id"])
    with Session(engine) as s:
        _sql(s, admin_id, ep["id"], doomed["id"], "succeeded")
        shared = _transfer(s, admin_id, (other_ep["id"], other["id"]), (ep["id"], doomed["id"]))
        s.commit()

    # Someone who manages only this environment can't delete it.
    with Browser() as h:
        signed_in(h, helper)
        assert h.get(f"/api/environments/{doomed['id']}/delete-preview").status_code == 403
        r = h.post(f"/api/environments/{doomed['id']}/delete", {"confirm": doomed["name"]})
        assert r.status_code == 403, r.text

    pre = _ok(b.get(f"/api/environments/{doomed['id']}/delete-preview"))
    assert pre["approval"] == "none" and pre["running"] == []
    assert (pre["clusters"], pre["endpoints"], pre["sql_queries"]) == (1, 1, 1)
    assert pre["transfers"] == 1 and pre["transfers_shared"] == 1
    assert pre["access_grants"] == 1

    _refused(
        b.post(f"/api/environments/{doomed['id']}/delete", {"confirm": "wrong"}),
        "to confirm",
    )
    # Something running there: refused until it finishes.
    with Session(engine) as s:
        _sql(s, admin_id, ep["id"], doomed["id"], "running")
        s.commit()
    _refused(
        b.post(f"/api/environments/{doomed['id']}/delete", {"confirm": doomed["name"]}),
        "1 SQL query",
    )
    with Session(engine) as s:
        s.query(SqlQuery).filter(SqlQuery.state == "running").filter(
            SqlQuery.endpoint_id == uuid.UUID(ep["id"])
        ).update({"state": "cancelled"})
        s.commit()

    out = _ok(b.post(f"/api/environments/{doomed['id']}/delete", {"confirm": doomed["name"]}))
    assert out["deleted"] is True
    assert b.get(f"/api/environments/{doomed['id']}").status_code == 404
    assert b.get(f"/api/environments/{other['id']}").status_code == 200

    did = uuid.UUID(doomed["id"])
    with Session(engine) as s:
        assert s.get(Environment, did) is None
        assert not s.scalar(select(func.count()).where(Cluster.environment_id == did))
        assert s.get(Endpoint, uuid.UUID(ep["id"])) is None
        assert s.get(Endpoint, uuid.UUID(other_ep["id"])) is not None
        assert s.get(Transfer, shared) is None  # gone from the other side's history too
        assert not s.scalar(select(func.count()).where(SqlQuery.endpoint_id == uuid.UUID(ep["id"])))
        grants = s.execute(
            select(AccessGrant.scope_path).where(AccessGrant.employee_id == uuid.UUID(helper_id))
        ).scalars()
        assert [g for g in grants if doomed["id"] in g] == []
        assert s.scalar(
            select(func.count()).where(AccessGrant.employee_id == uuid.UUID(helper_id))
        )  # the grant on the other environment stays
        ev = s.execute(
            select(AuditEvent).where(
                AuditEvent.action == "environment.delete", AuditEvent.environment_id == did
            )
        ).scalar_one()
        assert ev.before and ev.before["name"] == doomed["name"] and ev.before["endpoints"] == 1


def test_production_delete_needs_two_approvals(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    approvers = [make(engine, "admin")[1] for _ in range(2)]
    with Browser() as b:
        signed_in(b, admin)
        _production_flow(b, approvers)


def _production_flow(b: Browser, approvers: list[str]) -> None:
    prod = _env(b, is_production=True)
    url = f"/api/environments/{prod['id']}/delete"
    assert _ok(b.get(f"/api/environments/{prod['id']}/delete-preview"))["approval"] == "dual"
    r = b.post(url, {"confirm": prod["name"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required", r.text
    req = _ok(b.post(url, {"confirm": prod["name"], "reason": "decommissioned"}), 202)
    rid = req["approval"]["id"]
    assert b.get(f"/api/environments/{prod['id']}").status_code == 200  # nothing deleted

    for i, who in enumerate(approvers):
        with Browser() as a:
            signed_in(a, who)
            state = _ok(a.post(f"/api/approvals/{rid}/approve", {"comment": "ok"}))["state"]
            assert state == ("approved" if i == 1 else "pending")

    out = _ok(b.post(url, {"confirm": prod["name"], "approval_id": rid}))
    assert out["deleted"] is True
    assert b.get(f"/api/environments/{prod['id']}").status_code == 404
    # The approval keeps its history, with the environment link cleared; it can't be
    # used again.
    det = _ok(b.get(f"/api/approvals/{rid}"))
    assert det["state"] == "used" and det["environment_id"] is None
