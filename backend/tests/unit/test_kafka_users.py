"""Kafka / Redpanda SCRAM users (19b, D-143): request checks, presets, who is protected."""

import pytest

from app.adapters import kafka_admin as ka
from app.adapters.base import ProbeError
from app.adapters.kafka_catalog import protected_user
from app.modules.approvals.plans import engine_kind
from app.modules.environments import service as envs


def test_presets_become_bounded_acls() -> None:
    a = ka.Access(role="both", topic="pay.", topic_pattern="PREFIXED", group="pay-")
    acls = {(x.resource_type, x.operation, x.resource_name, x.pattern_type) for x in a.acls("u")}
    assert acls == {
        ("TOPIC", "READ", "pay.", "PREFIXED"),
        ("TOPIC", "DESCRIBE", "pay.", "PREFIXED"),
        ("TOPIC", "WRITE", "pay.", "PREFIXED"),
        ("GROUP", "READ", "pay-", "PREFIXED"),
    }
    producer = ka.Access(role="producer", topic="audit").acls("u")
    assert {x.operation for x in producer} == {"WRITE", "DESCRIBE"}
    assert all(x.principal == "User:u" for x in producer)


def test_requests_are_checked() -> None:
    v = ka.validate
    assert v("create_user", {"name": "app_1"})
    assert v("create_user", {"name": "a", "mechanism": "SCRAM-SHA-512"})
    for params, why in (
        ({"name": "a b"}, "name"),
        ({"name": "*"}, "name"),
        ({"name": "a", "mechanism": "PLAIN"}, "mechanism"),
        ({"name": "a", "access": {"role": "consumer", "topic": "t"}}, "consumer group"),
        ({"name": "a", "access": {"role": "producer", "topic": "*"}}, "wildcard"),
        ({"name": "a", "access": {"role": "producer", "topic": "_schemas"}}, "internal"),
        (
            {
                "name": "a",
                "access": {"role": "producer", "topic": "a", "topic_pattern": "PREFIXED"},
            },
            "at least 3",
        ),
    ):
        with pytest.raises(ProbeError) as exc:
            v("create_user", params)
        assert why in exc.value.message.lower() or why in exc.value.message, params
    with pytest.raises(ProbeError, match="Type the user's name"):
        v("delete_user", {"name": "app", "confirm": "ap"})
    assert v("delete_user", {"name": "app", "confirm": "app"})
    with pytest.raises(ProbeError):
        v("grant_user_access", {"name": "app"})  # access is required here


def test_permissions_kinds_and_protection() -> None:
    for op in ("create_user", "rotate_user_password", "grant_user_access", "delete_user"):
        assert ka.PERMISSION[op] == "kafka.acl.manage"
        assert op in ka.NEEDS_MANAGE_LOGIN and op not in ka.ALLOWED_ON_PRODUCTION
    assert engine_kind("kafka", "delete_user", {}) == "access_change"
    assert engine_kind("kafka", "rotate_user_password", {}) == "credential_rotation"
    assert protected_user("dc", {"dc"}, set()) == "DataCore's own login"
    assert protected_user("root", set(), {"root"}) == "a superuser"
    assert protected_user("app", {"dc"}, {"root"}) is None


def test_endpoint_superusers_field() -> None:
    clean = envs._clean_endpoint
    assert clean("kafka", {"superusers": ["User:admin", " ops ", "admin"]}) == {
        "superusers": ["admin", "ops"]
    }
    assert clean("redpanda", {"superusers": []}) == {"superusers": []}
    assert clean("kafka", {"superusers": None}) == {"superusers": None}
    for engine, value in (("postgresql", []), ("kafka", ["a b"]), ("kafka", "admin")):
        with pytest.raises(envs.Refused):
            clean(engine, {"superusers": value})


def test_user_api_missing_points_to_redpanda_switch() -> None:
    from types import SimpleNamespace

    from app.adapters import kafka_catalog

    def conn(cluster_id: str) -> object:
        return SimpleNamespace(
            wait=lambda f: f,
            admin=SimpleNamespace(describe_cluster=lambda: SimpleNamespace(cluster_id=cluster_id)),
        )

    assert "Switch to Redpanda" in kafka_catalog._no_user_api(conn("redpanda.60376e6d"))
    assert "KIP-554" in kafka_catalog._no_user_api(conn("Xk2-abc"))
