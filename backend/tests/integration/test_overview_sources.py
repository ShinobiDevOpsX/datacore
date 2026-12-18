"""Phase 18b (D-131): the Overview dashboard has no API of its own. It combines the
monitoring, environments, jobs, approvals and audit lists, each filtered on the server.
This pins that a person limited to one environment gets only that environment from every
source the dashboard reads, and no org-wide queue or audit data."""

from typing import Any

from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_monitoring import _grant


def test_dashboard_sources_follow_scope(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        mine, other = _env(b), _env(b)
        seen = _endpoint(b, _cluster(b, mine["id"])["id"])
        hidden = _endpoint(b, _cluster(b, other["id"])["id"])

    viewer_id, viewer = make(engine)
    _grant(engine, viewer_id, "viewer", mine["id"])
    with Browser() as b:
        signed_in(b, viewer)

        watched = {r["id"]: r for r in _ok(b.get("/api/monitoring/endpoints"))}
        assert seen["id"] in watched and hidden["id"] not in watched
        assert {r["environment_id"] for r in watched.values()} == {mine["id"]}

        envs = {e["id"] for e in _ok(b.get("/api/environments"))}
        assert mine["id"] in envs and other["id"] not in envs

        jobs = _ok(b.get("/api/monitoring/jobs"))
        assert jobs["system"] is False
        assert jobs["queues"] is None and jobs["workers"] is None

        for row in _ok(b.get("/api/approvals?state=open")):
            assert row["environment_id"] == mine["id"], row

        r = b.get("/api/audit/events?limit=10")
        assert r.status_code == 403  # the dashboard hides Recent activity
