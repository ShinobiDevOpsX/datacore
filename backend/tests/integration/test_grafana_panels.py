"""Grafana panels on the Overview (Phase 21, D-149)."""

from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditEvent
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_monitoring import _grant
from tests.integration.test_transfers import _msg, _ok

pytestmark = pytest.mark.integration
GRAFANA = "https://grafana.example.test"
LINK = f"{GRAFANA}/d/pg-1/postgres?orgId=1&var-instance=pg17&viewPanel=panel-7&from=now-1h"


def test_panels(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, org_viewer = make(engine, "viewer")
    scoped_id, scoped = make(engine)
    with (
        Browser(grafana_url=GRAFANA) as b,
        Browser(grafana_url=GRAFANA) as o,
        Browser(grafana_url=GRAFANA) as v,
    ):
        signed_in(b, admin)
        env, other = _env(b), _env(b)
        _grant(engine, scoped_id, "viewer", other["id"])
        assert _ok(b.get("/api/monitoring/config"))["grafana_url"] == GRAFANA

        url = f"/api/monitoring/grafana/panels?environment_id={env['id']}"
        assert _ok(b.get(url)) == {"can_manage": True, "panels": []}

        body = {
            "environment_id": env["id"],
            "slot": "postgresql",
            "title": "Connections",
            "url": LINK,
        }
        added = b.post("/api/monitoring/grafana/panels", body)
        assert added.status_code == 201, added.text
        panel = added.json()
        assert panel == {
            "id": panel["id"], "slot": "postgresql", "title": "Connections",
            "dashboard_uid": "pg-1", "dashboard_slug": "postgres", "panel_id": 7, "org_id": 1,
            "variables": {"instance": ["pg17"]},
        }  # fmt: skip
        assert _ok(b.get(url))["panels"] == [panel]

        # Another host, an unknown slot, a dashboard link without a panel: refused.
        res = b.post(
            "/api/monitoring/grafana/panels", {**body, "url": "https://evil.test/d/x/y?viewPanel=1"}
        )
        assert res.status_code == 422 and "must start with" in _msg(res) and "evil" not in res.text
        assert (
            b.post("/api/monitoring/grafana/panels", {**body, "slot": "mysql"}).status_code == 422
        )
        res = b.post("/api/monitoring/grafana/panels", {**body, "url": f"{GRAFANA}/d/x/y"})
        assert res.status_code == 422 and "dashboard link" in _msg(res)
        assert b.post("/api/monitoring/grafana/panels", {**body, "title": " "}).status_code == 422

        # Org-wide viewer sees the panels but can't change them.
        signed_in(o, org_viewer)
        assert _ok(o.get(url)) == {"can_manage": False, "panels": [panel]}
        assert o.post("/api/monitoring/grafana/panels", body).status_code == 403
        assert o.post(f"/api/monitoring/grafana/panels/{panel['id']}/delete").status_code == 403

        # A viewer of another environment can't see this one, or that its panels exist.
        signed_in(v, scoped)
        assert v.get(url).status_code == 404
        assert (
            v.get(f"/api/monitoring/grafana/panels?environment_id={other['id']}").status_code == 200
        )
        assert v.post(f"/api/monitoring/grafana/panels/{panel['id']}/delete").status_code == 404
        assert v.post("/api/monitoring/grafana/panels", body).status_code == 404

        assert b.post(f"/api/monitoring/grafana/panels/{panel['id']}/delete").status_code == 204
        assert b.post(f"/api/monitoring/grafana/panels/{panel['id']}/delete").status_code == 404
        assert _ok(b.get(url))["panels"] == []

    with Session(engine) as db:
        actions = list(
            db.scalars(
                select(AuditEvent.action)
                .where(AuditEvent.target == f"environment:{env['id']}")
                .where(AuditEvent.action.like("monitoring.grafana_panel.%"))
                .order_by(AuditEvent.id)
            )
        )
    assert actions == ["monitoring.grafana_panel.add", "monitoring.grafana_panel.remove"]


def test_not_configured(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser(grafana_url=None) as b:
        signed_in(b, admin)
        env = _env(b)
        assert _ok(b.get("/api/monitoring/config"))["grafana_url"] is None
        res = b.post(
            "/api/monitoring/grafana/panels",
            {"environment_id": env["id"], "slot": "redis", "title": "Memory", "url": LINK},
        )
        assert res.status_code == 400 and "isn't configured" in _msg(res)
        # Deleting the environment removes its panels with it (foreign key cascade).
        assert (
            b.get(f"/api/monitoring/grafana/panels?environment_id={env['id']}").status_code == 200
        )
