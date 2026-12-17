"""Kafka / Redpanda read-only views against disposable Redpanda v25.1.2 and Kafka 4.1
(Phase 7a)."""

import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from confluent_kafka import Consumer, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic

from app.adapters.base import ProbeError
from app.adapters.kafka_catalog import OPS, check_brokers, check_params
from app.core import config, rpc
from app.workers.tasks import KafkaReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

TOPIC = "dc7.orders"
GROUP = "dc7-group"


def _seed(name: str) -> None:
    bootstrap = f"{host(name)}:9092"
    admin = AdminClient({"bootstrap.servers": bootstrap})
    if TOPIC not in admin.list_topics(timeout=10).topics:
        for f in admin.create_topics(
            [NewTopic(TOPIC, num_partitions=3, replication_factor=1)]
        ).values():
            f.result(15)
    p = Producer({"bootstrap.servers": bootstrap})
    for i in range(30):
        p.produce(TOPIC, value=f"secret-payload-{i}", partition=i % 3)
    p.flush(15)
    c = Consumer({"bootstrap.servers": bootstrap, "group.id": GROUP, "enable.auto.commit": False})
    try:
        for attempt in range(30):  # the group coordinator may still be loading
            try:
                offsets = [TopicPartition(TOPIC, n, 4) for n in range(3)]
                c.commit(offsets=offsets, asynchronous=False)
                break
            except KafkaException:
                if attempt == 29:
                    raise
                time.sleep(0.5)
    finally:
        c.close()


@pytest.fixture(scope="module")
def seeded() -> None:
    for name in ("redpanda", "kafka"):
        _seed(name)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    s = config.get_settings().model_copy(
        update={"endpoint_allowed_networks": [f"{ip(n)}/32" for n in ("redpanda", "kafka")]}
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        assert task == "datacore.kafka.read"
        threading.Thread(target=KafkaReadTask().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield


def _kafka_endpoint(b: Browser, engine_: str) -> dict[str, Any]:
    env = _env(b)
    extra = {"admin_port": 9644} if engine_ == "redpanda" else {}
    return _endpoint(
        b,
        _cluster(b, env["id"], engine_)["id"],
        host=host(engine_),
        port=9092,
        secret_ref=None,
        username=None,
        **extra,
    )


@pytest.mark.parametrize("engine_", ["redpanda", "kafka"])
def test_explorer(engine: Any, seeded: None, worker: None, engine_: str) -> None:  # noqa: F811
    _, email = make(engine, "viewer")
    with Browser() as b:
        _, admin_email = make(engine, "admin")
        signed_in(b, admin_email)
        ep = _kafka_endpoint(b, engine_)
    with Browser() as b:
        signed_in(b, email)  # viewers see everything in 7a
        listed = next(e for e in _ok(b.get("/api/kafka/endpoints")) if e["id"] == ep["id"])
        assert listed["engine"] == engine_ and listed["permissions"] == ["kafka.read"]
        url = f"/api/endpoints/{ep['id']}/kafka"

        cluster = _ok(b.get(f"{url}/cluster"))["row"]
        assert len(cluster["brokers"]) == 1 and cluster["controller_id"] is not None
        assert cluster["topics"] >= 1
        if engine_ == "redpanda":
            assert cluster["version"].startswith("v25.1.2")
            assert cluster["health"]["is_healthy"] is True
        else:
            assert cluster["broker_config"].get("num.partitions") == "1"

        topics = _ok(b.get(f"{url}/topics"))["rows"]
        orders = next(t for t in topics if t["name"] == TOPIC)
        assert orders["partitions"] == 3 and orders["replication_factor"] == 1
        assert not any(t["internal"] for t in topics)
        with_internal = _ok(b.get(f"{url}/topics", params={"internal": "1"}))["rows"]
        if engine_ == "kafka":
            assert any(t["name"] == "__consumer_offsets" for t in with_internal)

        topic = _ok(b.get(f"{url}/topic", params={"topic": TOPIC}))["row"]
        assert [p["partition"] for p in topic["partitions"]] == [0, 1, 2]
        assert sum(p["messages"] for p in topic["partitions"]) >= 30
        retention = next(c for c in topic["configs"] if c["name"] == "retention.ms")
        assert retention["value"] and "is_default" in retention
        assert "secret-payload" not in str(topic)  # no message contents
        missing = b.get(f"{url}/topic", params={"topic": "dc7.none"})
        assert missing.status_code == 502 and "not found" in missing.json()["error"]["message"]

        kept = next(r for r in _ok(b.get(f"{url}/retention"))["rows"] if r["name"] == TOPIC)
        assert kept["retention.ms"] and kept["cleanup.policy"] == "delete"  # retention overview

        groups = _ok(b.get(f"{url}/groups"))["rows"]
        assert any(g["group"] == GROUP for g in groups)
        group = _ok(b.get(f"{url}/group", params={"group": GROUP}))["row"]
        assert group["members"] == [] and group["total_lag"] >= 30 - 12
        assert {o["committed"] for o in group["offsets"]} == {4}

        acls = _ok(b.get(f"{url}/acls"))
        assert isinstance(acls["rows"], list)
        if engine_ == "kafka":
            assert acls["rows"] == []  # no authorizer configured

        for params in ({"topic": "bad topic"}, {"topic": "a" * 250}):
            assert b.get(f"{url}/topic", params=params).status_code in (400, 422, 502)
        assert b.get(f"{url}/topic").status_code == 400
        assert b.get(f"{url}/topics", params={"internal": "x"}).status_code == 502
        assert b.get(f"{url}/messages").status_code == 404


def test_worker_rechecks(engine: Any, seeded: None, worker: None) -> None:  # noqa: F811
    nobody_id, _ = make(engine)
    _, admin_email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin_email)
        ep = _kafka_endpoint(b, "redpanda")
    replies: list[dict[str, Any]] = []
    orig = rpc.reply
    rpc.reply = lambda _s, _id, body: replies.append(body)  # type: ignore[assignment]
    try:
        KafkaReadTask().run(
            {
                "job_id": "5f0f0000-0000-4000-8000-000000000008",
                "actor_id": nobody_id,
                "actor_kind": "employee",
                "endpoint_id": ep["id"],
                "op": "topics",
                "params": {},
            }
        )
    finally:
        rpc.reply = orig  # type: ignore[assignment]
    assert replies[-1]["code"] == "forbidden"


def test_units() -> None:
    md = SimpleNamespace(brokers={1: SimpleNamespace(id=1, host="203.0.113.7", port=9092)})
    with pytest.raises(ProbeError, match=r"Broker 1 advertises 203\.0\.113\.7:9092"):
        check_brokers(md, ("10.0.0.0/8",))
    check_brokers(md, ("203.0.113.0/24",))
    with pytest.raises(ProbeError):
        check_params(OPS["topic"], {"topic": "a b"})
    with pytest.raises(ProbeError):
        check_params(OPS["group"], {"group": "x\n"})
    assert check_params(OPS["topics"], {"internal": "1"}) == {"internal": True}
    assert all(op.permission == "kafka.read" for op in OPS.values())
