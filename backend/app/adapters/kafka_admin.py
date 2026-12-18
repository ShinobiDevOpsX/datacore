"""Kafka / Redpanda changes (Phase 7b): topics, topic settings and retention, partitions,
topic deletion, consumer-group offset resets, ACLs.

Safety rules, enforced here regardless of who asks (D-067):
- Internal topics (names starting with `_`) are never changed or deleted.
- Topic settings come from a fixed list with checked values. A change that can delete
  data (shorter `retention.ms`/`retention.bytes`, newly enabling `delete` cleanup, or a
  reset to an unknown default) needs `confirm_data_loss`, after a preview.
- Partitions only grow. Deleting a topic needs its name typed again and is refused while
  any consumer group has active members on it.
- Offsets are reset only for groups with no active members, after a preview.
- ACLs only for topics and consumer groups, from a fixed operation list: never cluster
  ACLs, `All`, or wildcard names, and never on the principals DataCore connects as.
- SCRAM users (19b, D-143): DataCore generates the password and shows it once. Creating
  never overwrites an existing user; DataCore's own logins and superusers are never
  rotated, deleted or (for superuser names) created. Deleting needs the name typed again
  and also removes the user's ACLs. Kafka uses AlterUserScramCredentials (KIP-554);
  Redpanda, which doesn't support it, its admin API on the endpoint's admin port.
- The broker addresses the cluster advertises are checked first (`kafka_catalog.connect`)."""

from __future__ import annotations

import dataclasses
import re
import secrets
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.kafka_catalog import (
    GROUP_PATTERN,
    MECHANISMS,
    NO_ADMIN_PORT,
    TOPIC_PATTERN,
    AdminApiError,
    Conn,
    _acls,
    _admin_refused,
    admin_request,
    connect,
    group_offsets,
    kadmin,
    protected_user,
    scram_users,
    superusers,
    watermarks,
)

MAX_PARTITIONS = 1000
GROUP_SCAN_MAX = 1000  # groups checked for active members before a deletion
OFFSET_SCAN_MAX = 100  # groups checked for committed offsets (informational)
CLEANUP = ("delete", "compact", "compact,delete")
COMPRESSION = ("producer", "uncompressed", "gzip", "snappy", "lz4", "zstd")
CONFIG_KEYS = (
    "retention.ms",
    "retention.bytes",
    "cleanup.policy",
    "min.insync.replicas",
    "max.message.bytes",
    "segment.ms",
    "compression.type",
)
ACL_OPERATIONS = ("READ", "WRITE", "DESCRIBE", "DESCRIBE_CONFIGS", "CREATE")
PRINCIPAL_PATTERN = r"^User:[A-Za-z0-9._@=-]{1,128}$"
HOST_PATTERN = r"^(\*|[0-9a-fA-F:.]{2,45})$"


def check_config(key: str, value: str) -> str:
    """A setting value DataCore may write, normalised; ProbeError otherwise."""
    v = value.strip()
    if key in ("retention.ms", "retention.bytes"):
        if not re.fullmatch(r"-1|\d{1,19}", v):
            raise ProbeError(f"{key} must be -1 (unlimited) or a whole number.")
    elif key == "cleanup.policy":
        v = ",".join(sorted(x.strip() for x in v.split(","))) if v else v
        if v not in CLEANUP:
            raise ProbeError("cleanup.policy must be delete, compact or compact,delete.")
    elif key == "min.insync.replicas":
        if not v.isdigit() or not 1 <= int(v) <= 10:
            raise ProbeError("min.insync.replicas must be between 1 and 10.")
    elif key == "max.message.bytes":
        if not v.isdigit() or not 1024 <= int(v) <= 100 * 1024 * 1024:
            raise ProbeError("max.message.bytes must be between 1 KiB and 100 MiB.")
    elif key == "segment.ms":
        if not v.isdigit() or int(v) < 60000:
            raise ProbeError("segment.ms must be at least 60000 (one minute).")
    elif key == "compression.type":
        if v not in COMPRESSION:
            raise ProbeError(f"compression.type must be one of: {', '.join(COMPRESSION)}.")
    else:
        raise ProbeError(f"DataCore doesn't change {key}.")
    return v


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Topic(_Params):
    topic: str = Field(max_length=249)

    @field_validator("topic")
    @classmethod
    def _name(cls, v: str) -> str:
        if not TOPIC_PATTERN.fullmatch(v) or v in (".", ".."):
            raise ValueError("invalid topic name")
        return v


class CreateTopic(_Topic):
    partitions: int = Field(ge=1, le=MAX_PARTITIONS)
    replication_factor: int = Field(ge=1, le=10)
    configs: dict[str, str] = Field(default_factory=dict, max_length=len(CONFIG_KEYS))


class TopicConfig(_Topic):
    # A value sets the setting; null returns it to the cluster default.
    configs: dict[str, str | None] = Field(min_length=1, max_length=len(CONFIG_KEYS))
    confirm_data_loss: bool = False


class AddPartitions(_Topic):
    total: int = Field(ge=2, le=MAX_PARTITIONS)


class DeleteTopic(_Topic):
    confirm_name: str = Field(default="", max_length=249)


class ResetOffsets(_Topic):
    group: str = Field(max_length=255)
    to: Literal["earliest", "latest", "timestamp", "offset"]
    timestamp_ms: int | None = Field(default=None, ge=0, le=2**53)
    offset: int | None = Field(default=None, ge=0, le=2**63 - 1)
    partitions: list[int] | None = Field(default=None, max_length=MAX_PARTITIONS)

    @field_validator("group")
    @classmethod
    def _group(cls, v: str) -> str:
        if not GROUP_PATTERN.fullmatch(v):
            raise ValueError("invalid group name")
        return v


MIN_ACL_PREFIX = 3


class Acl(_Params):
    principal: str = Field(pattern=PRINCIPAL_PATTERN)
    resource_type: Literal["TOPIC", "GROUP"]
    resource_name: str = Field(min_length=1, max_length=249, pattern=r"^[\x21-\x7e]+$")
    pattern_type: Literal["LITERAL", "PREFIXED"] = "LITERAL"
    operation: Literal[ACL_OPERATIONS]  # type: ignore[valid-type]
    permission: Literal["ALLOW", "DENY"] = "ALLOW"
    host: str = Field(default="*", pattern=HOST_PATTERN)

    @field_validator("resource_name")
    @classmethod
    def _no_wildcard(cls, v: str) -> str:
        if v == "*":
            raise ValueError("wildcard names aren't allowed")
        return v

    @model_validator(mode="after")
    def _bounded(self) -> Acl:
        """No ACLs on internal topics, and no prefix so short it works like a wildcard
        (KI-146)."""
        if self.resource_type == "TOPIC" and self.resource_name.startswith("_"):
            raise ValueError("DataCore doesn't change access to internal topics")
        if self.pattern_type == "PREFIXED" and len(self.resource_name) < MIN_ACL_PREFIX:
            raise ValueError(
                f"a prefix needs at least {MIN_ACL_PREFIX} characters; shorter ones match"
                " almost everything"
            )
        return self


USER_PATTERN = r"^[A-Za-z0-9._@=-]{1,128}$"  # the user part of PRINCIPAL_PATTERN
SCRAM_ITERATIONS = 8192
ROLES = {
    "consumer": (("TOPIC", "READ"), ("TOPIC", "DESCRIBE"), ("GROUP", "READ")),
    "producer": (("TOPIC", "WRITE"), ("TOPIC", "DESCRIBE")),
}
ROLES["both"] = ROLES["consumer"] + ROLES["producer"][:1]


class Access(_Params):
    """A simple access preset, turned into topic and consumer-group ACLs."""

    role: Literal["consumer", "producer", "both"]
    topic: str = Field(min_length=1, max_length=249)
    topic_pattern: Literal["LITERAL", "PREFIXED"] = "LITERAL"
    group: str | None = Field(default=None, min_length=1, max_length=249)
    group_pattern: Literal["LITERAL", "PREFIXED"] = "PREFIXED"

    def acls(self, user: str) -> list[Acl]:
        out = []
        for rtype, operation in ROLES[self.role]:
            name, pattern = (
                (self.topic, self.topic_pattern)
                if rtype == "TOPIC"
                else (self.group or "", self.group_pattern)
            )
            out.append(
                {
                    "principal": f"User:{user}",
                    "resource_type": rtype,
                    "resource_name": name,
                    "pattern_type": pattern,
                    "operation": operation,
                }
            )
        try:
            return [Acl.model_validate(a) for a in out]
        except ValidationError as exc:
            raise ValueError(exc.errors()[0]["msg"].removeprefix("Value error, ")) from None


class UserName(_Params):
    name: str = Field(pattern=USER_PATTERN)


class _WithAccess(UserName):
    access: Access | None = None

    @model_validator(mode="after")
    def _access(self) -> _WithAccess:
        if self.access is not None:
            if self.access.role != "producer" and not self.access.group:
                raise ValueError("a consumer needs a consumer group (or a group prefix)")
            self.access.acls(self.name)  # same rules as single ACLs
        return self


class CreateUser(_WithAccess):
    mechanism: Literal[MECHANISMS] = "SCRAM-SHA-256"  # type: ignore[valid-type]


class GrantAccess(_WithAccess):
    access: Access


class RotateUser(UserName):
    mechanism: Literal[MECHANISMS] | None = None  # type: ignore[valid-type]


class DeleteUser(UserName):
    confirm: str = Field(max_length=128)

    @model_validator(mode="after")
    def _confirmed(self) -> DeleteUser:
        if self.confirm != self.name:
            raise ValueError("type the user's name to confirm")
        return self


PARAMS: dict[str, type[_Params]] = {
    "create_topic": CreateTopic,
    "topic_config_preview": TopicConfig,
    "set_topic_config": TopicConfig,
    "add_partitions": AddPartitions,
    "delete_topic_preview": DeleteTopic,
    "delete_topic": DeleteTopic,
    "reset_offsets_preview": ResetOffsets,
    "reset_offsets": ResetOffsets,
    "create_acl": Acl,
    "delete_acl": Acl,
    "create_user": CreateUser,
    "rotate_user_password": RotateUser,
    "grant_user_access": GrantAccess,
    "delete_user": DeleteUser,
}
PERMISSION = {
    op: (
        "kafka.acl.manage"  # users are access too, like Redis ACL users (D-143)
        if op.endswith(("_acl", "_user", "_user_password", "_user_access"))
        else "kafka.group.manage"
        if op.startswith("reset_offsets")
        else "kafka.topic.manage"
    )
    for op in PARAMS
}
_PREVIEWS = frozenset({"topic_config_preview", "delete_topic_preview", "reset_offsets_preview"})
ALLOWED_ON_PRODUCTION = _PREVIEWS
NEEDS_MANAGE_LOGIN = frozenset(PERMISSION) - _PREVIEWS
UNAUDITED = _PREVIEWS  # previews change nothing
NO_MANAGE_LOGIN = (
    "This endpoint has no management login and an Admin hasn't allowed changes on it,"
    " so it is read-only."
)


def validate(op: str, params: dict[str, Any]) -> _Params:
    model = PARAMS.get(op)
    if model is None:
        raise ProbeError("Unknown change.")
    try:
        p = model.model_validate(params)
    except ValidationError as exc:
        whole = [e["msg"].removeprefix("Value error, ") for e in exc.errors() if not e["loc"]]
        if whole:
            raise ProbeError(whole[0][:1].upper() + whole[0][1:] + ".") from None
        fields = sorted({".".join(str(x) for x in e["loc"]) for e in exc.errors()})
        raise ProbeError(f"Invalid {', '.join(fields)}.") from None
    configs = getattr(p, "configs", None) or {}
    for k, v in configs.items():
        if v is not None:
            check_config(k, v)
        elif k not in CONFIG_KEYS:
            raise ProbeError(f"DataCore doesn't change {k}.")
    if isinstance(p, ResetOffsets):
        if p.to == "timestamp" and p.timestamp_ms is None:
            raise ProbeError("A timestamp reset needs timestamp_ms.")
        if p.to == "offset" and p.offset is None:
            raise ProbeError("An offset reset needs offset.")
    return p


def apply(t: Target, op: str, raw: dict[str, Any], protected: set[str]) -> dict[str, Any]:
    from confluent_kafka import KafkaException

    p = validate(op, raw)
    try:
        with connect(t) as c:
            return _apply(c, op, p, protected)
    except KafkaException as exc:
        raise ProbeError(scrub(f"Kafka refused: {_reason(exc)}", t.password)) from None


def _reason(exc: Any) -> str:
    err: Any = exc.args[0] if getattr(exc, "args", None) else None
    return str(err.str()) if err is not None and hasattr(err, "str") else str(exc)


def _guard_topic(c: Conn, topic: str, *, exists: bool = True) -> Any:
    if topic.startswith("_"):
        raise ProbeError("DataCore doesn't change internal topics.")
    tm = c.md.topics.get(topic)
    if exists and tm is None:
        raise ProbeError("Topic not found.")
    return tm


def _wait_all(c: Conn, futures: dict[Any, Any]) -> None:
    for f in futures.values():
        c.wait(f)


def _apply(c: Conn, op: str, p: _Params, protected: set[str]) -> dict[str, Any]:
    if isinstance(p, CreateTopic):
        return _create_topic(c, p)
    if isinstance(p, TopicConfig):
        return _topic_config(c, op, p)
    if isinstance(p, AddPartitions):
        tm = _guard_topic(c, p.topic)
        current = len(tm.partitions)
        if p.total <= current:
            raise ProbeError(f"The topic already has {current} partitions; partitions only grow.")
        _wait_all(c, c.admin.create_partitions([kadmin().NewPartitions(p.topic, p.total)]))
        return {
            "message": f"{p.topic} now has {p.total} partitions.",
            "before": {"partitions": current},
        }
    if isinstance(p, DeleteTopic):
        return _delete_topic(c, op, p)
    if isinstance(p, ResetOffsets):
        return _reset_offsets(c, op, p)
    if isinstance(p, Acl):
        return _acl(c, op, p, protected)
    if isinstance(p, UserName):
        return _user(c, p, protected)
    raise ProbeError("Unknown change.")


def _create_topic(c: Conn, p: CreateTopic) -> dict[str, Any]:
    _guard_topic(c, p.topic, exists=False)
    if p.topic in c.md.topics:
        raise ProbeError("That topic already exists.")
    brokers = len(c.md.brokers)
    if p.replication_factor > brokers:
        raise ProbeError(f"The replication factor can't exceed the {brokers} broker(s).")
    configs = {k: check_config(k, v) for k, v in p.configs.items()}
    if int(configs.get("min.insync.replicas", "1")) > p.replication_factor:
        raise ProbeError("min.insync.replicas can't exceed the replication factor.")
    topic = kadmin().NewTopic(
        p.topic,
        num_partitions=p.partitions,
        replication_factor=p.replication_factor,
        config=configs,
    )
    _wait_all(c, c.admin.create_topics([topic], operation_timeout=c.t.timeout * 3))
    return {"message": f"Topic {p.topic} created."}


def _current_configs(c: Conn, topic: str) -> dict[str, Any]:
    ka = kadmin()
    res = ka.ConfigResource(ka.ResourceType.TOPIC, topic)
    return dict(c.wait(c.admin.describe_configs([res])[res]))


def _as_limit(v: str | None) -> float | None:
    if v is None:
        return None
    return float("inf") if v.strip() == "-1" else float(v)


def loses_data(key: str, current: str | None, new: str | None, current_default: bool) -> bool:
    """Whether changing `key` from `current` to `new` can delete data. `new` None is a
    reset to the cluster default, whose value is unknown here unless already default."""
    if new is None:
        return not current_default and key in ("retention.ms", "retention.bytes", "cleanup.policy")
    if key in ("retention.ms", "retention.bytes"):
        cur = _as_limit(current)
        return cur is None or (_as_limit(new) or 0) < cur
    if key == "cleanup.policy":
        return "delete" in new.split(",") and "delete" not in (current or "").split(",")
    return False


def _topic_config(c: Conn, op: str, p: TopicConfig) -> dict[str, Any]:
    _guard_topic(c, p.topic)
    entries = _current_configs(c, p.topic)
    changes = []
    loses = False
    for k, v in p.configs.items():
        e = entries.get(k)
        cur = e.value if e is not None else None
        new = check_config(k, v) if v is not None else None
        lose = loses_data(k, cur, new, bool(e.is_default) if e is not None else True)
        loses = loses or lose
        changes.append({"name": k, "current": cur, "new": new, "deletes_data": lose})
    plan = {"changes": changes, "deletes_data": loses}
    if op == "topic_config_preview":
        return {"message": "Preview only: nothing was changed.", **plan}
    if loses and not p.confirm_data_loss:
        raise ProbeError("This change can delete data. Confirm the data loss to apply it.")
    ka = kadmin()
    ops = ka.AlterConfigOpType
    res = ka.ConfigResource(
        ka.ResourceType.TOPIC,
        p.topic,
        incremental_configs=[
            ka.ConfigEntry(
                ch["name"],
                ch["new"],
                incremental_operation=ops.SET if ch["new"] is not None else ops.DELETE,
            )
            for ch in changes
        ],
    )
    _wait_all(c, c.admin.incremental_alter_configs([res]))
    return {
        "message": f"Settings of {p.topic} changed.",
        "before": {ch["name"]: ch["current"] for ch in changes},
        **plan,
    }


def _groups_on_topic(c: Conn, topic: str) -> dict[str, Any]:
    """Consumer groups with active members assigned to `topic`, and (for a bounded number
    of groups) groups with committed offsets on it."""
    listed = c.wait(c.admin.list_consumer_groups()).valid
    ids = sorted(g.group_id for g in listed)
    if len(ids) > GROUP_SCAN_MAX:
        raise ProbeError(
            f"There are more than {GROUP_SCAN_MAX} consumer groups; DataCore can't check that"
            " none is using this topic."
        )
    active: list[str] = []
    for i in range(0, len(ids), 100):
        for gid, fut in c.admin.describe_consumer_groups(ids[i : i + 100]).items():
            desc = c.wait(fut)
            for m in desc.members:
                tps = m.assignment.topic_partitions if m.assignment else []
                if any(tp.topic == topic for tp in tps):
                    active.append(gid)
                    break
    committed: list[str] | None = None
    if len(ids) <= OFFSET_SCAN_MAX:
        committed = [gid for gid in ids if any(tp.topic == topic for tp in group_offsets(c, gid))]
    return {"active": sorted(set(active)), "committed": committed}


def _delete_topic(c: Conn, op: str, p: DeleteTopic) -> dict[str, Any]:
    tm = _guard_topic(c, p.topic)
    marks = watermarks(c, [(p.topic, n) for n in tm.partitions])
    messages = sum(hi - lo for lo, hi in marks.values() if lo is not None and hi is not None)
    groups = _groups_on_topic(c, p.topic)
    plan = {
        "partitions": len(tm.partitions),
        "messages": messages,
        "active_groups": groups["active"],
        "groups_with_offsets": groups["committed"],
        "can_delete": not groups["active"],
    }
    if op == "delete_topic_preview":
        return {"message": "Preview only: nothing was deleted.", **plan}
    if groups["active"]:
        raise ProbeError(
            f"Consumer group(s) {', '.join(groups['active'])} are reading this topic."
            " Stop them before deleting it."
        )
    if p.confirm_name != p.topic:
        raise ProbeError("Type the topic name to confirm the deletion.")
    _wait_all(c, c.admin.delete_topics([p.topic], operation_timeout=c.t.timeout * 3))
    return {"message": f"Topic {p.topic} deleted.", "before": plan}


def _reset_offsets(c: Conn, op: str, p: ResetOffsets) -> dict[str, Any]:
    from confluent_kafka import ConsumerGroupTopicPartitions, TopicPartition

    tm = _guard_topic(c, p.topic)
    desc = c.wait(c.admin.describe_consumer_groups([p.group])[p.group])
    if desc.members:
        raise ProbeError(
            f"{p.group} has {len(desc.members)} active member(s). Stop its consumers first."
        )
    parts = sorted(tm.partitions) if p.partitions is None else sorted(set(p.partitions))
    if not set(parts) <= set(tm.partitions):
        raise ProbeError("Some of those partitions don't exist.")
    marks = watermarks(c, [(p.topic, n) for n in parts])
    current = {tp.partition: tp.offset for tp in group_offsets(c, p.group) if tp.topic == p.topic}
    stamped: dict[int, int] = {}
    if p.to == "timestamp":
        spec = kadmin().OffsetSpec.for_timestamp(p.timestamp_ms)
        req = {TopicPartition(p.topic, n): spec for n in parts}
        for tp, fut in c.admin.list_offsets(req).items():
            stamped[tp.partition] = c.wait(fut).offset
    rows: list[dict[str, Any]] = []
    for n in parts:
        lo, hi = marks.get((p.topic, n), (None, None))
        if lo is None or hi is None:
            raise ProbeError(f"Partition {n} is offline.")
        if p.to == "earliest":
            new = lo
        elif p.to == "latest":
            new = hi
        elif p.to == "timestamp":
            new = stamped[n] if stamped.get(n, -1) >= 0 else hi  # nothing newer: the end
        else:
            new = min(max(int(p.offset or 0), lo), hi)
        cur = current.get(n)
        rows.append(
            {
                "partition": n,
                "current": cur if cur is not None and cur >= 0 else None,
                "new": new,
                "earliest_offset": lo,
                "latest_offset": hi,
            }
        )
    plan = {"group": p.group, "topic": p.topic, "offsets": rows}
    if op == "reset_offsets_preview":
        return {"message": "Preview only: nothing was changed.", **plan}
    tps = [TopicPartition(p.topic, int(r["partition"]), int(r["new"])) for r in rows]
    _wait_all(c, c.admin.alter_consumer_group_offsets([ConsumerGroupTopicPartitions(p.group, tps)]))
    return {
        "message": f"Offsets of {p.group} on {p.topic} reset ({p.to}).",
        "before": {str(r["partition"]): r["current"] for r in rows},
        **plan,
    }


def _binding(p: Acl, *, filter_: bool = False) -> Any:
    ka = kadmin()
    cls = ka.AclBindingFilter if filter_ else ka.AclBinding
    return cls(
        getattr(ka.ResourceType, p.resource_type),
        p.resource_name,
        getattr(ka.ResourcePatternType, p.pattern_type),
        p.principal,
        p.host,
        getattr(ka.AclOperation, p.operation),
        getattr(ka.AclPermissionType, p.permission),
    )


def _acl(c: Conn, op: str, p: Acl, protected: set[str]) -> dict[str, Any]:
    if p.principal in {f"User:{u}" for u in protected if u}:
        raise ProbeError("DataCore doesn't change ACLs for the logins it connects with.")
    shown = (
        f"{p.permission} {p.principal} {p.operation} on {p.resource_type.lower()}"
        f" {p.resource_name}{'*' if p.pattern_type == 'PREFIXED' else ''}"
    )
    if op == "create_acl":
        _wait_all(c, c.admin.create_acls([_binding(p)]))
        return {"message": f"ACL added: {shown}."}
    deleted = 0
    for fut in c.admin.delete_acls([_binding(p, filter_=True)]).values():
        deleted += len(c.wait(fut) or [])
    if not deleted:
        raise ProbeError("No such ACL.")
    return {"message": f"ACL removed: {shown}."}


# ------------------------------------------------------------------ SCRAM users (19b)


def _scram(c: Conn, user: str, mechanism: str, password: str | None) -> None:
    """Upsert (password) or delete (None) one SCRAM credential."""
    ka = kadmin()
    mech = getattr(ka.ScramMechanism, mechanism.replace("-", "_"))
    change = (
        ka.UserScramCredentialUpsertion(
            user, ka.ScramCredentialInfo(mech, SCRAM_ITERATIONS), password.encode()
        )
        if password is not None
        else ka.UserScramCredentialDeletion(user, mech)
    )
    _wait_all(c, c.admin.alter_user_scram_credentials([change]))


def _redpanda(c: Conn, method: str, path: str, body: dict[str, Any] | None, doing: str) -> None:
    try:
        admin_request(c.t, method, path, body)
    except AdminApiError as e:
        raise _admin_refused(e, doing) from None


def _grant(c: Conn, name: str, access: Access, protected: set[str]) -> list[str]:
    shown = []
    for a in access.acls(name):
        _acl(c, "create_acl", a, protected)
        shown.append(
            f"{a.operation} {a.resource_type.lower()} {a.resource_name}"
            f"{'*' if a.pattern_type == 'PREFIXED' else ''}"
        )
    return shown


def _drop_acls(c: Conn, name: str) -> list[dict[str, Any]]:
    """Removes every ACL of User:name; returns what was there. Nothing without an authorizer."""
    listed = _acls(c, {})
    if not listed["enabled"]:
        return []
    ka = kadmin()
    f = ka.AclBindingFilter(
        ka.ResourceType.ANY, None, ka.ResourcePatternType.ANY, f"User:{name}", None,
        ka.AclOperation.ANY, ka.AclPermissionType.ANY,
    )  # fmt: skip
    for fut in c.admin.delete_acls([f]).values():
        c.wait(fut)
    return [r for r in listed["rows"] if r["principal"] == f"User:{name}"]


SUPERUSERS_UNKNOWN = (
    "DataCore can't tell which users are superusers on this cluster (Apache Kafka doesn't"
    " report super.users). An Admin must list them in this endpoint's settings first;"
    " an empty list means there are none."
)
CLUSTER_WIDE = {"ALL", "ALTER", "ALTER_CONFIGS", "CLUSTER_ACTION", "CREATE"}


def _remove_login(c: Conn, name: str, mechanisms: list[str]) -> None:
    if c.t.engine == "redpanda":
        _redpanda(c, "DELETE", f"/v1/security/users/{name}", None, "delete users")
    else:
        for mech in mechanisms:
            _scram(c, name, mech, None)


def _cluster_wide(t: Target, name: str, password: str) -> str | None:
    """Backstop for a superuser DataCore doesn't know of: logs in as the new user and
    returns the cluster-wide operations it may run (None when it has none). Skipped when
    the endpoint doesn't use SASL (no login to check). A login that fails counts as
    cluster-wide, so the new user is removed rather than trusted."""
    from confluent_kafka import KafkaException

    if not t.username:
        return None
    as_user = dataclasses.replace(t, username=name, password=password)
    for attempt in range(6):  # new SCRAM credentials take a moment to reach the broker
        try:
            with connect(as_user) as c:
                d = c.wait(c.admin.describe_cluster(include_authorized_operations=True))
            # Kafka reports none to users that may not even describe the cluster;
            # a superuser always gets the full list.
            ops = d.authorized_operations or []
            wide = sorted({str(getattr(o, "name", o)) for o in ops} & CLUSTER_WIDE)
            return ", ".join(wide) or None
        except (KafkaException, ProbeError):
            if attempt == 5:
                return "couldn't be checked"
            time.sleep(1)
    return "couldn't be checked"


def _user(c: Conn, p: UserName, protected: set[str]) -> dict[str, Any]:
    redpanda = c.t.engine == "redpanda"
    if redpanda and not c.t.admin_port:
        raise ProbeError(NO_ADMIN_PORT)
    users = scram_users(c)
    supers = superusers(c)
    if supers is None:
        raise ProbeError(SUPERUSERS_UNKNOWN)
    reason = protected_user(p.name, protected, supers)
    if reason:
        raise ProbeError(f"DataCore doesn't change {p.name}: it is {reason}.")
    exists = p.name in users
    path = f"/v1/security/users/{p.name}"

    if isinstance(p, CreateUser):
        if exists:
            raise ProbeError(f"User {p.name} already exists; use New password to change it.")
        password = secrets.token_urlsafe(24)
        if redpanda:
            body = {"username": p.name, "password": password, "algorithm": p.mechanism}
            _redpanda(c, "POST", "/v1/security/users", body, "create users")
        else:
            _scram(c, p.name, p.mechanism, password)
        wide = _cluster_wide(c.t, p.name, password)
        if wide:
            _remove_login(c, p.name, [p.mechanism])
            raise ProbeError(
                f"{p.name} would have cluster-wide rights ({wide}), so DataCore removed it"
                " again. Is it a superuser? Pick another name."
            )
        granted = _grant(c, p.name, p.access, protected) if p.access else []
        return {
            "message": f"User {p.name} created"
            + (f" with {', '.join(granted)}." if granted else " with no access yet."),
            "password": password,
        }
    if not exists:
        raise ProbeError(f"User {p.name} not found.")
    if isinstance(p, GrantAccess):
        granted = _grant(c, p.name, p.access, protected)
        return {"message": f"{p.name} can now: {', '.join(granted)}."}
    if isinstance(p, RotateUser):
        password = secrets.token_urlsafe(24)
        if redpanda:
            body = {
                "username": p.name, "password": password,
                "algorithm": p.mechanism or "SCRAM-SHA-256",
            }  # fmt: skip
            _redpanda(c, "PUT", path, body, "change passwords")
        else:
            for mech in users[p.name] or [p.mechanism or "SCRAM-SHA-256"]:
                _scram(c, p.name, mech, password)
        wide = _cluster_wide(c.t, p.name, password)
        if wide:  # a superuser nobody listed: its old password is gone, but nobody gets the new one
            raise ProbeError(
                f"{p.name} has cluster-wide rights ({wide}). Its password was changed, but"
                " DataCore won't show the new one: a cluster administrator must set it. Add"
                f" {p.name} to this endpoint's superusers."
            )
        return {
            "message": f"New password set for {p.name}. Clients using the old one fail at their"
            " next login; open connections may stay up until they reconnect.",
            "password": password,
        }
    assert isinstance(p, DeleteUser)
    before: dict[str, Any] = {"mechanisms": users[p.name]}
    _remove_login(c, p.name, users[p.name])
    try:
        before["acls"] = _drop_acls(c, p.name)
    except Exception as exc:  # the login is gone; say exactly what is left
        raise ProbeError(
            f"{p.name} can no longer log in, but its ACLs weren't removed ({_reason(exc)});"
            " remove them on the ACLs tab."
        ) from None
    n = len(before["acls"])
    return {
        "message": f"User {p.name} deleted with its {n} ACL(s). Clients logged in as it fail"
        " at their next login.",
        "before": before,
    }


def audit_detail(op: str, raw: dict[str, Any]) -> dict[str, Any]:
    """The validated request for the audit log (no secrets are ever part of it)."""
    try:
        p = validate(op, raw)
    except ProbeError:
        return {"op": op}
    return {"op": op, **{k: v for k, v in p.model_dump().items() if v is not None}}
