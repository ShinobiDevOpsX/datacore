"""Read-only Kafka / Redpanda views (Phase 7a), over the Kafka protocol (confluent-kafka)
plus, for Redpanda, its Admin API.

Kafka clients learn broker addresses from the cluster after bootstrap. Before any
operation, every advertised broker is checked against the allowlist and the request is
refused if one falls outside (D-067, KI-031). No message contents are ever read."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import ProbeError, Target, allowed_address, scrub

TOPIC_LIMIT = 2000
GROUP_LIMIT = 1000
PARTITION_LIMIT = 2000
TOPIC_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,249}$")
GROUP_PATTERN = re.compile(r"^[\x20-\x7e]{1,255}$")
# Broker settings shown on the cluster page.
BROKER_KEYS = (
    "log.retention.hours",
    "log.retention.ms",
    "log.retention.bytes",
    "log.cleanup.policy",
    "num.partitions",
    "default.replication.factor",
    "min.insync.replicas",
    "auto.create.topics.enable",
    "message.max.bytes",
    "compression.type",
    "delete.topic.enable",
)


def kadmin() -> Any:
    """confluent_kafka.admin, untyped: its re-exports aren't declared for type checkers."""
    import confluent_kafka.admin as ka

    return ka


@dataclass(frozen=True)
class Op:
    fn: Callable[..., dict[str, Any]]
    permission: str
    params: tuple[str, ...] = ()
    optional: dict[str, str] = field(default_factory=dict)


def kafka_config(t: Target) -> dict[str, Any]:
    sasl = bool(t.username)
    conf: dict[str, Any] = {
        "bootstrap.servers": f"{t.address}:{t.port}",
        "security.protocol": ("SASL_" if sasl else "") + ("SSL" if t.tls else "PLAINTEXT"),
        "socket.timeout.ms": int(t.timeout * 1000),
        "socket.connection.setup.timeout.ms": int(t.timeout * 1000),
        "client.id": "datacore",
        "log_level": 0,
    }
    if t.tls:
        conf["enable.ssl.certificate.verification"] = t.verify
    if sasl:
        conf.update(
            {
                "sasl.mechanism": t.sasl_mechanism or "PLAIN",
                "sasl.username": t.username or "",
                "sasl.password": t.password or "",
            }
        )
    return conf


@dataclass
class Conn:
    admin: Any
    md: Any
    t: Target

    def wait(self, future: Any) -> Any:
        return future.result(timeout=self.t.timeout * 3)


def check_brokers(md: Any, networks: tuple[str, ...]) -> None:
    for b in md.brokers.values():
        try:
            allowed_address(b.host, b.port, list(networks))
        except ProbeError as exc:
            raise ProbeError(
                f"Broker {b.id} advertises {b.host}:{b.port}, which isn't allowed: {exc.message}"
                " DataCore won't connect to it."
            ) from None


@contextmanager
def connect(t: Target) -> Iterator[Conn]:
    from confluent_kafka import KafkaException
    from confluent_kafka.admin import AdminClient

    try:
        admin = AdminClient(kafka_config(t))
        md = admin.list_topics(timeout=t.timeout)
    except KafkaException as exc:
        raise ProbeError(scrub(f"Kafka connection failed: {exc}", t.password)) from None
    check_brokers(md, t.allowed_networks)
    yield Conn(admin, md, t)


def _name(v: Any) -> Any:
    """Enum members by name; Nodes as their id."""
    if v is None:
        return None
    if hasattr(v, "name") and v.__class__.__module__.startswith("confluent_kafka"):
        return getattr(v, "name", str(v))
    return v


# ------------------------------------------------------------------ Redpanda Admin API


def admin_api(t: Target, path: str) -> Any:
    """GET from Redpanda's Admin API (same host, allowlisted with the endpoint)."""
    if not t.admin_port:
        return None
    scheme = "https" if t.tls else "http"
    host = t.host if t.verify else t.address
    if ":" in host:
        host = f"[{host}]"
    req = urllib.request.Request(f"{scheme}://{host}:{t.admin_port}{path}")  # noqa: S310
    if t.username and t.password:
        token = base64.b64encode(f"{t.username}:{t.password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
    import ssl

    ctx = ssl.create_default_context()
    if t.tls and not t.verify:
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    try:
        with urllib.request.urlopen(  # noqa: S310
            req, timeout=t.timeout, context=ctx if t.tls else None
        ) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError):
        return None


# ------------------------------------------------------------------ operations


def _cluster(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    ka = kadmin()
    d = c.wait(c.admin.describe_cluster())
    controller = d.controller.id if d.controller else None
    brokers = [
        {
            "id": n.id,
            "host": n.host,
            "port": n.port,
            "rack": n.rack,
            "controller": n.id == controller,
        }
        for n in sorted(d.nodes, key=lambda n: n.id)
    ]
    configs: dict[str, Any] = {}
    if controller is not None or brokers:
        bid = str(controller if controller is not None else brokers[0]["id"])
        try:
            res = ka.ConfigResource(ka.ResourceType.BROKER, bid)
            entries = c.wait(c.admin.describe_configs([res])[res])
            configs = {k: entries[k].value for k in BROKER_KEYS if k in entries}
        except Exception:
            configs = {}
    row: dict[str, Any] = {
        "cluster_id": d.cluster_id,
        "controller_id": controller,
        "brokers": brokers,
        "topics": len(c.md.topics),
        "broker_config": configs,
        "engine": c.t.engine,
        "version": None,
        "health": None,
    }
    if c.t.engine == "redpanda":
        info = admin_api(c.t, "/v1/brokers")
        if isinstance(info, list):
            versions = sorted({str(b.get("version", "")).split(" ")[0] for b in info} - {""})
            row["version"] = ", ".join(versions) or None
        health = admin_api(c.t, "/v1/cluster/health_overview")
        if isinstance(health, dict):
            row["health"] = {
                k: health.get(k)
                for k in (
                    "is_healthy",
                    "nodes_down",
                    "leaderless_count",
                    "under_replicated_count",
                    "unhealthy_reasons",
                )
                if k in health
            }
    return {"row": row}


def _is_internal(name: str) -> bool:
    return name.startswith("_")


def _topics(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    rows = []
    for name, tm in sorted(c.md.topics.items()):
        if _is_internal(name) and not p["internal"]:
            continue
        parts = list(tm.partitions.values())
        rows.append(
            {
                "name": name,
                "partitions": len(parts),
                "replication_factor": max((len(x.replicas) for x in parts), default=0),
                "under_replicated": sum(1 for x in parts if len(x.isrs) < len(x.replicas)),
                "offline": sum(1 for x in parts if x.leader < 0),
                "internal": _is_internal(name),
                "error": str(tm.error) if tm.error else None,
            }
        )
        if len(rows) >= TOPIC_LIMIT:
            break
    return {"rows": rows, "truncated": len(rows) >= TOPIC_LIMIT}


RETENTION_KEYS = ("retention.ms", "retention.bytes", "cleanup.policy")
RETENTION_LIMIT = 500


def _retention(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    """Retention settings of each non-internal topic (Phase 11a overview), batched."""
    ka = kadmin()
    names = [n for n in sorted(c.md.topics) if not _is_internal(n)][:RETENTION_LIMIT]
    resources = [ka.ConfigResource(ka.ResourceType.TOPIC, n) for n in names]
    rows = []
    futures = c.admin.describe_configs(resources) if resources else {}
    for res in resources:
        row: dict[str, Any] = {"name": res.name}
        try:
            entries = c.wait(futures[res])
            for k in RETENTION_KEYS:
                e = entries.get(k)
                row[k] = None if e is None else e.value
                row[f"{k}.default"] = None if e is None else bool(e.is_default)
        except Exception as exc:
            row["error"] = scrub(str(exc), c.t.password)
        rows.append(row)
    return {"rows": rows, "truncated": len(names) >= RETENTION_LIMIT}


def watermarks(c: Conn, tps: list[Any]) -> dict[tuple[str, int], tuple[int | None, int | None]]:
    """(earliest, latest) offset per partition."""
    from confluent_kafka import TopicPartition

    spec_cls = kadmin().OffsetSpec
    out: dict[tuple[str, int], list[int | None]] = {}
    for spec_i, spec in ((0, spec_cls.earliest()), (1, spec_cls.latest())):
        req = {TopicPartition(t, n): spec for t, n in tps}
        if not req:
            continue
        for tp, fut in c.admin.list_offsets(req).items():
            try:
                off = c.wait(fut).offset
            except Exception:
                off = None
            out.setdefault((tp.topic, tp.partition), [None, None])[spec_i] = off
    return {k: (v[0], v[1]) for k, v in out.items()}


def _topic_md(c: Conn, topic: str) -> Any:
    tm = c.md.topics.get(topic)
    if tm is None:
        raise ProbeError("Topic not found.")
    return tm


def _topic(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    ka = kadmin()
    topic = p["topic"]
    tm = _topic_md(c, topic)
    parts = sorted(tm.partitions.values(), key=lambda x: x.id)[:PARTITION_LIMIT]
    marks = watermarks(c, [(topic, x.id) for x in parts])
    rows = []
    for x in parts:
        lo, hi = marks.get((topic, x.id), (None, None))
        rows.append(
            {
                "partition": x.id,
                "leader": x.leader,
                "replicas": list(x.replicas),
                "isr": list(x.isrs),
                "under_replicated": len(x.isrs) < len(x.replicas),
                "earliest_offset": lo,
                "latest_offset": hi,
                "messages": hi - lo if lo is not None and hi is not None else None,
            }
        )
    res = ka.ConfigResource(ka.ResourceType.TOPIC, topic)
    configs = []
    try:
        entries = c.wait(c.admin.describe_configs([res])[res])
        for k, e in sorted(entries.items()):
            configs.append(
                {
                    "name": k,
                    "value": "(hidden)" if e.is_sensitive else e.value,
                    "is_default": bool(e.is_default),
                    "source": _name(e.source),
                    "read_only": bool(e.is_read_only),
                }
            )
    except Exception as exc:
        configs = [{"name": "(unavailable)", "value": scrub(str(exc), c.t.password)}]
    return {
        "row": {
            "name": topic,
            "internal": _is_internal(topic),
            "partitions": rows,
            "configs": configs,
            "truncated": len(tm.partitions) > PARTITION_LIMIT,
        }
    }


def _groups(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    res = c.wait(c.admin.list_consumer_groups())
    rows = [
        {
            "group": g.group_id,
            "state": _name(g.state),
            "type": _name(getattr(g, "type", None)),
            "simple": bool(g.is_simple_consumer_group),
        }
        for g in sorted(res.valid, key=lambda g: g.group_id)[:GROUP_LIMIT]
    ]
    return {"rows": rows, "truncated": len(res.valid) > GROUP_LIMIT}


def group_offsets(c: Conn, group: str) -> list[Any]:
    from confluent_kafka import ConsumerGroupTopicPartitions

    req = [ConsumerGroupTopicPartitions(group)]
    res = c.wait(c.admin.list_consumer_group_offsets(req)[group])
    return list(res.topic_partitions or [])  # offset < 0: nothing committed


def _group(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    group = p["group"]
    desc = c.wait(c.admin.describe_consumer_groups([group])[group])
    members = [
        {
            "member_id": m.member_id,
            "client_id": m.client_id,
            "host": m.host,
            "instance_id": m.group_instance_id,
            "assignment": [
                f"{tp.topic}[{tp.partition}]"
                for tp in (m.assignment.topic_partitions if m.assignment else [])
            ],
        }
        for m in desc.members
    ]
    committed = group_offsets(c, group)
    marks = watermarks(c, [(tp.topic, tp.partition) for tp in committed])
    offsets = []
    for tp in sorted(committed, key=lambda x: (x.topic, x.partition)):
        lo, hi = marks.get((tp.topic, tp.partition), (None, None))
        off = tp.offset if tp.offset >= 0 else None
        offsets.append(
            {
                "topic": tp.topic,
                "partition": tp.partition,
                "committed": off,
                "latest_offset": hi,
                "earliest_offset": lo,
                "lag": max(hi - off, 0) if hi is not None and off is not None else None,
            }
        )
    lags = [o["lag"] for o in offsets if o["lag"] is not None]
    return {
        "row": {
            "group": group,
            "state": _name(desc.state),
            "type": _name(getattr(desc, "type", None)),
            "assignor": desc.partition_assignor,
            "coordinator": desc.coordinator.id if desc.coordinator else None,
            "members": members,
            "offsets": offsets,
            "total_lag": sum(lags) if lags else None,
        }
    }


def _acls(c: Conn, p: dict[str, Any]) -> dict[str, Any]:
    from confluent_kafka import KafkaException

    ka = kadmin()
    f = ka.AclBindingFilter(
        ka.ResourceType.ANY,
        None,
        ka.ResourcePatternType.ANY,
        None,
        None,
        ka.AclOperation.ANY,
        ka.AclPermissionType.ANY,
    )
    try:
        bindings = c.wait(c.admin.describe_acls(f))
    except KafkaException as exc:
        msg = str(exc)
        if "SECURITY_DISABLED" in msg or "No Authorizer" in msg or "security" in msg.lower():
            return {"rows": [], "enabled": False, "truncated": False}
        if "AUTHORIZATION" in msg.upper():
            raise ProbeError("This endpoint's login may not list ACLs.") from None
        raise
    rows = [
        {
            "principal": b.principal,
            "host": b.host,
            "resource_type": _name(b.restype),
            "resource": b.name,
            "pattern": _name(b.resource_pattern_type),
            "operation": _name(b.operation),
            "permission": _name(b.permission_type),
        }
        for b in bindings[:TOPIC_LIMIT]
    ]
    return {"rows": rows, "enabled": True, "truncated": len(bindings) > TOPIC_LIMIT}


OPS: dict[str, Op] = {
    "cluster": Op(_cluster, "kafka.read"),
    "topics": Op(_topics, "kafka.read", optional={"internal": "0"}),
    "topic": Op(_topic, "kafka.read", params=("topic",)),
    "groups": Op(_groups, "kafka.read"),
    "group": Op(_group, "kafka.read", params=("group",)),
    "acls": Op(_acls, "kafka.read"),
    "retention": Op(_retention, "kafka.read"),
}


def check_params(op: Op, params: dict[str, str]) -> dict[str, Any]:
    allowed = set(op.params) | set(op.optional)
    if not set(op.params) <= set(params) or not set(params) <= allowed:
        raise ProbeError("Missing or unexpected parameters.")
    out: dict[str, Any] = {**op.optional, **params}
    if "topic" in out and not TOPIC_PATTERN.fullmatch(out["topic"]):
        raise ProbeError("Invalid topic name.")
    if "group" in out and not GROUP_PATTERN.fullmatch(out["group"]):
        raise ProbeError("Invalid consumer group name.")
    if "internal" in out:
        if out["internal"] not in ("0", "1"):
            raise ProbeError("internal must be 0 or 1.")
        out["internal"] = out["internal"] == "1"
    return out


def run(t: Target, name: str, params: dict[str, str]) -> dict[str, Any]:
    from confluent_kafka import KafkaException

    op = OPS.get(name)
    if op is None:
        raise ProbeError("Unknown operation.")
    p = check_params(op, params)
    try:
        with connect(t) as c:
            result = op.fn(c, p)
    except KafkaException as exc:
        raise ProbeError(scrub(f"Kafka request failed: {exc}", t.password)) from None
    return {**result, "engine": t.engine}
