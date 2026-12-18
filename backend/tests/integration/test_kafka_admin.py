"""Kafka / Redpanda changes (Phase 7b) against disposable Redpanda v25.1.2, Kafka 4.1 and
Kafka 4.1 with SCRAM logins and the ACL authorizer."""

import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from confluent_kafka import Consumer, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import (
    AdminClient,
    ConfigResource,
    ResourceType,
    ScramCredentialInfo,
    ScramMechanism,
    UserScramCredentialDeletion,
    UserScramCredentialUpsertion,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import kafka_admin
from app.adapters.base import ProbeError
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.tasks import KafkaChangeTask, KafkaReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

REF = {"project": "datacore", "environment": "dev", "path": "/kafka", "key": "PASSWORD"}
NAMES = ("redpanda", "kafka", "kafka-sasl")


def _conf(name: str) -> dict[str, Any]:
    conf: dict[str, Any] = {"bootstrap.servers": f"{host(name)}:9092"}
    if name == "kafka-sasl":
        conf.update(
            {
                "security.protocol": "SASL_PLAINTEXT",
                "sasl.mechanism": "SCRAM-SHA-256",
                "sasl.username": "probe",
                "sasl.password": TPW,
            }
        )
    return conf


def _uniq(prefix: str) -> str:
    return f"{prefix}.{uuid.uuid4().hex[:8]}"


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/kafka/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip(n)}/32" for n in NAMES],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    tasks = {"datacore.kafka.read": KafkaReadTask, "datacore.kafka.change": KafkaChangeTask}

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


def _ep(
    b: Browser, name: str, *, production: bool = False, allow: bool = False, manage: bool = True
) -> dict[str, Any]:
    env = _env(b, is_production=production)
    engine_ = "redpanda" if name == "redpanda" else "kafka"
    extra: dict[str, Any] = {"secret_ref": None, "username": None}
    if name == "kafka-sasl":
        extra = {"username": "probe", "secret_ref": REF, "sasl_mechanism": "SCRAM-SHA-256"}
        if manage:
            extra |= {"manage_username": "probe", "manage_secret_ref": REF}
    if allow:
        extra["changes_allowed"] = True
    return _endpoint(b, _cluster(b, env["id"], engine_)["id"], host=host(name), port=9092, **extra)


def _changer(b: Browser, ep: dict[str, Any]) -> Any:
    url = f"/api/endpoints/{ep['id']}/kafka/changes"

    def change(op: str, code: int = 200, **params: Any) -> Any:
        res = b.post(f"{url}/{op}", {"params": params})
        assert res.status_code == code, (op, res.text)
        return res.json()

    return change


def _msg(res: Any) -> str:
    return str(res["error"]["message"])


def _events(engine: Any, ep: dict[str, Any]) -> list[AuditEvent]:  # noqa: F811
    with Session(engine) as s:
        return list(
            s.execute(select(AuditEvent).where(AuditEvent.target == f"endpoint:{ep['id']}"))
            .scalars()
            .all()
        )


def _topic_configs(name: str, topic: str) -> dict[str, str]:
    a = AdminClient(_conf(name))
    res = ConfigResource(ResourceType.TOPIC, topic)
    return {k: v.value for k, v in a.describe_configs([res])[res].result(15).items()}


class _Reader:
    """A consumer group member that keeps polling, so the group stays active."""

    def __init__(self, name: str, topic: str, group: str) -> None:
        self.c = Consumer(
            _conf(name)
            | {"group.id": group, "auto.offset.reset": "earliest", "session.timeout.ms": 10000}
        )
        self.c.subscribe([topic])
        self.stop = threading.Event()
        self.assigned = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()
        assert self.assigned.wait(30), "consumer got no assignment"

    def _run(self) -> None:
        while not self.stop.is_set():
            self.c.poll(0.2)
            if self.c.assignment():
                self.assigned.set()
        self.c.close()

    def close(self) -> None:
        self.stop.set()
        self.t.join(15)


@pytest.mark.parametrize("name", ["redpanda", "kafka-sasl"])
def test_topics(engine: Any, worker: None, name: str) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    topic = _uniq("dc7b")
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b, name, allow=name == "redpanda")
        listed = next(e for e in _ok(b.get("/api/kafka/endpoints")) if e["id"] == ep["id"])
        assert listed["changes_blocked"] is None
        assert {"kafka.topic.manage", "kafka.acl.manage"} <= set(listed["permissions"])
        change = _changer(b, ep)

        # Create: settings from the fixed list only, RF no larger than the brokers.
        bad = change(
            "create_topic",
            400,
            topic=topic,
            partitions=1,
            replication_factor=1,
            configs={"unclean.leader.election.enable": "true"},
        )
        assert "doesn't change" in _msg(bad)
        bad = change("create_topic", 400, topic=topic, partitions=1, replication_factor=3)
        assert "replication factor" in _msg(bad)
        assert "internal topics" in _msg(
            change("create_topic", 400, topic="__x", partitions=1, replication_factor=1)
        )
        change(
            "create_topic",
            topic=topic,
            partitions=2,
            replication_factor=1,
            configs={"retention.ms": "86400000", "cleanup.policy": "delete"},
        )
        assert _topic_configs(name, topic)["retention.ms"] == "86400000"
        assert "already exists" in _msg(
            change("create_topic", 400, topic=topic, partitions=1, replication_factor=1)
        )

        # Settings: a shorter retention can delete data and needs explicit confirmation.
        prev = change("topic_config_preview", topic=topic, configs={"retention.ms": "3600000"})
        assert prev["deletes_data"] is True
        assert prev["changes"][0] == {
            "name": "retention.ms",
            "current": "86400000",
            "new": "3600000",
            "deletes_data": True,
        }
        refused = change("set_topic_config", 400, topic=topic, configs={"retention.ms": "3600000"})
        assert "Confirm the data loss" in _msg(refused)
        assert _topic_configs(name, topic)["retention.ms"] == "86400000"
        change(
            "set_topic_config",
            topic=topic,
            configs={"retention.ms": "3600000"},
            confirm_data_loss=True,
        )
        assert _topic_configs(name, topic)["retention.ms"] == "3600000"
        longer = change(
            "set_topic_config",
            topic=topic,
            configs={"retention.ms": "-1", "compression.type": "zstd"},
        )
        assert longer["deletes_data"] is False
        assert _topic_configs(name, topic)["compression.type"] == "zstd"
        change("set_topic_config", 400, topic=topic, configs={"retention.ms": "soon"})

        # Partitions only grow.
        assert "only grow" in _msg(change("add_partitions", 400, topic=topic, total=2))
        change("add_partitions", topic=topic, total=4)
        md = AdminClient(_conf(name)).list_topics(topic, timeout=10)
        assert len(md.topics[topic].partitions) == 4

        # Delete: refused while a consumer group is reading, then typed name needed.
        p = Producer(_conf(name))
        for i in range(8):
            p.produce(topic, value=f"m{i}", partition=i % 4)
        p.flush(15)
        reader = _Reader(name, topic, _uniq("dc7b-g"))
        try:
            prev = change("delete_topic_preview", topic=topic)
            assert prev["can_delete"] is False and prev["messages"] == 8
            assert len(prev["active_groups"]) == 1
            busy = change("delete_topic", 400, topic=topic, confirm_name=topic)
            assert "are reading this topic" in _msg(busy)
        finally:
            reader.close()
        deadline = time.time() + 30
        while change("delete_topic_preview", topic=topic)["active_groups"]:
            assert time.time() < deadline, "group stayed active"
            time.sleep(1)
        assert "Type the topic name" in _msg(
            change("delete_topic", 400, topic=topic, confirm_name=topic + "x")
        )
        change("delete_topic", topic=topic, confirm_name=topic)
        deadline = time.time() + 15
        while topic in AdminClient(_conf(name)).list_topics(timeout=10).topics:
            assert time.time() < deadline, "topic not deleted"
            time.sleep(0.5)

        internal = "_schemas" if name == "redpanda" else "__consumer_offsets"
        for op, params in (
            ("delete_topic", {"confirm_name": internal}),
            ("set_topic_config", {"configs": {"retention.ms": "1000"}, "confirm_data_loss": True}),
            ("add_partitions", {"total": 999}),
        ):
            assert "internal topics" in _msg(change(op, 400, topic=internal, **params))

    events = {(e.action, e.outcome) for e in _events(engine, ep)}
    assert ("kafka.create_topic", "success") in events
    assert ("kafka.set_topic_config", "failure") in events  # the unconfirmed reduction
    assert ("kafka.delete_topic", "success") in events
    assert not any("preview" in a for a, _ in events)
    deleted = next(
        e
        for e in _events(engine, ep)
        if e.action == "kafka.delete_topic" and e.outcome == "success"
    )
    assert deleted.before and deleted.before["messages"] == 8
    assert TPW not in str([(e.detail, e.before) for e in _events(engine, ep)])


def test_offsets(engine: Any, worker: None) -> None:  # noqa: F811
    name = "kafka"
    topic, group = _uniq("dc7b-o"), _uniq("dc7b-og")
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b, name, allow=True)
        change = _changer(b, ep)
        change("create_topic", topic=topic, partitions=2, replication_factor=1)
        p = Producer(_conf(name))
        for i in range(20):
            p.produce(topic, value=f"m{i}", partition=i % 2)
        p.flush(15)
        c = Consumer(_conf(name) | {"group.id": group, "enable.auto.commit": False})
        for attempt in range(30):
            try:
                c.commit(
                    offsets=[TopicPartition(topic, n, 3) for n in range(2)], asynchronous=False
                )
                break
            except KafkaException:
                if attempt == 29:
                    raise
                time.sleep(0.5)
        c.close()

        prev = change("reset_offsets_preview", topic=topic, group=group, to="earliest")
        assert [(r["partition"], r["current"], r["new"]) for r in prev["offsets"]] == [
            (0, 3, 0),
            (1, 3, 0),
        ]
        change("reset_offsets", topic=topic, group=group, to="latest", partitions=[1])
        change("reset_offsets", topic=topic, group=group, to="offset", offset=5, partitions=[0])
        change("reset_offsets", 400, topic=topic, group=group, to="offset")  # needs offset
        change("reset_offsets", 400, topic=topic, group=group, to="earliest", partitions=[7])
        check = Consumer(_conf(name) | {"group.id": group})
        committed = check.committed([TopicPartition(topic, n) for n in range(2)], timeout=10)
        check.close()
        assert [tp.offset for tp in committed] == [5, 10]

        reader = _Reader(name, topic, group)
        try:
            active = change("reset_offsets", 400, topic=topic, group=group, to="earliest")
            assert "active member" in _msg(active)
        finally:
            reader.close()
    events = [e for e in _events(engine, ep) if e.action == "kafka.reset_offsets"]
    ok = [e for e in events if e.outcome == "success"]
    assert len(ok) == 2 and {"1": 3} in [e.before for e in ok]


def test_acls(engine: Any, worker: None) -> None:  # noqa: F811
    name = "kafka-sasl"
    _, email = make(engine, "admin")
    acl = {
        "principal": "User:dc_app",
        "resource_type": "TOPIC",
        "resource_name": "dc7b.",
        "pattern_type": "PREFIXED",
        "operation": "READ",
    }
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b, name)
        change = _changer(b, ep)
        change("create_acl", **acl)
        rows = _ok(b.get(f"/api/endpoints/{ep['id']}/kafka/acls"))["rows"]
        assert any(r["principal"] == "User:dc_app" and r["pattern"] == "PREFIXED" for r in rows)
        change("create_acl", 400, **(acl | {"operation": "ALL"}))
        change("create_acl", 400, **(acl | {"resource_type": "CLUSTER"}))
        change("create_acl", 400, **(acl | {"resource_name": "*"}))
        change("create_acl", 400, **(acl | {"principal": "User:*"}))
        assert "logins it connects with" in _msg(
            change("create_acl", 400, **(acl | {"principal": "User:probe"}))
        )
        change("delete_acl", **acl)
        assert "No such ACL" in _msg(change("delete_acl", 400, **acl))
        assert not any(
            r["principal"] == "User:dc_app"
            for r in _ok(b.get(f"/api/endpoints/{ep['id']}/kafka/acls"))["rows"]
        )
    events = {(e.action, e.outcome) for e in _events(engine, ep)}
    assert ("kafka.create_acl", "success") in events and ("kafka.delete_acl", "success") in events


def test_blocked(engine: Any, worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    _, editor = make(engine, "editor")
    with Browser() as b:
        signed_in(b, email)
        # Allowing changes without a login: Kafka/Redpanda only, never with logins set.
        env = _env(b)
        pg = _cluster(b, env["id"])["id"]
        assert (
            b.post(
                f"/api/clusters/{pg}/endpoints",
                {"name": "x", "host": "db.example", "port": 5432, "changes_allowed": True},
            ).status_code
            == 400
        )
        sasl = _ep(b, "kafka-sasl", manage=False)
        res = b.patch(f"/api/endpoints/{sasl['id']}", {"changes_allowed": True})
        assert res.status_code == 400 and "management login" in res.text
        assert "hasn't allowed changes" in _msg(
            _changer(b, sasl)(
                "create_topic", 400, topic="dc7b.x", partitions=1, replication_factor=1
            )
        )

        plain = _ep(b, "kafka")
        change = _changer(b, plain)
        assert "hasn't allowed changes" in _msg(
            change("create_topic", 400, topic="dc7b.x", partitions=1, replication_factor=1)
        )
        assert _ok(b.patch(f"/api/endpoints/{plain['id']}", {"changes_allowed": True}))
        with Session(engine) as s:
            ev = s.execute(
                select(AuditEvent).where(
                    AuditEvent.target == f"endpoint:{plain['id']}",
                    AuditEvent.action == "endpoint.update",
                )
            ).scalar_one()
            assert ev.before == {"changes_allowed": False}

        prod = _ep(b, "kafka", production=True, allow=True)
        listed = next(e for e in _ok(b.get("/api/kafka/endpoints")) if e["id"] == prod["id"])
        assert listed["changes_blocked"] is None
        pchange = _changer(b, prod)
        assert "needs approval" in _msg(
            pchange("create_topic", 409, topic="dc7b.x", partitions=1, replication_factor=1)
        )
        # Previews change nothing and still work on production.
        assert pchange("delete_topic_preview", 400, topic="dc7b.none")["error"]
    with Browser() as b:
        signed_in(b, editor)  # editors don't get Kafka changes
        assert _changer(b, plain)(
            "create_topic", 403, topic="dc7b.x", partitions=1, replication_factor=1
        )


def test_units() -> None:
    v = kafka_admin.validate
    assert v("create_topic", {"topic": "a", "partitions": 1, "replication_factor": 1})
    for op, params in (
        ("create_topic", {"topic": "a b", "partitions": 1, "replication_factor": 1}),
        ("create_topic", {"topic": "..", "partitions": 1, "replication_factor": 1}),
        ("create_topic", {"topic": "a", "partitions": 0, "replication_factor": 1}),
        ("set_topic_config", {"topic": "a", "configs": {}}),
        ("set_topic_config", {"topic": "a", "configs": {"segment.ms": "10"}}),
        ("set_topic_config", {"topic": "a", "configs": {"cleanup.policy": "never"}}),
        ("set_topic_config", {"topic": "a", "configs": {"sasl.jaas.config": None}}),
        ("reset_offsets", {"topic": "a", "group": "g", "to": "timestamp"}),
        (
            "create_acl",
            {
                "principal": "User:a",
                "resource_type": "TOPIC",
                "resource_name": "t",
                "operation": "ALTER",
            },
        ),
        (
            "create_acl",
            {
                "principal": "Group:a",
                "resource_type": "TOPIC",
                "resource_name": "t",
                "operation": "READ",
            },
        ),
        ("nope", {}),
    ):
        with pytest.raises(ProbeError):
            v(op, params)
    # KI-146: no ACLs on internal topics, no near-wildcard prefixes.
    acl = {"principal": "User:a", "resource_type": "TOPIC", "operation": "READ"}
    with pytest.raises(ProbeError, match="internal topics"):
        v("create_acl", {**acl, "resource_name": "__consumer_offsets"})
    with pytest.raises(ProbeError, match="at least 3 characters"):
        v("create_acl", {**acl, "resource_name": "a", "pattern_type": "PREFIXED"})
    assert v("create_acl", {**acl, "resource_name": "app.", "pattern_type": "PREFIXED"})
    assert v("create_acl", {**acl, "resource_name": "a"})  # a literal short name is fine
    assert kafka_admin.check_config("cleanup.policy", "delete, compact") == "compact,delete"
    lose = kafka_admin.loses_data
    assert lose("retention.ms", "-1", "1000", False)
    assert not lose("retention.ms", "1000", "-1", False)
    assert lose("retention.bytes", "1000", "999", False)
    assert lose("cleanup.policy", "compact", "compact,delete", False)
    assert not lose("cleanup.policy", "delete", "compact,delete", False)
    assert lose("retention.ms", "1000", None, False)  # reset to an unknown default
    assert not lose("retention.ms", "604800000", None, True)
    assert not lose("compression.type", "gzip", None, False)
    assert set(kafka_admin.NEEDS_MANAGE_LOGIN).isdisjoint(kafka_admin.ALLOWED_ON_PRODUCTION)
    assert kafka_admin.PERMISSION["create_acl"] == "kafka.acl.manage"
    assert kafka_admin.PERMISSION["reset_offsets"] == "kafka.group.manage"


def _login(name: str, user: str, password: str, ok: bool = True) -> None:
    """Logs in to kafka-sasl as `user`; new or changed SCRAM credentials take a moment."""
    conf = _conf(name) | {"sasl.username": user, "sasl.password": password}
    for _ in range(10):
        try:
            AdminClient(conf).list_topics(timeout=5)
            worked = True
        except KafkaException:
            worked = False
        if worked == ok:
            return
        time.sleep(1)
    raise AssertionError(f"login as {user} {'failed' if ok else 'still works'}")


def test_users_kafka(engine: Any, worker: None) -> None:  # noqa: F811
    """19b, D-143: SCRAM users on Apache Kafka (AlterUserScramCredentials)."""
    name = "kafka-sasl"
    _, email = make(engine, "admin")
    user = f"dc19b_{uuid.uuid4().hex[:6]}"
    access = {
        "role": "consumer", "topic": "dc19b.", "topic_pattern": "PREFIXED", "group": "dc19b-",
    }  # fmt: skip
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b, name)
        change = _changer(b, ep)
        users = lambda: _ok(b.get(f"/api/endpoints/{ep['id']}/kafka/users"))  # noqa: E731

        # Kafka hides super.users: nothing changes until an Admin lists them.
        listed = users()
        assert next(r for r in listed["rows"] if r["name"] == "probe")["protected"]
        assert "list them" in _msg(change("create_user", 400, name=user))
        res = b.patch(f"/api/endpoints/{ep['id']}", {"superusers": ["User:probe", "ANONYMOUS"]})
        assert res.status_code == 200, res.text
        assert "superuser" in _msg(change("create_user", 400, name="ANONYMOUS"))
        assert "own login" in _msg(change("rotate_user_password", 400, name="probe"))

        made = change("create_user", name=user, access=access)
        first = made["password"]
        _login(name, user, first)
        row = next(r for r in users()["rows"] if r["name"] == user)
        assert row["login"] and row["mechanisms"] == ["SCRAM-SHA-256"] and row["protected"] is None
        assert {(a["resource_type"], a["operation"]) for a in row["acls"]} == {
            ("TOPIC", "READ"), ("TOPIC", "DESCRIBE"), ("GROUP", "READ"),
        }  # fmt: skip
        assert "already exists" in _msg(change("create_user", 400, name=user))
        change("grant_user_access", name=user, access={"role": "producer", "topic": "dc19b.out"})

        second = change("rotate_user_password", name=user)["password"]
        assert second != first
        _login(name, user, second)
        _login(name, user, first, ok=False)

        assert "name to confirm" in _msg(change("delete_user", 400, name=user, confirm="x"))
        assert "5 ACL" in change("delete_user", name=user, confirm=user)["message"]
        _login(name, user, second, ok=False)
        assert all(r["name"] != user for r in users()["rows"])
        assert "not found" in _msg(change("delete_user", 400, name=user, confirm=user))

        # Backstop: a superuser the Admin forgot to list is caught and removed again.
        res = b.patch(f"/api/endpoints/{ep['id']}", {"superusers": []})
        assert res.status_code == 200, res.text
        assert "cluster-wide" in _msg(change("create_user", 400, name="ANONYMOUS"))
        assert all(r["name"] != "ANONYMOUS" for r in users()["rows"])
        # ...and an unlisted superuser that already has a login never gets a password shown.
        a = AdminClient(_conf(name))
        info = ScramCredentialInfo(ScramMechanism.SCRAM_SHA_256, 4096)
        up = UserScramCredentialUpsertion("ANONYMOUS", info, b"x" * 16)
        for f in a.alter_user_scram_credentials([up]).values():
            f.result(15)
        try:
            res = change("rotate_user_password", 400, name="ANONYMOUS")
            assert "won't show" in _msg(res) and "password" not in res
        finally:
            gone = UserScramCredentialDeletion("ANONYMOUS", ScramMechanism.SCRAM_SHA_256)
            for f in a.alter_user_scram_credentials([gone]).values():
                f.result(15)
    events = _events(engine, ep)
    dumped = json.dumps([[e.detail, e.before] for e in events], default=str)
    assert first not in dumped and second not in dumped
    deleted = next(e for e in events if e.action == "kafka.delete_user" and e.outcome == "success")
    assert len(deleted.before["acls"]) == 5
    assert ("kafka.rotate_user_password", "success") in {(e.action, e.outcome) for e in events}


def test_users_redpanda(engine: Any, worker: None) -> None:  # noqa: F811
    """19b, D-143: Redpanda users through its admin API (it doesn't support KIP-554)."""
    _, email = make(engine, "admin")
    user = f"dc19b_{uuid.uuid4().hex[:6]}"
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b, "redpanda", allow=True)
        change = _changer(b, ep)
        assert "admin API port" in _msg(change("create_user", 400, name=user))
        res = b.patch(f"/api/endpoints/{ep['id']}", {"admin_port": 9644})
        assert res.status_code == 200, res.text
        assert change("create_user", name=user, access={"role": "producer", "topic": "dc19b.rp"})[
            "password"
        ]
        rows = _ok(b.get(f"/api/endpoints/{ep['id']}/kafka/users"))["rows"]
        row = next(r for r in rows if r["name"] == user)
        assert row["login"] and len(row["acls"]) == 2
        assert change("rotate_user_password", name=user)["password"]
        change("delete_user", name=user, confirm=user)
        rows = _ok(b.get(f"/api/endpoints/{ep['id']}/kafka/users"))["rows"]
        assert all(r["name"] != user for r in rows)
