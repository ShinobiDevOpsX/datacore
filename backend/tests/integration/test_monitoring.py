"""Monitoring dashboard: figures, background jobs, service map (Phase 12a)."""
# ruff: noqa: E501  (long literal rows in test setup)

import json
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from confluent_kafka import Consumer, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import monitoring as monitoring_adapter
from app.adapters.base import ProbeError
from app.core import config
from app.integrations import secrets
from app.modules.access.models import AccessGrant, Role
from app.modules.access.service import encode_scope
from app.modules.audit.models import AuditEvent
from app.modules.environments import connectivity
from app.modules.environments.service import env_scope
from app.modules.monitoring.models import EndpointMetric
from app.modules.retention.models import RetentionPolicy, RetentionPolicyRun
from app.modules.transfers.models import Transfer
from app.workers.tasks import HealthSweepTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import REF, _msg, _ok

pytestmark = pytest.mark.integration


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/tr/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [
                f"{ip(n)}/32" for n in ("pg17", "ch", "redis-auth", "kafka")
            ],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    yield
    secrets._provider = None


def _lagging_group(name: str) -> None:
    """A fresh topic with 30 messages and a group that committed 4 per partition (lag 18)."""
    topic, group = f"dc12.{uuid.uuid4().hex[:6]}", f"dc12-{uuid.uuid4().hex[:6]}"
    bootstrap = f"{host(name)}:9092"
    admin = AdminClient({"bootstrap.servers": bootstrap})
    for f in admin.create_topics(
        [NewTopic(topic, num_partitions=3, replication_factor=1)]
    ).values():
        f.result(15)
    p = Producer({"bootstrap.servers": bootstrap})
    for i in range(30):
        p.produce(topic, value=b"x", partition=i % 3)
    p.flush(15)
    c = Consumer({"bootstrap.servers": bootstrap, "group.id": group, "enable.auto.commit": False})
    try:
        for attempt in range(30):  # the group coordinator may still be loading
            try:
                c.commit(
                    offsets=[TopicPartition(topic, n, 4) for n in range(3)], asynchronous=False
                )
                break
            except KafkaException:
                if attempt == 29:
                    raise
                time.sleep(0.5)
    finally:
        c.close()


def _endpoints(b: Browser, env_id: str) -> dict[str, dict[str, Any]]:
    def ep(engine_: str, **extra: Any) -> dict[str, Any]:
        return _endpoint(b, _cluster(b, env_id, engine_)["id"], **extra)

    return {
        "postgresql": ep(
            "postgresql", host=host("pg17"), port=5432, username="probe", secret_ref=REF,
            database="postgres",
        ),
        "clickhouse": ep("clickhouse", host=host("ch"), port=8123, username="probe", secret_ref=REF),
        "redis": ep("redis", host=host("redis-auth"), port=6379, username="default", secret_ref=REF),
        "kafka": ep("kafka", host=host("kafka"), port=9092, username=None, secret_ref=None),
    }  # fmt: skip


def _sweep(monkeypatch: pytest.MonkeyPatch, ids: list[str]) -> dict[str, Any]:
    """The scheduled sweep, limited to this test's endpoints."""
    monkeypatch.setattr(connectivity, "active_endpoint_ids", lambda _s: [uuid.UUID(i) for i in ids])
    out = HealthSweepTask().run({"actor_kind": "system"})
    assert isinstance(out, dict)
    return out


def _grant(engine: Any, emp_id: str, role: str, env_id: str) -> None:  # noqa: F811
    with Session(engine) as s:
        rid = s.execute(select(Role.id).where(Role.key == role)).scalar_one()
        s.add(
            AccessGrant(
                employee_id=uuid.UUID(emp_id), role_id=rid, effect="allow",
                scope_path=encode_scope(env_scope(uuid.UUID(env_id))),
            )
        )  # fmt: skip
        s.commit()


def test_figures(engine: Any, worker: None, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _lagging_group("kafka")
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        env = _env(b)
        eps = _endpoints(b, env["id"])
        broken = _endpoint(b, _cluster(b, env["id"], "redis")["id"], host="198.51.100.7", port=6379)
        ids = [e["id"] for e in eps.values()] + [broken["id"]]
        counts = _sweep(monkeypatch, ids)
        assert counts.get("healthy") == 4 and counts.get("unhealthy") == 1, counts

        rows = {r["id"]: r for r in _ok(b.get("/api/monitoring/endpoints"))}
        pg, ch, rd, kf = (
            rows[eps[k]["id"]] for k in ("postgresql", "clickhouse", "redis", "kafka")
        )
        assert pg["health"] == "healthy" and pg["page"] == f"/postgresql/{pg['id']}"
        assert pg["figures"]["sessions"] >= 1 and pg["figures"]["max_connections"] > 0
        assert set(pg["figures"]) == {
            "sessions", "active", "long_running", "waiting_on_locks", "hidden", "max_connections"
        }  # fmt: skip
        assert ch["figures"]["running_queries"] >= 1 and ch["figures"]["memory_bytes"] is not None
        assert rd["figures"]["clients"] >= 1 and rd["figures"]["memory_bytes"] > 0
        assert kf["figures"]["total_lag"] >= 18 and kf["figures"]["groups_lagging"] >= 1
        assert kf["figures"]["brokers"] == 1 and kf["page"] == f"/kafka/{kf['id']}"
        bad = rows[broken["id"]]
        assert bad["health"] == "unhealthy" and bad["figures"] is None and bad["figures_at"] is None
        # Figures never carry passwords, hosts or query text.
        if TPW:
            assert TPW not in json.dumps(list(rows.values()))

        # A failed read is stored as a message; health is unaffected.
        def boom(_t: Any) -> dict[str, Any]:
            raise ProbeError("Redis figures failed: NOPERM")

        monkeypatch.setattr(monitoring_adapter, "figures", boom)
        _sweep(monkeypatch, [eps["redis"]["id"]])
        rd = next(r for r in _ok(b.get("/api/monitoring/endpoints")) if r["id"] == rd["id"])
        assert rd["health"] == "healthy" and rd["figures"] is None
        assert rd["figures_error"] == "Redis figures failed: NOPERM"

        hist = _ok(b.get(f"/api/monitoring/endpoints/{pg['id']}/figures?hours=48"))
        assert len(hist) == 1 and hist[0]["figures"]["sessions"] >= 1
        assert b.get(f"/api/monitoring/endpoints/{pg['id']}/figures?hours=49").status_code == 422
        assert b.get(f"/api/monitoring/endpoints/{uuid.uuid4()}/figures").status_code == 404

        # Older than 48 hours: purged by the next sweep.
        with Session(engine) as s:
            s.add(
                EndpointMetric(
                    endpoint_id=uuid.UUID(pg["id"]), figures={"sessions": 1},
                    collected_at=datetime.now(UTC) - timedelta(hours=49),
                )
            )  # fmt: skip
            s.commit()
        assert len(_ok(b.get(f"/api/monitoring/endpoints/{pg['id']}/figures?hours=48"))) == 1
        _sweep(monkeypatch, [])
        with Session(engine) as s:
            old = s.scalar(
                select(EndpointMetric.id).where(
                    EndpointMetric.collected_at < datetime.now(UTC) - timedelta(hours=48)
                )
            )
        assert old is None


def test_scope_and_jobs(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    scoped_id, scoped = make(engine)
    _, org_viewer = make(engine, "viewer")
    with Browser() as b, Browser() as v, Browser() as o:
        signed_in(b, admin)
        env_a, env_b = _env(b), _env(b)
        ep_a = _endpoint(b, _cluster(b, env_a["id"], "postgresql")["id"])
        ep_b = _endpoint(b, _cluster(b, env_b["id"], "postgresql")["id"])
        _grant(engine, scoped_id, "viewer", env_a["id"])
        admin_id = _ok(b.get("/api/auth/me"))["employee"]["id"]

        # A failed retention run on A, a silent transfer between A and B, both recent.
        now = datetime.now(UTC)
        with Session(engine) as s:
            pol = RetentionPolicy(
                id=uuid.uuid4(), name=f"pol-{uuid.uuid4().hex[:5]}", endpoint_id=uuid.UUID(ep_a["id"]),
                engine="postgresql", database="d", schema_name="public", table_name="t",
                keep_days=30, action="archive", max_partitions=5, status="paused",
                owner_id=uuid.UUID(admin_id),
            )  # fmt: skip
            s.add(pol)
            s.flush()
            pol_name = pol.name
            s.add(
                RetentionPolicyRun(
                    id=uuid.uuid4(), policy_id=pol.id, trigger="schedule", state="refused",
                    planned=0, done=0, results=[], error="Owner no longer allowed.",
                    started_at=now - timedelta(minutes=5), finished_at=now - timedelta(minutes=4),
                )
            )  # fmt: skip
            s.add(
                Transfer(
                    id=uuid.uuid4(), actor_id=uuid.UUID(admin_id), engine="postgresql",
                    source_endpoint_id=uuid.UUID(ep_a["id"]), target_endpoint_id=uuid.UUID(ep_b["id"]),
                    source_environment_id=uuid.UUID(env_a["id"]),
                    target_environment_id=uuid.UUID(env_b["id"]), content="data", plan={},
                    plan_sha256="0" * 64, state="running", started_at=now - timedelta(hours=1),
                    heartbeat_at=now - timedelta(minutes=30),
                )
            )  # fmt: skip
            s.commit()

        jobs = _ok(b.get("/api/monitoring/jobs"))
        assert jobs["system"] is True
        assert [q["name"] for q in jobs["queues"]] == [
            "interactive", "celery", "sql", "transfer", "migration"
        ]  # fmt: skip
        assert all(isinstance(q["waiting"], int) for q in jobs["queues"])
        assert isinstance(jobs["workers"], list)
        kinds = {(p["kind"], p["state"], p["stuck"]) for p in jobs["problems"]}
        assert ("retention", "refused", False) in kinds and ("transfer", "running", True) in kinds
        ret = next(
            p for p in jobs["problems"] if p["title"].startswith(f"Retention policy {pol_name}")
        )
        assert ret["error"] == "Owner no longer allowed." and ret["page"] == "/retention"

        # Scoped viewer: only environment A; no queues or workers; the transfer touches B.
        signed_in(v, scoped)
        ids = {r["id"] for r in _ok(v.get("/api/monitoring/endpoints"))}
        assert ep_a["id"] in ids and ep_b["id"] not in ids
        assert v.get(f"/api/monitoring/endpoints/{ep_b['id']}/figures").status_code == 404
        vj = _ok(v.get("/api/monitoring/jobs"))
        assert vj["system"] is False and vj["queues"] is None and vj["workers"] is None
        assert {p["kind"] for p in vj["problems"]} == {"retention"}

        # Org-wide viewer sees queues but can't change the service map.
        signed_in(o, org_viewer)
        assert _ok(o.get("/api/monitoring/jobs"))["system"] is True
        assert o.post("/api/monitoring/services", {"name": "x"}).status_code == 403


def test_services(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    scoped_id, scoped = make(engine)
    _, org_viewer = make(engine, "viewer")
    with Browser() as b, Browser() as v, Browser() as o:
        signed_in(b, admin)
        env_a, env_b = _env(b), _env(b)
        pg = _endpoint(b, _cluster(b, env_a["id"], "postgresql")["id"])
        kf = _endpoint(b, _cluster(b, env_b["id"], "kafka")["id"], host="kafka.internal.example",
                       port=9092, username=None, secret_ref=None)  # fmt: skip
        rd = _endpoint(b, _cluster(b, env_a["id"], "redis")["id"], port=6379)
        _grant(engine, scoped_id, "viewer", env_a["id"])
        name = f"billing-{uuid.uuid4().hex[:6]}"

        res = b.post("/api/monitoring/services", {"name": "bad\x07name"})
        assert res.status_code == 422
        sid = _ok(b.post("/api/monitoring/services", {"name": name, "team": "Payments"}), 201)["id"]
        res = b.post("/api/monitoring/services", {"name": name})
        assert res.status_code == 400 and "already exists" in _msg(res)
        links = f"/api/monitoring/services/{sid}/links"

        res = b.post(links, {"endpoint_id": pg["id"], "kind": "topic", "name": "t"})
        assert res.status_code == 400 and "can't be linked" in _msg(res)
        res = b.post(links, {"endpoint_id": pg["id"], "kind": "database", "name": ""})
        assert res.status_code == 400 and "name is required" in _msg(res)
        res = b.post(links, {"endpoint_id": rd["id"], "kind": "redis_db", "name": "x"})
        assert res.status_code == 400 and "number" in _msg(res)
        assert (
            b.post(links, {"endpoint_id": str(uuid.uuid4()), "kind": "endpoint"}).status_code == 404
        )
        db_link = _ok(
            b.post(links, {"endpoint_id": pg["id"], "kind": "database", "name": "billing",
                           "access": "read_write"}), 201,
        )["id"]  # fmt: skip
        _ok(b.post(links, {"endpoint_id": kf["id"], "kind": "consumer_group", "name": "billing-c",
                           "access": "read"}), 201)  # fmt: skip
        _ok(b.post(links, {"endpoint_id": rd["id"], "kind": "redis_db", "name": "3"}), 201)
        res = b.post(links, {"endpoint_id": pg["id"], "kind": "database", "name": "billing"})
        assert res.status_code == 400 and "already has that link" in _msg(res)
        # A whole-endpoint link ignores any name.
        _ok(b.post(links, {"endpoint_id": pg["id"], "kind": "endpoint", "name": "ignored"}), 201)

        out = _ok(b.get("/api/monitoring/services"))
        assert out["can_create"] is True
        svc = next(s for s in out["services"] if s["id"] == sid)
        assert svc["team"] == "Payments" and svc["hidden_links"] == 0 and svc["can_manage"]
        assert {(lk["kind"], lk["name"]) for lk in svc["links"]} == {
            ("database", "billing"), ("consumer_group", "billing-c"), ("redis_db", "3"),
            ("endpoint", ""),
        }  # fmt: skip
        assert all(lk["health"] == "unknown" for lk in svc["links"])

        # Scoped viewer (environment A): sees the service, not the Kafka link or its count.
        signed_in(v, scoped)
        vout = _ok(v.get("/api/monitoring/services"))
        assert vout["can_create"] is False
        vs = next(s for s in vout["services"] if s["id"] == sid)
        assert {lk["kind"] for lk in vs["links"]} == {"database", "redis_db", "endpoint"}
        assert vs["hidden_links"] is None and vs["can_manage"] is False
        for res in (
            v.post("/api/monitoring/services", {"name": "x"}),
            v.patch(f"/api/monitoring/services/{sid}", {"name": "x"}),
            v.post(links, {"endpoint_id": pg["id"], "kind": "endpoint"}),
            v.post(f"{links}/{db_link}/delete"),
            v.post(f"/api/monitoring/services/{sid}/delete"),
        ):
            assert res.status_code == 403, res.text

        # A service with no links in the viewer's scope is hidden from scoped viewers only.
        lonely = _ok(
            b.post("/api/monitoring/services", {"name": f"lonely-{uuid.uuid4().hex[:6]}"}), 201
        )["id"]
        assert lonely not in {s["id"] for s in _ok(v.get("/api/monitoring/services"))["services"]}
        signed_in(o, org_viewer)
        oout = _ok(o.get("/api/monitoring/services"))
        assert lonely in {s["id"] for s in oout["services"]}
        assert next(s for s in oout["services"] if s["id"] == sid)["hidden_links"] == 0

        r = b.patch(
            f"/api/monitoring/services/{sid}", {"name": name + "-x", "description": "Bills"}
        )
        assert r.status_code == 204
        assert b.post(f"{links}/{uuid.uuid4()}/delete").status_code == 404
        assert b.post(f"{links}/{db_link}/delete").status_code == 204
        svc = next(s for s in _ok(b.get("/api/monitoring/services"))["services"] if s["id"] == sid)
        assert (
            svc["name"] == name + "-x" and svc["description"] == "Bills" and len(svc["links"]) == 3
        )
        assert b.post(f"/api/monitoring/services/{sid}/delete").status_code == 204
        assert sid not in {s["id"] for s in _ok(b.get("/api/monitoring/services"))["services"]}

    with Session(engine) as s:
        actions = set(
            s.scalars(select(AuditEvent.action).where(AuditEvent.target == f"service:{sid}")).all()
        )
    assert actions == {
        "monitoring.service.create", "monitoring.service.update", "monitoring.service.delete",
        "monitoring.service.link.add", "monitoring.service.link.remove",
    }  # fmt: skip


def test_units() -> None:
    assert monitoring_adapter.KAFKA_GROUPS_MAX == 50
    with pytest.raises(ProbeError):
        monitoring_adapter.figures(
            type("T", (), {"engine": "mysql"})()  # type: ignore[arg-type]
        )
