"""Connection tests against disposable engines started by test.sh (Phase 3b):
PostgreSQL 14 and 17, ClickHouse, Redis, Redpanda and Kafka."""

import json
import os
import socket
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import ProbeError, Target
from app.adapters.probes import probe
from app.core import config
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.modules.environments.models import Endpoint
from app.workers.tasks import EndpointTestTask, HealthSweepTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

PREFIX = os.environ.get("TEST_TARGET_PREFIX")
TPW = os.environ.get("TEST_TARGET_PASSWORD", "")
if not PREFIX:
    pytest.skip("TEST_TARGET_PREFIX required (run via test.sh)", allow_module_level=True)

META = urlparse(os.environ["TEST_DATABASE_URL"])


def host(name: str) -> str:
    return f"{PREFIX}-{name}"


def ip(name: str) -> str:
    return socket.gethostbyname(host(name))


def target(engine_: str, name: str, port: int, **kw: Any) -> Target:
    return Target(
        engine=engine_,
        host=host(name),
        port=port,
        tls_mode="disable",
        timeout=5,
        address=ip(name),
        **kw,
    )


def test_postgresql_14_and_17() -> None:
    r14 = probe(target("postgresql", "pg14", 5432, username="probe", password=TPW))
    assert r14.version and r14.version.startswith("PostgreSQL 14") and r14.detail == "Connected."
    r17 = probe(
        target(
            "postgresql", "pg", 5432, username=META.username, password=META.password, database="t"
        )
    )
    assert r17.version and r17.version.startswith("PostgreSQL 17")
    with pytest.raises(ProbeError) as err:
        probe(target("postgresql", "pg14", 5432, username="probe", password="wrong-" + TPW))
    assert TPW not in err.value.message and "password authentication failed" in err.value.message


def test_clickhouse() -> None:
    r = probe(target("clickhouse", "ch", 8123, username="probe", password=TPW))
    assert r.version and r.version.startswith("ClickHouse 26.5")
    with pytest.raises(ProbeError):
        probe(target("clickhouse", "ch", 8123, username="probe", password="nope"))


def test_redis() -> None:
    r = probe(target("redis", "redis-auth", 6379, password=TPW))
    assert r.version and r.version.startswith("Redis 8")
    with pytest.raises(ProbeError) as err:
        probe(target("redis", "redis-auth", 6379, password="nope"))
    assert "Redis connection failed" in err.value.message


def test_redpanda_and_kafka() -> None:
    rp = probe(target("redpanda", "redpanda", 9092, admin_port=9644))
    assert rp.version == "Redpanda v25.1.2" and "1 broker(s)" in rp.detail
    no_admin = probe(target("redpanda", "redpanda", 9092))
    assert no_admin.version is None and "Admin API port" in no_admin.detail
    k = probe(target("kafka", "kafka", 9092))
    assert k.version is None and "1 broker(s)" in k.detail
    with pytest.raises(ProbeError):
        probe(Target("kafka", host("kafka"), 1, "disable", 2, ip("kafka")))


@pytest.fixture
def worker_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """What a worker would run with: dev secrets file and an allowlist of the targets."""
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/pg14/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip(n)}/32" for n in ("pg14", "redpanda")],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    yield s
    secrets._provider = None


def _payload(job: dict[str, Any], actor_id: str, endpoint_id: str) -> dict[str, Any]:
    return {
        "job_id": job["id"],
        "actor_id": actor_id,
        "actor_kind": "employee",
        "endpoint_id": endpoint_id,
    }


def _ref(path: str) -> dict[str, str]:
    return {"project": "datacore", "environment": "dev", "path": path, "key": "PASSWORD"}


def test_manual_test_flow(engine: Any, worker_settings: Any) -> None:  # noqa: F811
    admin_id, admin_email = make(engine, "admin")
    viewer_id, viewer_email = make(engine)
    with Browser() as b, Browser() as v:
        signed_in(b, admin_email)
        env = _env(b)
        pg = _cluster(b, env["id"])
        good = _endpoint(b, pg["id"], host=host("pg14"), username="probe", secret_ref=_ref("/pg14"))
        missing = _endpoint(b, pg["id"], host=host("pg14"), username="probe", secret_ref=_ref("/x"))
        outside = _endpoint(b, pg["id"], host=host("ch"), port=8123, secret_ref=None)

        job = _ok(b.post(f"/api/endpoints/{good['id']}/test"), 202)
        assert job["state"] == "queued"
        EndpointTestTask().run(_payload(job, admin_id, good["id"]))
        assert _ok(b.get(f"/api/jobs/{job['id']}"))["state"] == "succeeded"

        for ep, expect in ((missing, "was not found"), (outside, "outside the allowed networks")):
            j = _ok(b.post(f"/api/endpoints/{ep['id']}/test"), 202)
            EndpointTestTask().run(_payload(j, admin_id, ep["id"]))
            row = next(
                e
                for c in _ok(b.get(f"/api/environments/{env['id']}"))["clusters"]
                for e in c["endpoints"]
                if e["id"] == ep["id"]
            )
            assert row["health_status"] == "unhealthy" and expect in row["health_detail"]

        detail = _ok(b.get(f"/api/environments/{env['id']}"))
        row = next(e for e in detail["clusters"][0]["endpoints"] if e["id"] == good["id"])
        assert row["health_status"] == "healthy" and row["engine_version"].startswith(
            "PostgreSQL 14"
        )

        # Jobs are private to whoever started them; viewers can't run tests.
        signed_in(v, viewer_email)
        assert v.get(f"/api/jobs/{job['id']}").status_code == 404
        b.post(f"/api/employees/{viewer_id}/grants", {"role": "viewer"})
        assert v.post(f"/api/endpoints/{good['id']}/test").status_code == 403

        # Disabled endpoints can't be tested.
        b.post(f"/api/endpoints/{good['id']}/status", {"status": "disabled"})
        assert b.post(f"/api/endpoints/{good['id']}/test").status_code == 400

    with Session(engine) as s:
        events = s.execute(
            select(AuditEvent.outcome).where(
                AuditEvent.action == "endpoint.test", AuditEvent.target == f"endpoint:{good['id']}"
            )
        ).scalars()
        assert list(events) == ["success"]
        dumped = json.dumps(
            [
                (e.before, e.after, e.detail)
                for e in s.execute(
                    select(AuditEvent).where(AuditEvent.environment_id == uuid.UUID(env["id"]))
                ).scalars()
            ],
            default=str,
        )
        assert TPW not in dumped


def test_worker_rechecks_permission(engine: Any, worker_settings: Any) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        env = _env(admin)
        ep = _endpoint(admin, _cluster(admin, env["id"])["id"], host=host("pg14"))
        g = _ok(
            admin.post(
                f"/api/employees/{user_id}/grants",
                {"role": "editor", "scope": {"level": "environment", "id": env["id"]}},
            ),
            201,
        )
        signed_in(user, user_email)
        job = _ok(user.post(f"/api/endpoints/{ep['id']}/test"), 202)
        admin.post(f"/api/employees/{user_id}/grants/{g['id']}/revoke")  # revoked while queued
        EndpointTestTask().run(_payload(job, user_id, ep["id"]))
        done = _ok(user.get(f"/api/jobs/{job['id']}"))
        assert done["state"] == "failed" and done["error"] == "Not permitted."
    with Session(engine) as s:
        assert s.get(Endpoint, uuid.UUID(ep["id"])).health_status == "unknown"  # type: ignore[union-attr]


def test_health_sweep(engine: Any, worker_settings: Any) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin_email)
        env = _env(b)
        rp = _cluster(b, env["id"], "redpanda")
        ep = _endpoint(
            b,
            rp["id"],
            host=host("redpanda"),
            port=9092,
            admin_port=9644,
            secret_ref=None,
            username=None,
        )
    HealthSweepTask().run({"actor_kind": "system"})
    with Session(engine) as s:
        row = s.get(Endpoint, uuid.UUID(ep["id"]))
        assert row is not None
        assert row.health_status == "healthy", row.health_detail
        assert row.engine_version == "Redpanda v25.1.2"
        changed = s.execute(
            select(AuditEvent.actor_kind).where(
                AuditEvent.action == "endpoint.health_changed",
                AuditEvent.target == f"endpoint:{ep['id']}",
            )
        ).scalars()
        assert list(changed) == ["system"]
    # A second sweep with no change adds no audit noise.
    HealthSweepTask().run({"actor_kind": "system"})
    with Session(engine) as s:
        n = s.execute(
            select(AuditEvent.id).where(
                AuditEvent.action == "endpoint.health_changed",
                AuditEvent.target == f"endpoint:{ep['id']}",
            )
        ).all()
        assert len(n) == 1
    with pytest.raises(PermissionError):
        HealthSweepTask().run({"actor_kind": "employee", "actor_id": str(uuid.uuid4())})


def test_check_endpoints_report(
    engine: Any,  # noqa: F811
    worker_settings: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """14b deployment check: network step first, then the audited connection test."""
    from app.cli import main as cli
    from app.modules.access.authz import Actor
    from app.modules.environments.connectivity import reachability_report

    _, admin_email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin_email)
        env = _env(b)
        pg = _cluster(b, env["id"])
        good = _endpoint(b, pg["id"], host=host("pg14"), username="probe", secret_ref=_ref("/pg14"))
        closed = _endpoint(b, pg["id"], host=host("pg14"), port=1, secret_ref=None)
        outside = _endpoint(b, pg["id"], host=host("ch"), port=8123, secret_ref=None)
    with Session(engine) as s:
        rows = {
            r.endpoint: r
            for r in reachability_report(s, worker_settings, Actor(id=None, kind="system"))
            if r.environment == env["name"]
        }
    assert (rows[good["name"]].network, rows[good["name"]].health) == ("ok", "healthy")
    assert rows[good["name"]].tls_mode == "disable"
    assert (rows[closed["name"]].network, rows[closed["name"]].health) == ("unreachable", "skipped")
    assert rows[outside["name"]].network == "not allowed"
    assert "outside the allowed networks" in rows[outside["name"]].detail
    with Session(engine) as s:
        audited = s.execute(
            select(AuditEvent.actor_kind).where(
                AuditEvent.action == "endpoint.test", AuditEvent.target == f"endpoint:{good['id']}"
            )
        ).scalars()
        assert list(audited) == ["system"]
    # The CLI prints the same, never a password, and fails while anything is unhealthy.
    assert cli(["check-endpoints"]) == 1
    out = capsys.readouterr().out
    assert (
        f"{good['name']} (postgresql, {host('pg14')}:5432, TLS disable): network ok, healthy" in out
    )
    assert TPW not in out
