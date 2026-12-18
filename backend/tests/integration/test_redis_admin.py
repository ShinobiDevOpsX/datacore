"""Redis changes against a disposable Redis 8 (Phase 6b)."""

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import redis_admin
from app.adapters.base import ProbeError
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.modules.employees.models import Employee
from app.workers.tasks import RedisChangeTask, RedisReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

REF = {"project": "datacore", "environment": "dev", "path": "/redis", "key": "PASSWORD"}
SECRET = "card-4111-secret-value"


def _r(db: int = 0, **kw: Any) -> redis.Redis:
    kw.setdefault("password", TPW)
    kw.setdefault("retry", Retry(NoBackoff(), 0))  # a killed connection must stay dead
    return redis.Redis(host=ip("redis-auth"), port=6379, db=db, **kw)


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
    tasks = {"datacore.redis.read": RedisReadTask, "datacore.redis.change": RedisChangeTask}

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


@pytest.fixture
def clean() -> Iterator[None]:
    def wipe() -> None:
        r = _r()
        for k in r.scan_iter("dc6b:*", count=1000):
            r.unlink(k)
        r.unlink(b"dc6b-bin\xff")
        _r(1).unlink("dc6b:one")
        for u in ("dc_app", "dc_root", "dc_kill"):
            r.acl_deluser(u)

    wipe()
    yield
    wipe()


def _ep(b: Browser, *, production: bool = False, manage: bool = True) -> dict[str, Any]:
    env = _env(b, is_production=production)
    extra = {"manage_username": "default", "manage_secret_ref": REF} if manage else {}
    return _endpoint(
        b,
        _cluster(b, env["id"], "redis")["id"],
        host=host("redis-auth"),
        port=6379,
        username="default",
        secret_ref=REF,
        **extra,
    )


def _changer(b: Browser, ep: dict[str, Any]) -> Any:
    url = f"/api/endpoints/{ep['id']}/redis/changes"

    def change(op: str, code: int = 200, **params: Any) -> Any:
        res = b.post(f"{url}/{op}", {"params": params})
        assert res.status_code == code, (op, res.text)
        return res.json()

    return change


def _events(engine: Any, ep: dict[str, Any]) -> list[AuditEvent]:  # noqa: F811
    with Session(engine) as s:
        return list(
            s.execute(
                select(AuditEvent)
                .where(AuditEvent.target == f"endpoint:{ep['id']}")
                .order_by(AuditEvent.id)  # oldest first: tests pick "the first" event
            )
            .scalars()
            .all()
        )


def test_keys(engine: Any, clean: None, worker: None) -> None:  # noqa: F811
    r = _r()
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ro = _changer(b, _ep(b, manage=False))
        assert (
            "no management login"
            in ro("create_key", 400, key="dc6b:s", type="string", value="x")["error"]["message"]
        )

        ep = _ep(b)
        listed = next(e for e in _ok(b.get("/api/redis/endpoints")) if e["id"] == ep["id"])
        assert listed["changes_blocked"] is None and "redis.data.write" in listed["permissions"]
        change = _changer(b, ep)

        change("create_key", key="dc6b:s", type="string", value=SECRET, ttl_seconds=600)
        assert r.get("dc6b:s") == SECRET.encode() and 0 < r.ttl("dc6b:s") <= 600
        change("create_key", 400, key="dc6b:s", type="string", value="other")  # exists
        change("set_string", key="dc6b:s", value="v2")
        assert r.get("dc6b:s") == b"v2" and r.ttl("dc6b:s") > 0  # TTL kept
        change("create_key", 400, key="dc6b:h", type="hash", value="no field")

        change("create_key", key="dc6b:h", type="hash", field="a", value="1")
        change("hash_set", key="dc6b:h", field="b", value="2")
        change("hash_delete", key="dc6b:h", field="a")
        assert r.hgetall("dc6b:h") == {b"b": b"2"}
        assert (
            "not a hash"
            in change("hash_set", 400, key="dc6b:s", field="x", value="y")["error"]["message"]
        )
        assert (
            "not found"
            in change("hash_set", 400, key="dc6b:none", field="x", value="y")["error"]["message"]
        )
        assert not r.exists("dc6b:none")  # edits never create keys

        change("create_key", key="dc6b:l", type="list", value="a")
        change("list_push", key="dc6b:l", value="z")
        change("list_push", key="dc6b:l", value="0", end="head")
        change("list_set", key="dc6b:l", index=1, value="A")
        change("list_remove", key="dc6b:l", value="z")
        assert r.lrange("dc6b:l", 0, -1) == [b"0", b"A"]

        change("create_key", key="dc6b:set", type="set", field="m1")
        change("set_add", key="dc6b:set", member="m2")
        change("set_remove", key="dc6b:set", member="m1")
        assert r.smembers("dc6b:set") == {b"m2"}
        change("create_key", key="dc6b:z", type="zset", field="p", score=1.5)
        change("zset_add", key="dc6b:z", member="q", score=3)
        change("zset_remove", key="dc6b:z", member="p")
        assert r.zrange("dc6b:z", 0, -1, withscores=True) == [(b"q", 3.0)]
        change("create_key", key="dc6b:x", type="stream", fields={"n": "1"})
        added = change("stream_add", key="dc6b:x", fields={"n": "2"})["message"].split()[1]
        change("stream_delete", key="dc6b:x", id=added)
        assert r.xlen("dc6b:x") == 1

        change("create_key", key="dc6b:t", type="string", value="t")
        assert (
            "already exists"
            in change("rename_key", 400, key="dc6b:t", new_key="dc6b:s")["error"]["message"]
        )
        assert r.get("dc6b:s") == b"v2"  # never overwritten
        change("rename_key", key="dc6b:t", new_key="dc6b:t2")
        change("set_key_ttl", key="dc6b:t2", seconds=100)
        assert 0 < r.ttl("dc6b:t2") <= 100
        change("set_key_ttl", key="dc6b:t2")
        assert r.ttl("dc6b:t2") == -1
        change("delete_key", key="dc6b:t2")
        assert not r.exists("dc6b:t2")

        r.set(b"dc6b-bin\xff", b"\x00")
        change("delete_key", key_hex=b"dc6b-bin\xff".hex())
        assert not r.exists(b"dc6b-bin\xff")
        change("create_key", db=1, key="dc6b:one", type="string", value="1")
        assert _r(1).get("dc6b:one") == b"1" and not r.exists("dc6b:one")

        change("set_string", 400, key="dc6b:s", value="x" * (512 * 1024 + 1))
        change("set_string", 400, key="dc6b:s", value="nul\x00")
        change("set_string", 400, key="dc6b:s", key_hex="61", value="x")
        change("create_key", 400, key="dc6b:y", type="module", value="x")
        assert (
            b.post(f"/api/endpoints/{ep['id']}/redis/changes/flushall", {"params": {}}).status_code
            == 404
        )
        assert (
            b.post(
                f"/api/endpoints/{ep['id']}/redis/changes/delete_key", {"params": {"key": "dc6b:*"}}
            ).status_code
            == 400
        )
        # A pattern is just a (missing) key name: nothing else is deleted.
        assert r.exists("dc6b:s") and r.exists("dc6b:h")

    events = _events(engine, ep)
    dump = json.dumps([[e.action, e.detail, e.before] for e in events], default=str)
    assert SECRET not in dump
    created = next(
        e
        for e in events  # unordered: pick the event for the key checked below
        if e.action == "redis.create_key"
        and e.outcome == "success"
        and e.detail.get("key") == "dc6b:s"
    )
    assert created.detail["value_bytes"] == len(SECRET) and created.detail["key"] == "dc6b:s"
    assert ("redis.rename_key", "failure") in {(e.action, e.outcome) for e in events}
    deleted = next(e for e in events if e.action == "redis.delete_key" and e.outcome == "success")
    assert deleted.before["type"] == "string"


def test_acl(engine: Any, clean: None, worker: None) -> None:  # noqa: F811
    r = _r()
    r.set("app:x", "1")
    r.acl_setuser("dc_root", enabled=True, passwords=["+root-pw-1"], keys=["*"], commands=["+@all"])
    _, email = make(engine, "admin")
    try:
        with Browser() as b:
            signed_in(b, email)
            ep = _ep(b)
            change = _changer(b, ep)
            pw = change(
                "acl_create_user", name="dc_app", categories=["read", "connection"], keys=["app:*"]
            )["password"]
            app = _r(username="dc_app", password=pw)
            assert app.get("app:x") == b"1"
            with pytest.raises(redis.ResponseError, match=r"(?i)no permissions"):
                app.set("app:x", "2")
            with pytest.raises(redis.ResponseError, match=r"(?i)no permissions"):
                app.get("other")
            change("acl_create_user", 400, name="dc_app")  # exists
            change("acl_create_user", 400, name="dc_x", categories=["admin"])
            change("acl_create_user", 400, name="dc_x", categories=["dangerous"])
            change("acl_create_user", 400, name="dc_x", keys=["a b"])
            change("acl_create_user", 400, name="Bad Name")

            change(
                "acl_set_rules",
                name="dc_app",
                categories=["read", "write", "connection"],
                keys=["app:*"],
            )
            app.set("app:x", "2")

            new = change("acl_rotate_password", name="dc_app")["password"]
            with pytest.raises(redis.AuthenticationError):
                _r(username="dc_app", password=pw).ping()
            app2 = _r(username="dc_app", password=new)
            assert app2.ping()
            assert (
                "connection(s) closed"
                in change("acl_set_enabled", name="dc_app", enabled=False)["message"]
            )
            with pytest.raises(redis.ConnectionError):
                app2.ping()  # its connection was closed
            with pytest.raises(redis.AuthenticationError):
                _r(username="dc_app", password=new).ping()
            change("acl_set_enabled", name="dc_app", enabled=True)
            assert _r(username="dc_app", password=new).ping()

            # Phase 19a: the Users tab's summary, and delete with the typed name.
            rows = _ok(b.get(f"/api/endpoints/{ep['id']}/redis/acl_users"))["rows"]
            access = {x["name"]: x["access"] for x in rows}
            assert access["dc_app"] == {
                "level": "custom",  # read + write + connection, no transaction
                "categories": ["connection", "read", "write"],
                "keys": ["app:*"],
                "channels": [],
                "enabled": True,
            }
            assert access["dc_root"]["level"] == "admin"
            change(
                "acl_set_rules",
                name="dc_app",
                categories=["read", "write", "transaction", "connection"],
                keys=["app:*"],
            )
            rows = _ok(b.get(f"/api/endpoints/{ep['id']}/redis/acl_users"))["rows"]
            assert next(x for x in rows if x["name"] == "dc_app")["access"]["level"] == "read_write"
            app3 = _r(username="dc_app", password=new)
            assert app3.ping()
            change("acl_delete_user", 400, name="dc_app", confirm="dc_ap")
            for name in ("default", "dc_root"):
                change("acl_delete_user", 400, name=name, confirm=name)
            assert (
                "deleted" in change("acl_delete_user", name="dc_app", confirm="dc_app")["message"]
            )
            assert not r.acl_getuser("dc_app")
            with pytest.raises(redis.ConnectionError):
                app3.ping()  # its connection was closed
            change("acl_delete_user", 400, name="dc_app", confirm="dc_app")  # gone

            for name in ("default", "dc_root"):
                msg = change("acl_rotate_password", 400, name=name)["error"]["message"]
                assert "default user" in msg or "administrative" in msg
            change("acl_set_rules", 400, name="dc_nobody", categories=["read"])
            assert "+@all" in r.acl_getuser("dc_root")["categories"]

        events = _events(engine, ep)
        dump = json.dumps([[e.detail, e.before] for e in events], default=str)
        assert pw not in dump and new not in dump and TPW not in dump and "passwords" not in dump
        before = next(e for e in events if e.action == "redis.acl_set_rules").before
        assert "app:*" in json.dumps(before)
        deleted = next(
            e for e in events if e.action == "redis.acl_delete_user" and e.outcome == "success"
        )
        assert "app:*" in json.dumps(deleted.before) and deleted.detail["name"] == "dc_app"
    finally:
        r.unlink("app:x")


def test_rotate_disconnect_and_acl_save(engine: Any, clean: None, worker: None) -> None:  # noqa: F811
    """KI-052: a new password can close the user's connections. KI-051: ACL SAVE writes the
    users to the server's ACL file (the test server loads its users from one)."""
    r = _r()
    _, email = make(engine, "admin")
    try:
        with Browser() as b:
            signed_in(b, email)
            ep = _ep(b)
            change = _changer(b, ep)
            pw = change("acl_create_user", name="dc_save", categories=["read", "connection"])[
                "password"
            ]
            held = _r(username="dc_save", password=pw)
            assert held.ping()
            kept = change("acl_rotate_password", name="dc_save")
            assert "stay open" in kept["message"] and held.ping()
            res = change("acl_rotate_password", name="dc_save", disconnect=True)
            assert "1 open connection(s) closed" in res["message"], res
            with pytest.raises(redis.ConnectionError):
                held.ping()
            assert _r(username="dc_save", password=res["password"]).ping()

            assert "ACL file" in change("acl_save")["message"]
            r.acl_deluser("dc_save")  # gone from memory only...
            r.execute_command("ACL", "LOAD")  # ...and back from the file
            assert r.acl_getuser("dc_save") is not None
        events = {(e.action, e.outcome) for e in _events(engine, ep)}
        assert ("redis.acl_save", "success") in events
    finally:
        r.acl_deluser("dc_save")
        r.execute_command("ACL", "SAVE")


def test_acl_categories_never_reach_admin(
    engine: Any,  # noqa: F811
    clean: None,
    worker: None,
) -> None:
    """KI-142: broad categories (@slow, @write, @read, @keyspace, @connection) include
    CONFIG, FLUSHALL, KEYS and CLIENT KILL; users DataCore makes never get them, and an
    existing user who can run them is protected."""
    r = _r()
    # An admin-like user that isn't made of DataCore categories: protected.
    r.acl_setuser(
        "dc_kill",
        enabled=True,
        passwords=["+kill-pw-1"],
        keys=["*"],
        commands=["+@read", "+config"],
    )
    # One made of DataCore categories before the fix (no safety rules): repairable.
    r.acl_setuser(
        "dc_root", enabled=True, passwords=["+root-pw-1"], keys=["*"], commands=["+@slow"]
    )
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b)
        change = _changer(b, ep)
        cats = ["slow", "write", "read", "keyspace", "connection"]
        pw = change("acl_create_user", name="dc_app", categories=cats, keys=["dc6b:*"])["password"]
        app = _r(username="dc_app", password=pw)
        app.set("dc6b:k", "1")
        for cmd in (("CONFIG", "GET", "maxmemory"), ("FLUSHALL",), ("KEYS", "*"), ("ACL", "LIST")):
            with pytest.raises(redis.ResponseError, match=r"(?i)no permissions"):
                app.execute_command(*cmd)
        with pytest.raises(redis.ResponseError, match=r"(?i)no permissions"):
            app.execute_command("CLIENT", "KILL", "ID", "999999")

        def users() -> dict[str, Any]:
            rows = _ok(b.get(f"/api/endpoints/{ep['id']}/redis/acl_users"))["rows"]
            return {u["name"]: u for u in rows}

        listed = users()
        assert listed["dc_app"]["protected"] is None
        assert listed["dc_app"]["needs_safer_rules"] is False
        assert listed["dc_kill"]["protected"] == "administrative rights"
        assert listed["dc_root"]["protected"] is None
        assert listed["dc_root"]["needs_safer_rules"] is True
        change("acl_rotate_password", 400, name="dc_kill")
        change("acl_set_rules", 400, name="dc_kill", categories=["read"])

        msg = change("acl_rotate_password", 400, name="dc_root")["error"]["message"]
        assert "Save its rules again" in msg
        change("acl_set_enabled", 400, name="dc_root", enabled=True)
        change("acl_set_rules", name="dc_root", categories=["slow"], keys=["dc6b:*"])
        assert users()["dc_root"]["needs_safer_rules"] is False
        change("acl_rotate_password", name="dc_root")


def test_production_and_kill(engine: Any, clean: None, worker: None) -> None:  # noqa: F811
    r = _r()
    _, admin_email = make(engine, "admin")
    editor_id, editor_email = make(engine)
    viewer_id, viewer_email = make(engine)
    with Browser() as admin, Browser() as editor, Browser() as viewer:
        signed_in(admin, admin_email)
        prod = _ep(admin, production=True)
        change = _changer(admin, prod)
        assert (
            change("create_key", 409, key="dc6b:p", type="string", value="x")["error"]["code"]
            == "approval_required"
        )
        assert change("acl_create_user", 409, name="dc_app")["error"]["code"] == "approval_required"
        listed = next(e for e in _ok(admin.get("/api/redis/endpoints")) if e["id"] == prod["id"])
        assert listed["changes_blocked"] is None
        env_id = listed["environment_id"]
        for emp, role in ((editor_id, "editor"), (viewer_id, "viewer")):
            admin.post(
                f"/api/employees/{emp}/grants",
                {"role": role, "scope": {"level": "environment", "id": env_id}},
            )
        signed_in(editor, editor_email)
        signed_in(viewer, viewer_email)
        url = f"/api/endpoints/{prod['id']}/redis/changes"
        assert (
            editor.post(
                f"{url}/create_key", {"params": {"key": "dc6b:p", "type": "string", "value": "x"}}
            ).status_code
            == 403
        )
        assert viewer.post(f"{url}/client_kill", {"params": {"client_id": 1}}).status_code == 403

        r.acl_setuser(
            "dc_kill", enabled=True, passwords=["+kill-pw-1"], keys=["*"], commands=["+@all"]
        )
        errors: list[str] = []

        def block(client: redis.Redis) -> None:
            try:
                client.blpop(["dc6b:never"], timeout=20)
            except Exception as exc:
                errors.append(type(exc).__name__)

        def client_id(user: str) -> int:
            for _ in range(20):
                ids = [
                    c["id"]
                    for c in r.client_list()
                    if c.get("user") == user and c.get("cmd") == "blpop"
                ]
                if ids:
                    return int(ids[0])
                time.sleep(0.2)
            raise AssertionError("client not connected")

        own = _r(socket_timeout=30)  # the endpoint's login (default)
        t_own = threading.Thread(target=block, args=(own,), daemon=True)
        t_own.start()
        res = editor.post(f"{url}/client_kill", {"params": {"client_id": client_id("default")}})
        assert res.status_code == 400 and "its own" in res.json()["error"]["message"]
        r.client_kill_filter(_id=client_id("default"))
        t_own.join(5)

        other = _r(username="dc_kill", password="kill-pw-1", socket_timeout=30)
        t = threading.Thread(target=block, args=(other,), daemon=True)
        t.start()
        assert (
            "disconnected"
            in _ok(
                editor.post(f"{url}/client_kill", {"params": {"client_id": client_id("dc_kill")}})
            )["message"]
        )
        t.join(5)
        assert not t.is_alive() and len(errors) == 2
        res = editor.post(f"{url}/client_kill", {"params": {"client_id": 999999999}})
        assert res.status_code == 400 and "no longer connected" in res.json()["error"]["message"]

        replies: list[dict[str, Any]] = []
        orig = rpc.reply
        rpc.reply = lambda _s, _id, body: replies.append(body)  # type: ignore[assignment]
        try:
            base = {
                "job_id": "5f0f0000-0000-4000-8000-000000000007",
                "actor_kind": "employee",
                "endpoint_id": prod["id"],
            }
            RedisChangeTask().run(
                {**base, "actor_id": viewer_id, "op": "client_kill", "params": {"client_id": 1}}
            )
            assert replies[-1]["code"] == "forbidden"
            with Session(engine) as s:
                admin_id = s.execute(
                    select(Employee.id).where(Employee.email == admin_email)
                ).scalar_one()
            RedisChangeTask().run(
                {**base, "actor_id": str(admin_id), "op": "delete_key", "params": {"key": "dc6b:p"}}
            )
            assert replies[-1]["code"] == "refused" and "approved request" in replies[-1]["message"]
        finally:
            rpc.reply = orig  # type: ignore[assignment]

    kills = [
        e
        for e in _events(engine, prod)
        if e.action == "redis.client_kill" and e.outcome == "success"
    ]
    assert len(kills) == 1 and kills[0].before["user"] == "dc_kill"


def test_units() -> None:
    class Replica:
        def info(self, _section: str) -> dict[str, str]:
            return {"role": "slave"}

    with pytest.raises(ProbeError, match="replica"):
        redis_admin._Guard(Replica(), set()).writable()
    assert redis_admin.PERMISSION["client_kill"] == "redis.client.kill"
    assert {"client_kill"} == redis_admin.ALLOWED_ON_PRODUCTION
    assert not any(c in redis_admin.CATEGORIES for c in ("admin", "dangerous", "all", "scripting"))
    d = redis_admin.audit_detail("set_add", {"key": "k", "member": "alice@example.com"})
    assert d == {"op": "set_add", "db": 0, "member_bytes": 17, "key": "k"}
    rules = redis_admin.AclCreate(name="u", categories=["read"], keys=["a:*"]).rules()
    assert rules == [
        "nocommands",
        "resetkeys",
        "resetchannels",
        "+@read",
        "-@admin",
        "-@dangerous",
        "~a:*",
    ]
    # KI-142: a granted category reaches admin commands unless both removals come after it.
    reach = redis_admin.reaches_admin

    def v(cats: list[str], cmds: list[str] | None = None) -> dict[str, list[str]]:
        return {"flags": [], "categories": cats, "commands": cmds or []}

    assert reach(v(["+@slow"]))
    assert reach(v(["+@write", "-@admin"]))
    assert reach(v(["-@admin", "-@dangerous", "+@read"]))
    assert reach(v(["+@all", "-@admin", "-@dangerous"]))
    assert reach(v([], ["+config"]))
    assert not reach(v(["+@slow", "+@read", "-@admin", "-@dangerous"]))
    assert not reach(v([], ["+get"]))
    view = redis_admin._acl_view(
        {"flags": ["on"], "categories": ["+@all"], "commands": [], "passwords": ["x"]}
    )
    assert "passwords" not in view and view["categories"] == ["+@all"]
