"""Read-only Redis views (Phase 6a).

Only fixed read commands run, and every one is bounded: keys come from `SCAN` (never
`KEYS`) a page at a time with a cap on calls, collections from `HSCAN`/`SSCAN`/`ZRANGE`/
`LRANGE`/`XRANGE` with counts, and strings from `GETRANGE`. Values that aren't UTF-8 text
are returned as hex (`{"hex": ...}`), and long items are cut."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import ProbeError, Target, scrub

PAGE = 500  # keys or entries per page
SCAN_COUNT = 200  # SCAN COUNT hint
SCAN_CALLS = 50  # most SCAN calls for one page: bounds the work on a sparse match
STRING_MAX = 65536  # bytes of a string value shown
ITEM_MAX = 4096  # bytes of one field/member/entry value shown
STREAM_PAGE = 100
SLOWLOG = 128
KEY_MAX = 1024
TYPES = ("string", "hash", "list", "set", "zset", "stream")


@dataclass(frozen=True)
class Op:
    fn: Callable[..., dict[str, Any]]
    permission: str
    params: tuple[str, ...] = ()  # required
    optional: dict[str, str] = field(default_factory=dict)  # name -> default
    audit_production: bool = False  # reading key contents on production is audited
    key: bool = False  # needs `key` or `key_hex`


# ------------------------------------------------------------------ connection and helpers


def make_client(t: Target, db: int = 0) -> Any:
    """A Redis client that dials the checked address; with TLS the handshake names `host`
    (SNI and certificate check), so DNS isn't consulted again (KI-029)."""
    import redis
    from redis.connection import SSLConnection

    class PinnedSSLConnection(SSLConnection):
        def _wrap_socket_with_ssl(self, sock: Any) -> Any:
            dial, self.host = self.host, t.host
            try:
                return super()._wrap_socket_with_ssl(sock)  # type: ignore[no-untyped-call]
            finally:
                self.host = dial

    options: dict[str, Any] = {
        "host": t.address,
        "port": t.port,
        "username": t.username,
        "password": t.password,
        "db": db,
        "socket_timeout": t.timeout,
        "socket_connect_timeout": t.timeout,
        "decode_responses": False,
    }
    if t.tls:
        options.update(
            connection_class=PinnedSSLConnection,
            ssl_cert_reqs="required" if t.verify else "none",
            ssl_check_hostname=t.verify,
        )
    # from_pool: closing the client also closes its pool.
    return redis.Redis.from_pool(redis.ConnectionPool(**options))


@contextmanager
def connect(t: Target, db: int = 0) -> Iterator[Any]:
    client = make_client(t, db)
    try:
        yield client
    finally:
        client.close()


def show(v: Any, limit: int = ITEM_MAX) -> Any:
    """Bytes as text when they are UTF-8, else hex; cut to `limit` bytes."""
    if isinstance(v, bytes):
        cut = v[:limit]
        try:
            return cut.decode()
        except UnicodeDecodeError as exc:
            if len(v) > limit and exc.start >= len(cut) - 3:
                # The cut split a multi-byte character: still text.
                try:
                    return cut[: exc.start].decode()
                except UnicodeDecodeError:
                    pass
            return {"hex": cut.hex()}
    if isinstance(v, (list, tuple)):
        return [show(x, limit) for x in v]
    if isinstance(v, dict):
        return {str(show(k, 256)): show(x, limit) for k, x in v.items()}
    return v


def _long(v: Any, limit: int = ITEM_MAX) -> bool:
    return isinstance(v, bytes) and len(v) > limit


def _version(info: dict[str, Any]) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(info.get("redis_version", "0")))[:3])


# ------------------------------------------------------------------ operations


def _server(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    info = c.info()
    keep = (
        "redis_version", "redis_mode", "os", "arch_bits", "uptime_in_seconds", "role",
        "connected_clients", "blocked_clients", "used_memory", "used_memory_human",
        "maxmemory", "maxmemory_human", "maxmemory_policy", "total_commands_processed",
        "instantaneous_ops_per_sec", "keyspace_hits", "keyspace_misses", "expired_keys",
        "evicted_keys", "rdb_last_save_time", "aof_enabled",
    )  # fmt: skip
    row = {k: info.get(k) for k in keep if k in info}
    row["databases"] = [
        {"db": int(k[2:]), **v} for k, v in info.items() if re.fullmatch(r"db\d+", str(k))
    ]
    row["acl_supported"] = _version(info) >= (6,)
    return {"row": row}


def _keys(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    server_type = p["type"] and _version(c.info("server")) >= (6,)
    cursor, calls, found = p["cursor"], 0, []
    while True:
        kw: dict[str, Any] = {"match": p["match"], "count": SCAN_COUNT}
        if server_type:
            kw["_type"] = p["type"]
        cursor, batch = c.scan(cursor=cursor, **kw)
        found.extend(batch)
        calls += 1
        if cursor == 0 or len(found) >= PAGE or calls >= SCAN_CALLS:
            break
    pipe = c.pipeline(transaction=False)
    for k in found:
        pipe.type(k)
        pipe.pttl(k)
    meta = pipe.execute() if found else []
    rows = []
    for i, k in enumerate(found):
        kind, pttl = meta[2 * i].decode(), meta[2 * i + 1]
        if p["type"] and kind != p["type"]:
            continue
        rows.append(
            {
                "key": show(k, KEY_MAX),
                "type": kind,
                "ttl_ms": pttl if pttl >= 0 else None,  # -1 none, -2 gone since SCAN
            }
        )
    return {"rows": rows, "cursor": str(cursor), "done": cursor == 0, "scanned_calls": calls}


_LEN = {"string": "strlen", "hash": "hlen", "list": "llen", "set": "scard", "zset": "zcard",
        "stream": "xlen"}  # fmt: skip


def _key(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    k = p["key"]
    kind = c.type(k).decode()
    if kind == "none":
        raise ProbeError("Key not found.")
    row: dict[str, Any] = {"key": show(k, KEY_MAX), "type": kind}
    pttl = c.pttl(k)
    row["ttl_ms"] = pttl if pttl >= 0 else None
    row["length"] = getattr(c, _LEN[kind])(k) if kind in _LEN else None
    try:
        row["encoding"] = show(c.object("encoding", k))
        row["memory_bytes"] = c.memory_usage(k, samples=5)
    except Exception:
        row.setdefault("encoding", None)
        row["memory_bytes"] = None
    return {"row": row}


def _scan_collection(c: Any, k: bytes, kind: str, cursor: int) -> tuple[int, list[Any]]:
    out: list[Any] = []
    calls = 0
    while True:
        if kind == "hash":
            cursor, data = c.hscan(k, cursor=cursor, count=100)
            out.extend(data.items())
        else:
            cursor, data = c.sscan(k, cursor=cursor, count=100)
            out.extend(data)
        calls += 1
        if cursor == 0 or len(out) >= PAGE or calls >= SCAN_CALLS:
            return cursor, out


def _value(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    k = p["key"]
    kind = c.type(k).decode()
    if kind == "none":
        raise ProbeError("Key not found.")
    res: dict[str, Any] = {"type": kind, "cut": False}
    if kind == "string":
        v = c.getrange(k, 0, STRING_MAX)
        res["value"] = show(v, STRING_MAX)
        res["cut"] = _long(v, STRING_MAX)
        res["length"] = c.strlen(k)
    elif kind in ("hash", "set"):
        cursor, items = _scan_collection(c, k, kind, p["cursor"])
        if kind == "hash":
            res["rows"] = [{"field": show(f, 1024), "value": show(v)} for f, v in items]
            res["cut"] = any(_long(v) for _, v in items)
        else:
            res["rows"] = [{"member": show(m)} for m in items]
            res["cut"] = any(_long(m) for m in items)
        res["cursor"], res["done"] = str(cursor), cursor == 0
    elif kind in ("list", "zset"):
        start = p["start"]
        if kind == "list":
            items = c.lrange(k, start, start + PAGE - 1)
            res["rows"] = [{"index": start + i, "value": show(v)} for i, v in enumerate(items)]
            res["cut"] = any(_long(v) for v in items)
        else:
            items = c.zrange(k, start, start + PAGE - 1, withscores=True)
            res["rows"] = [
                {"rank": start + i, "member": show(m), "score": s} for i, (m, s) in enumerate(items)
            ]
            res["cut"] = any(_long(m) for m, _ in items)
        res["start"], res["done"] = start, len(items) < PAGE
    elif kind == "stream":
        lo = f"({p['after']}" if p["after"] else "-"
        entries = c.xrange(k, min=lo, max="+", count=STREAM_PAGE)
        res["rows"] = [{"id": i.decode(), "fields": show(f)} for i, f in entries]
        res["cut"] = any(_long(v) for _, f in entries for v in f.values())
        res["done"] = len(entries) < STREAM_PAGE
        res["after"] = entries[-1][0].decode() if entries else p["after"]
        try:
            res["groups"] = [
                {
                    "name": show(g.get("name")),
                    "consumers": g.get("consumers"),
                    "pending": g.get("pending"),
                    "last_delivered_id": show(g.get("last-delivered-id")),
                    "lag": g.get("lag"),
                }
                for g in c.xinfo_groups(k)
            ]
        except Exception:
            res["groups"] = None
    else:
        raise ProbeError(f"Viewing {kind} keys isn't supported.")
    return res


def _memory(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    info = c.info("memory")
    row = {k: v for k, v in info.items() if not str(k).startswith("allocator_")}
    try:
        stats = c.memory_stats()
        row["stats"] = {str(show(k)): show(v) for k, v in stats.items() if not isinstance(v, dict)}
    except Exception:
        row["stats"] = None
    return {"row": show(row)}


_CLIENT_FIELDS = ("id", "addr", "name", "age", "idle", "db", "cmd", "user", "flags", "lib-name")


def _clients(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    clients = c.client_list()[:PAGE]
    rows = [{k: show(x.get(k)) for k in _CLIENT_FIELDS if k in x} for x in clients]
    own = c.client_id()
    for r in rows:
        r["is_datacore"] = str(r.get("id")) == str(own)
    return {"rows": rows, "truncated": len(rows) >= PAGE}


def _slowlog(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    entries = c.slowlog_get(SLOWLOG)
    rows = []
    for e in entries:
        cmd = e.get("command", b"")
        rows.append(
            {
                "id": e.get("id"),
                "start_time": e.get("start_time"),
                "duration_us": e.get("duration"),
                "command": show(cmd, 300),
                "client_address": show(e.get("client_address")),
                "client_name": show(e.get("client_name")),
            }
        )
    return {"rows": rows, "truncated": len(rows) >= SLOWLOG}


def _replication(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    rep = c.info("replication")
    per = c.info("persistence")
    replicas = [
        {"replica": k, **(v if isinstance(v, dict) else {"value": v})}
        for k, v in rep.items()
        if re.fullmatch(r"slave\d+", str(k))
    ]
    rep = {k: v for k, v in rep.items() if not re.fullmatch(r"slave\d+", str(k))}
    keep_p = (
        "loading", "rdb_changes_since_last_save", "rdb_bgsave_in_progress",
        "rdb_last_save_time", "rdb_last_bgsave_status", "rdb_last_bgsave_time_sec",
        "aof_enabled", "aof_rewrite_in_progress", "aof_last_bgrewrite_status",
        "aof_last_write_status",
    )  # fmt: skip
    return {
        "row": {
            "replication": show(rep),
            "replicas": show(replicas),
            "persistence": {k: per.get(k) for k in keep_p if k in per},
        }
    }


def _acl_users(c: Any, p: dict[str, Any]) -> dict[str, Any]:
    import redis

    from app.adapters.redis_admin import (
        _acl_view,
        access_summary,
        needs_safer_rules,
        protected_reason,
    )

    logins = {x for x in p.pop("_logins", ()) if x}
    try:
        names = c.acl_users()[:PAGE]
        rows = []
        for n in names:
            u = c.acl_getuser(n) or {}
            u.pop("passwords", None)  # hashes are never shown
            name = show(n)
            reason = protected_reason(name if isinstance(name, str) else "", u, logins)
            rows.append(
                {
                    "name": name,
                    **show(u),
                    "protected": reason,
                    "access": access_summary(_acl_view(u)),
                    # Made before KI-142: re-save its rules to remove admin commands.
                    "needs_safer_rules": reason is None and needs_safer_rules(_acl_view(u)),
                }
            )
    except redis.ResponseError as exc:
        msg = str(exc)
        if "NOPERM" in msg or "no permissions" in msg.lower():
            raise ProbeError("This endpoint's login may not list ACL users.") from None
        if "unknown command" in msg.lower():
            raise ProbeError("ACLs need Redis 6 or later.") from None
        raise
    return {"rows": rows, "truncated": len(rows) >= PAGE}


OPS: dict[str, Op] = {
    "server": Op(_server, "redis.read"),
    "keys": Op(_keys, "redis.read", optional={"db": "0", "match": "*", "type": "", "cursor": "0"}),
    "key": Op(_key, "redis.read", optional={"db": "0"}, key=True),
    "value": Op(
        _value,
        "redis.data.read",
        optional={"db": "0", "cursor": "0", "start": "0", "after": ""},
        audit_production=True,
        key=True,
    ),
    "memory": Op(_memory, "redis.read"),
    "replication": Op(_replication, "redis.read"),
    "acl_users": Op(_acl_users, "redis.read"),
    "clients": Op(_clients, "redis.monitor"),
    "slowlog": Op(_slowlog, "redis.monitor"),
}

# ------------------------------------------------------------------ parameters and running

_STREAM_ID = re.compile(r"^\d{1,20}(-\d{1,20})?$")
_HEX = re.compile(r"^(?:[0-9a-f]{2})+$")


def check_params(op: Op, params: dict[str, str]) -> dict[str, Any]:
    allowed = set(op.params) | set(op.optional) | ({"key", "key_hex"} if op.key else set())
    if not set(op.params) <= set(params) or not set(params) <= allowed:
        raise ProbeError("Missing or unexpected parameters.")
    out: dict[str, Any] = {**op.optional, **params}
    for v in out.values():
        if not isinstance(v, str) or len(v) > 2 * KEY_MAX or "\x00" in v:
            raise ProbeError("Parameters must be short text.")
    if op.key:
        if ("key" in out) == ("key_hex" in out):
            raise ProbeError("Give the key as text or as hex.")
        if "key_hex" in out:
            if not _HEX.fullmatch(out["key_hex"]) or len(out["key_hex"]) > 2 * KEY_MAX:
                raise ProbeError("key_hex must be lowercase hex.")
            out["key"] = bytes.fromhex(out.pop("key_hex"))
        else:
            if not out["key"] or len(out["key"].encode()) > KEY_MAX:
                raise ProbeError(f"Key must be 1 to {KEY_MAX} bytes.")
            out["key"] = out["key"].encode()
    for k, hi in (("db", 255), ("cursor", 2**64 - 1), ("start", 10**9)):
        if k in out:
            if not out[k].isdigit() or int(out[k]) > hi:
                raise ProbeError(f"{k} must be a whole number up to {hi}.")
            out[k] = int(out[k])
    if "match" in out and (not out["match"] or len(out["match"]) > 255):
        raise ProbeError("The pattern must be 1 to 255 characters.")
    if out.get("type") and out["type"] not in TYPES:
        raise ProbeError(f"Type must be one of: {', '.join(TYPES)}.")
    if out.get("after") and not _STREAM_ID.fullmatch(out["after"]):
        raise ProbeError("after must be a stream entry ID.")
    return out


def run(
    t: Target, name: str, params: dict[str, str], logins: tuple[str | None, ...] = ()
) -> dict[str, Any]:
    import redis

    op = OPS.get(name)
    if op is None:
        raise ProbeError("Unknown operation.")
    p = check_params(op, params)
    if name == "acl_users":
        p["_logins"] = logins
    try:
        with connect(t, p.pop("db", 0)) as client:
            result = op.fn(client, p)
            version = client.info("server").get("redis_version")
    except redis.ResponseError as exc:
        msg = str(exc)
        if "NOPERM" in msg or "no permissions" in msg.lower():
            raise ProbeError(
                scrub(f"This endpoint's login isn't allowed to do that: {msg}", t.password)
            ) from None
        raise ProbeError(scrub(f"Redis refused the command: {msg}", t.password)) from None
    except redis.RedisError as exc:
        raise ProbeError(scrub(f"Redis connection failed: {exc}", t.password)) from None
    return {**result, "server_version": version}
