"""Redis read-only views against a disposable Redis 8 (Phase 6a)."""

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import ProbeError
from app.adapters.redis_catalog import OPS, check_params, show
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.tasks import RedisReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

REF = {"project": "datacore", "environment": "dev", "path": "/redis", "key": "PASSWORD"}
ITEMS = 1300  # more than one key page (500)
SECRET_VALUE = "session-token-value-7f3a"


def _r(db: int = 0) -> redis.Redis:
    return redis.Redis(host=ip("redis-auth"), port=6379, password=TPW, db=db)


@pytest.fixture(scope="module")
def sample() -> Iterator[None]:
    r = _r()
    pipe = r.pipeline()
    for i in range(ITEMS):
        pipe.set(f"dc:item:{i}", i)
    pipe.execute()
    r.set("dc:str", SECRET_VALUE, ex=3600)
    r.set("dc:big", "é" * 40000)  # 80 000 bytes: cut at 64 KiB mid-character
    r.set(b"dc:bin\xff", b"\x00\x01\xfe")
    r.hset("dc:hash", mapping={f"f{i}": f"v{i}" for i in range(1200)})
    r.rpush("dc:list", *[f"l{i}" for i in range(700)])
    r.sadd("dc:set", *[f"m{i}" for i in range(30)])
    r.zadd("dc:zset", {f"z{i}": i for i in range(10)})
    for i in range(150):
        r.xadd("dc:stream", {"n": str(i)})
    r.xgroup_create("dc:stream", "dc_group", id="0")
    _r(1).set("dc:other-db", "x")
    r.acl_setuser("dc_reader", enabled=True, passwords=["+reader-pw-1"], keys=["dc:*"],
                  commands=["+@read"])  # fmt: skip
    r.config_set("slowlog-log-slower-than", 0)
    r.get("dc:str")
    r.config_set("slowlog-log-slower-than", 10000)
    yield
    keys = list(r.scan_iter("dc:*", count=1000))
    for i in range(0, len(keys), 500):
        r.delete(*keys[i : i + 500])
    _r(1).delete("dc:other-db")
    r.acl_deluser("dc_reader")
    r.slowlog_reset()


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/redis/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip('redis-auth')}/32"],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        assert task == "datacore.redis.read"
        threading.Thread(target=RedisReadTask().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


def _redis_endpoint(b: Browser, *, production: bool = False) -> dict[str, Any]:
    env = _env(b, is_production=production)
    return _endpoint(
        b,
        _cluster(b, env["id"], "redis")["id"],
        host=host("redis-auth"),
        port=6379,
        username="default",
        secret_ref=REF,
    )


def test_explorer(engine: Any, sample: None, worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ep = _redis_endpoint(b)
        listed = {e["id"]: e for e in _ok(b.get("/api/redis/endpoints"))}
        assert {"redis.read", "redis.monitor", "redis.data.read"} <= set(
            listed[ep["id"]]["permissions"]
        )
        url = f"/api/endpoints/{ep['id']}/redis"

        server = _ok(b.get(f"{url}/server"))["row"]
        assert server["redis_version"].startswith("8") and server["acl_supported"] is True
        assert {d["db"] for d in server["databases"]} >= {0, 1}

        # Keys come a page at a time from SCAN; following the cursor finds them all.
        seen: set[str] = set()
        cursor, pages = "0", 0
        while True:
            page = _ok(b.get(f"{url}/keys", params={"match": "dc:item:*", "cursor": cursor}))
            assert len(page["rows"]) <= 500 + 200
            seen |= {r["key"] for r in page["rows"]}
            pages += 1
            if page["done"]:
                break
            cursor = page["cursor"]
        assert len(seen) == ITEMS and pages >= 2
        hashes = _ok(b.get(f"{url}/keys", params={"match": "dc:*", "type": "hash"}))["rows"]
        assert [r["key"] for r in hashes] == ["dc:hash"] or {"dc:hash"} <= {
            r["key"] for r in hashes
        }
        assert all(r["type"] == "hash" for r in hashes)
        other = _ok(b.get(f"{url}/keys", params={"db": "1", "match": "dc:*"}))
        assert [r["key"] for r in other["rows"]] == ["dc:other-db"]

        key = _ok(b.get(f"{url}/key", params={"key": "dc:str"}))["row"]
        assert key["type"] == "string" and 0 < key["ttl_ms"] <= 3600_000
        assert key["length"] == len(SECRET_VALUE) and key["memory_bytes"] > 0
        assert SECRET_VALUE not in json.dumps(key)  # metadata only

        v = _ok(b.get(f"{url}/value", params={"key": "dc:str"}))
        assert v["value"] == SECRET_VALUE and v["cut"] is False
        big = _ok(b.get(f"{url}/value", params={"key": "dc:big"}))
        assert big["cut"] is True and big["length"] == 80000 and set(big["value"]) == {"é"}
        binary = _ok(b.get(f"{url}/value", params={"key_hex": b"dc:bin\xff".hex()}))
        assert binary["value"] == {"hex": "0001fe"}
        bin_row = _ok(b.get(f"{url}/keys", params={"match": "dc:bin*"}))["rows"][0]
        assert bin_row["key"] == {"hex": b"dc:bin\xff".hex()}

        h = _ok(b.get(f"{url}/value", params={"key": "dc:hash"}))
        fields = {r["field"] for r in h["rows"]}
        while not h["done"]:
            h = _ok(b.get(f"{url}/value", params={"key": "dc:hash", "cursor": h["cursor"]}))
            fields |= {r["field"] for r in h["rows"]}
        assert len(fields) == 1200
        lst = _ok(b.get(f"{url}/value", params={"key": "dc:list", "start": "500"}))
        assert lst["rows"][0] == {"index": 500, "value": "l500"} and lst["done"] is True
        assert len(_ok(b.get(f"{url}/value", params={"key": "dc:set"}))["rows"]) == 30
        z = _ok(b.get(f"{url}/value", params={"key": "dc:zset"}))["rows"]
        assert z[0] == {"rank": 0, "member": "z0", "score": 0.0}
        s1 = _ok(b.get(f"{url}/value", params={"key": "dc:stream"}))
        assert len(s1["rows"]) == 100 and s1["done"] is False
        assert s1["groups"][0]["name"] == "dc_group"
        s2 = _ok(b.get(f"{url}/value", params={"key": "dc:stream", "after": s1["after"]}))
        assert len(s2["rows"]) == 50 and s2["rows"][0]["fields"] == {"n": "100"}

        missing = b.get(f"{url}/value", params={"key": "dc:nope"})
        assert missing.status_code == 502 and "not found" in missing.json()["error"]["message"]

        mem = _ok(b.get(f"{url}/memory"))["row"]
        assert mem["used_memory"] > 0
        rep = _ok(b.get(f"{url}/replication"))["row"]
        assert rep["replication"]["role"] == "master" and "rdb_last_save_time" in rep["persistence"]
        users = _ok(b.get(f"{url}/acl_users"))["rows"]
        reader = next(u for u in users if u["name"] == "dc_reader")
        assert "passwords" not in reader and "reader-pw-1" not in json.dumps(users)
        # The page hides change controls on users the change guard refuses (D-128).
        assert reader["protected"] is None
        assert next(u for u in users if u["name"] == "default")["protected"]
        clients = _ok(b.get(f"{url}/clients"))["rows"]
        assert any(c["is_datacore"] for c in clients)
        slow = _ok(b.get(f"{url}/slowlog"))["rows"]
        assert any("dc:str" in str(e["command"]) for e in slow)

        # Bad input is refused before anything runs.
        for params in (
            {"type": "module"},
            {"db": "x"},
            {"db": "999"},
            {"cursor": "-1"},
            {"key": "dc:str"},  # keys op takes no key
        ):
            assert b.get(f"{url}/keys", params=params).status_code in (400, 502), params
        assert b.get(f"{url}/value").status_code == 400  # no key
        both = {"key": "a", "key_hex": "61"}
        assert b.get(f"{url}/value", params=both).status_code == 400
        assert b.get(f"{url}/value", params={"key_hex": "zz"}).status_code == 502
        assert (
            b.get(f"{url}/value", params={"key": "dc:stream", "after": "1-0+"}).status_code == 502
        )
        assert b.get(f"{url}/flushall").status_code == 404

    with Session(engine) as s:
        events = s.execute(
            select(AuditEvent).where(AuditEvent.target == f"endpoint:{ep['id']}")
        ).scalars()
        actions = {e.action for e in events}
    # Monitor views are audited; value reads only on production.
    assert {"redis.clients.view", "redis.slowlog.view"} <= actions
    assert "redis.value.view" not in actions


def test_permissions_and_production(engine: Any, sample: None, worker: None) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    viewer_id, viewer_email = make(engine)
    with Browser() as admin, Browser() as viewer:
        signed_in(admin, admin_email)
        prod = _redis_endpoint(admin, production=True)
        url = f"/api/endpoints/{prod['id']}/redis"
        v = _ok(admin.get(f"{url}/value", params={"key": "dc:str"}))
        assert v["value"] == SECRET_VALUE

        env_id = next(e for e in _ok(admin.get("/api/redis/endpoints")) if e["id"] == prod["id"])[
            "environment_id"
        ]
        admin.post(
            f"/api/employees/{viewer_id}/grants",
            {"role": "viewer", "scope": {"level": "environment", "id": env_id}},
        )
        signed_in(viewer, viewer_email)
        listed = next(e for e in _ok(viewer.get("/api/redis/endpoints")) if e["id"] == prod["id"])
        assert listed["permissions"] == ["redis.read"]
        assert _ok(viewer.get(f"{url}/key", params={"key": "dc:str"}))["row"]["type"] == "string"
        assert viewer.get(f"{url}/value", params={"key": "dc:str"}).status_code == 403
        assert viewer.get(f"{url}/clients").status_code == 403
        assert viewer.get(f"{url}/slowlog").status_code == 403

        replies: list[dict[str, Any]] = []
        orig = rpc.reply
        rpc.reply = lambda _s, _id, body: replies.append(body)  # type: ignore[assignment]
        try:
            RedisReadTask().run(
                {
                    "job_id": "5f0f0000-0000-4000-8000-000000000006",
                    "actor_id": viewer_id,
                    "actor_kind": "employee",
                    "endpoint_id": prod["id"],
                    "op": "value",
                    "params": {"key": "dc:str"},
                }
            )
        finally:
            rpc.reply = orig  # type: ignore[assignment]
        assert replies[-1]["code"] == "forbidden"

    with Session(engine) as s:
        views = [
            e
            for e in s.execute(
                select(AuditEvent).where(AuditEvent.target == f"endpoint:{prod['id']}")
            ).scalars()
            if e.action == "redis.value.view"
        ]
    assert len(views) == 1 and views[0].detail == {"key": "dc:str"}
    assert SECRET_VALUE not in json.dumps([v.detail for v in views])


def test_units() -> None:
    assert show(b"abc") == "abc"
    assert show(b"\xff\x00") == {"hex": "ff00"}
    assert show("é".encode() * 3, 5) == "éé"  # cut mid-character stays text
    assert show([b"a", {b"k": b"\xff"}]) == ["a", {"k": {"hex": "ff"}}]
    p = check_params(OPS["value"], {"key_hex": "6162"})
    assert p["key"] == b"ab" and p["db"] == 0
    for bad in ({"key": "a", "type": "x"}, {"key": "a", "start": "-1"}, {"key": ""}):
        with pytest.raises(ProbeError):
            check_params(OPS["value"], bad)
    assert all(not op.permission.endswith(".write") for op in OPS.values())
