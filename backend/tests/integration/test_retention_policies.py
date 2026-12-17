"""Retention: saved policies and Redis key expiry (Phase 11b)."""
# ruff: noqa: S608, E501  (SQL against random disposable test databases)

import json
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import clickhouse_connect
import pytest
import redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.adapters import redis_retention
from app.adapters.base import ProbeError
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.modules.retention.runner import cutoff_for
from app.workers.retention_tasks import (
    PolicyRunTask,
    PolicySweepTask,
    RetentionChangeTask,
    RetentionReadTask,
)
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_retention import _pg_ep
from tests.integration.test_transfers import REF, _endpoints, _msg, _ok, _pg

pytestmark = pytest.mark.integration
DB = 11  # Redis database used here only


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/tr/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [
                f"{ip(n)}/32" for n in ("pg14", "pg17", "ch", "redis-auth")
            ],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    tasks = {
        "datacore.retention.read": RetentionReadTask,
        "datacore.retention.change": RetentionChangeTask,
        "datacore.retention.policy_run": PolicyRunTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


def _monthly(c: Any, table: str, months: list[str]) -> None:
    """Monthly partitions FROM each 'YYYY-MM' TO the next month, plus a default."""
    c.execute(f"CREATE TABLE {table} (id int, at date NOT NULL) PARTITION BY RANGE (at)")
    for m in months:
        y, mo = int(m[:4]), int(m[5:])
        ny, nm = (y + 1, 1) if mo == 12 else (y, mo + 1)
        c.execute(
            f"CREATE TABLE {table}_{y}{mo:02d} PARTITION OF {table} FOR VALUES FROM ('{y}-{mo:02d}-01') TO ('{ny}-{nm:02d}-01')"
        )
    c.execute(f"CREATE TABLE {table}_default PARTITION OF {table} DEFAULT")


def _sweep() -> dict[str, Any]:
    out = PolicySweepTask().run({"actor_kind": "system"})
    assert isinstance(out, dict)
    return out


def _policy(b: Browser, pid: str) -> dict[str, Any]:
    return next(p for p in _ok(b.get("/api/retention/policies")) if p["id"] == pid)


def test_postgres_policies(engine: Any, worker: None) -> None:  # noqa: F811
    db = f"dc11b_{uuid.uuid4().hex[:6]}"
    with _pg("pg17") as c:
        c.execute(f"CREATE DATABASE {db}")
    try:
        with _pg("pg17", db) as c:
            _monthly(c, "ev", ["2024-01", "2024-02", "2024-03", "2024-04"])
            _monthly(c, "lg", ["2024-01", "2024-02", "2024-03", "2024-04"])
            _monthly(c, "au", ["2024-01", "2024-02"])
        _, admin = make(engine, "admin")
        admin2_id, admin2 = make(engine, "admin")
        _, viewer = make(engine, "viewer")
        with Browser() as b:
            signed_in(b, admin)
            ep = _pg_ep(b, "pg17", db)
            prod = _pg_ep(b, "pg17", db, production=True)
            base = {"endpoint_id": ep["id"], "schema_name": "public", "keep_days": 365}

            res = b.post(
                "/api/retention/policies", {**base, "name": "ev", "table": "ev", "action": "drop"}
            )
            assert res.status_code == 400 and "drop ev" in _msg(res)
            res = b.post(
                "/api/retention/policies",
                {**base, "endpoint_id": prod["id"], "name": "p", "table": "ev"},
            )
            assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
            res = b.post("/api/retention/policies", {**base, "name": "x", "table": "nope"})
            assert res.status_code == 400
            pol = _ok(
                b.post(
                    "/api/retention/policies",
                    {**base, "name": "ev", "table": "ev", "max_partitions": 2},
                ),
                201,
            )
            assert pol["due_now"] == 3 and pol["action"] == "archive" and pol["status"] == "active"
            assert pol["database"] == db and pol["cutoff_today"] == cutoff_for(365)
            res = b.post("/api/retention/policies", {**base, "name": "dup", "table": "ev"})
            assert res.status_code == 400 and "already has a policy" in _msg(res)
            url = f"/api/retention/policies/{pol['id']}"

            # Run now: more due than allowed → held, nothing changed, not paused by hand.
            out = _ok(b.post(f"{url}/run", {}))
            assert (
                out["state"] == "held"
                and out["planned"] == 3
                and out["done"] == 0
                and not out["paused"]
            )
            assert _policy(b, pol["id"])["status"] == "active"
            _ok(b.patch(url, {"max_partitions": 5}))
            out = _ok(b.post(f"{url}/run", {}))
            assert out["state"] == "succeeded" and out["done"] == 3
            with _pg("pg17", db) as c:
                detached = c.execute(
                    "SELECT count(*) FROM pg_class WHERE relname IN ('ev_202401','ev_202402','ev_202403') AND NOT relispartition"
                ).fetchone()[0]
            assert detached == 3
            assert _ok(b.post(f"{url}/run", {}))["state"] == "nothing"
            runs = _ok(b.get(f"{url}/runs"))
            assert [r["state"] for r in runs] == ["nothing", "succeeded", "held"] and runs[1][
                "trigger"
            ] == "manual"

            res = b.patch(url, {"action": "drop"})
            assert res.status_code == 400 and "drop ev" in _msg(res)
            assert _ok(b.patch(url, {"action": "drop", "confirm": "drop ev"}))["action"] == "drop"
            assert (
                _ok(b.patch(url, {"keep_days": 400}))["keep_days"] == 400
            )  # keeping more: no phrase
            res = b.patch(url, {"keep_days": 30})
            assert res.status_code == 400

            # Scheduled: lg has 3 due but allows 2 → held and paused; au's owner is disabled → refused and paused.
            lg = _ok(
                b.post(
                    "/api/retention/policies",
                    {**base, "name": "lg", "table": "lg", "max_partitions": 2},
                ),
                201,
            )
            with Browser() as b2:
                signed_in(b2, admin2)
                au = _ok(
                    b2.post("/api/retention/policies", {**base, "name": "au", "table": "au"}), 201
                )
            with Session(engine) as s:
                s.execute(
                    text("UPDATE employee SET status = 'disabled' WHERE id = :i"), {"i": admin2_id}
                )
                s.execute(
                    text("UPDATE retention_policy SET last_run_at = NULL WHERE id IN (:a, :b)"),
                    {"a": lg["id"], "b": au["id"]},
                )
                s.commit()
            _sweep()
            got = _policy(b, lg["id"])
            assert got["status"] == "paused" and "limit of 2" in got["paused_reason"]
            assert got["last_run"]["state"] == "held" and got["last_run"]["trigger"] == "schedule"
            got = _policy(b, au["id"])
            assert (
                got["status"] == "paused" and "no longer an active employee" in got["paused_reason"]
            )
            assert _ok(b.get(f"/api/retention/policies/{au['id']}/runs"))[0]["state"] == "refused"
            # Not due again within a day, and paused policies are skipped.
            assert _sweep()["states"].get("held", 0) == 0

            # Resume makes the resumer the owner; the next scheduled run works.
            _ok(b.patch(f"/api/retention/policies/{lg['id']}", {"max_partitions": 3}))
            got = _ok(b.post(f"/api/retention/policies/{lg['id']}/resume", {}))
            assert got["status"] == "active" and got["paused_reason"] is None
            with Session(engine) as s:
                s.execute(
                    text("UPDATE retention_policy SET last_run_at = NULL WHERE id = :a"),
                    {"a": lg["id"]},
                )
                s.commit()
            _sweep()
            assert _policy(b, lg["id"])["last_run"]["state"] == "succeeded"
            assert (
                _ok(b.post(f"/api/retention/policies/{lg['id']}/pause", {}))["status"] == "paused"
            )
            with Browser() as v:
                signed_in(v, viewer)
                assert any(
                    p["id"] == pol["id"] and not p["can_manage"]
                    for p in _ok(v.get("/api/retention/policies"))
                )
                assert v.post(f"{url}/run", {}).status_code == 403
                assert v.post(f"{url}/pause", {}).status_code == 403
                assert v.patch(url, {"max_partitions": 1}).status_code == 403
                assert (
                    v.post(
                        "/api/retention/policies", {**base, "name": "v", "table": "au"}
                    ).status_code
                    == 403
                )
                assert _ok(v.get(f"{url}/runs"))
            _ok(b.post(f"{url}/delete", {}))
            assert all(p["id"] != pol["id"] for p in _ok(b.get("/api/retention/policies")))
            assert b.post(f"{url}/run", {}).status_code == 404
        with Session(engine) as s:
            actions = set(
                s.scalars(
                    select(AuditEvent.action).where(AuditEvent.action.like("retention.policy.%"))
                )
            )
        assert {"retention.policy.create", "retention.policy.update", "retention.policy.run",
                "retention.policy.resume", "retention.policy.pause", "retention.policy.delete"} <= actions  # fmt: skip
    finally:
        with Session(engine) as s:
            s.execute(
                text("UPDATE retention_policy SET status = 'archived' WHERE database = :d"),
                {"d": db},
            )
            s.commit()
        with _pg("pg17") as c:
            c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")


def test_clickhouse_policy(engine: Any, worker: None) -> None:  # noqa: F811
    db = f"dc11b_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    ch.command(f"CREATE DATABASE {db}")
    try:
        ch.command(
            f"CREATE TABLE {db}.ev (d Date, v UInt32) ENGINE = MergeTree PARTITION BY toYYYYMM(d) ORDER BY v"
        )
        ch.command(
            f"INSERT INTO {db}.ev SELECT toDate('2024-01-01') + number % 80, number FROM numbers(800)"
        )
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            _, dst = _endpoints(b, "clickhouse")
            pol = _ok(
                b.post(
                    "/api/retention/policies",
                    {
                        "endpoint_id": dst["id"],
                        "database": db,
                        "name": "ch",
                        "table": "ev",
                        "keep_days": 365,
                    },
                ),
                201,
            )
            assert pol["due_now"] == 2 and pol["schema_name"] is None
            out = _ok(b.post(f"/api/retention/policies/{pol['id']}/run", {}))
            assert out["state"] == "succeeded" and out["done"] == 2
            assert (
                ch.command(
                    f"SELECT count() FROM system.detached_parts WHERE database = '{db}' AND table = 'ev'"
                )
                >= 2
            )
            _ok(b.post(f"/api/retention/policies/{pol['id']}/delete", {}))
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {db}")
        ch.close()


def _redis_ep(b: Browser, *, production: bool = False) -> dict[str, Any]:
    env = _env(b, is_production=production)
    return _endpoint(
        b, _cluster(b, env["id"], "redis")["id"], host=host("redis-auth"), port=6379,
        username="default", secret_ref=REF, manage_username="default", manage_secret_ref=REF,
    )  # fmt: skip


def test_redis_ttl(engine: Any, worker: None) -> None:  # noqa: F811
    r = redis.Redis(host=ip("redis-auth"), port=6379, db=DB, password=TPW)
    r.flushdb()
    try:
        for i in range(30):
            r.set(f"sess:{i}", "x")
        for i in range(10):
            r.set(f"sess:t{i}", "x", ex=3600)
        for i in range(5):
            r.set(f"cfg:{i}", "x")
        r.set("plain", "x")
        r.set("sess:keep", "x", ex=99999)
        _, admin = make(engine, "admin")
        _, viewer = make(engine, "viewer")
        with Browser() as b:
            signed_in(b, admin)
            ep, prod = _redis_ep(b), _redis_ep(b, production=True)
            base = f"/api/retention/endpoints/{ep['id']}/redis"
            assert any(
                e["id"] == ep["id"] and e["engine"] == "redis"
                for e in _ok(b.get("/api/retention/endpoints"))
            )
            cov = _ok(b.post(f"{base}/coverage", {"db": DB}))
            groups = {g["prefix"]: g for g in cov["groups"]}
            assert (
                groups["sess:"]["keys"] == 41
                and groups["sess:"]["without_ttl"] == 30
                and groups["sess:"]["with_ttl"] == 11
            )
            assert (
                groups["sess:"]["max_ttl_s"] > 3600 and len(groups["sess:"]["samples_without"]) == 5
            )
            assert groups["cfg:"]["without_ttl"] == 5 and groups[None]["keys"] == 1
            assert cov["scanned"] == 47 and not cov["truncated"] and cov["dbsize"] == 47
            assert b.post(f"/api/retention/endpoints/{ep['id']}/tables", {}).status_code == 400

            body = {"db": DB, "match": "sess:*", "ttl_seconds": 600}
            dry = _ok(b.post(f"{base}/ttl", body))
            assert dry["matched"] == 41 and dry["without_ttl"] == 30 and dry["applied"] == 0
            assert r.ttl("sess:0") == -1
            res = b.post(f"{base}/ttl", {**body, "dry_run": False, "confirm": "nope"})
            assert res.status_code == 400 and "sess:*" in _msg(res)
            res = b.post(f"{base}/ttl", {**body, "match": "*", "dry_run": False, "confirm": "*"})
            assert res.status_code == 400 and "prefix" in _msg(res)
            res = b.post(f"{base}/ttl", {**body, "ttl_seconds": 5})
            assert res.status_code == 422
            out = _ok(b.post(f"{base}/ttl", {**body, "dry_run": False, "confirm": "sess:*"}))
            assert out["applied"] == 30 and out["skipped"] == 0
            assert (
                0 < r.ttl("sess:0") <= 600 and r.ttl("sess:keep") > 3600
            )  # existing TTLs untouched
            assert r.ttl("cfg:0") == -1
            res = b.post(
                f"/api/retention/endpoints/{prod['id']}/redis/ttl",
                {**body, "dry_run": False, "confirm": "sess:*"},
            )
            assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
        with Browser() as b:
            signed_in(b, viewer)
            assert _ok(b.post(f"{base}/coverage", {"db": DB}))["groups"]
            assert (
                _ok(b.post(f"{base}/ttl", {"db": DB, "match": "cfg:*", "ttl_seconds": 600}))[
                    "without_ttl"
                ]
                == 5
            )
            assert (
                b.post(
                    f"{base}/ttl",
                    {
                        "db": DB,
                        "match": "cfg:*",
                        "ttl_seconds": 600,
                        "dry_run": False,
                        "confirm": "cfg:*",
                    },
                ).status_code
                == 403
            )
        with Session(engine) as s:
            ev = s.scalars(
                select(AuditEvent).where(AuditEvent.action == "retention.redis.ttl")
            ).all()
        assert any(e.detail.get("match") == "sess:*" and e.detail.get("applied") == 30 for e in ev)
    finally:
        r.flushdb()
        r.close()


def test_units() -> None:
    with pytest.raises(ProbeError, match="prefix"):
        redis_retention._check_match("*x", need_prefix=True)
    assert redis_retention._check_match("*x", need_prefix=False) == "*x"
    from datetime import UTC, datetime

    assert cutoff_for(10, datetime(2026, 3, 5, tzinfo=UTC)) == "2026-02-23"


def test_redis_bulk_delete(engine: Any, worker: None) -> None:  # noqa: F811
    """Bulk delete by prefix (13c): dry run, key limit, typed phrase; dual approval on
    production by default."""
    r = redis.Redis(host=ip("redis-auth"), port=6379, db=DB, password=TPW)
    r.flushdb()
    try:
        for i in range(25):
            r.set(f"old:{i}", "x")
        r.set("keep:1", "x")
        _, admin = make(engine, "admin")
        _, ap1 = make(engine, "admin")
        _, ap2 = make(engine, "admin")
        with Browser() as b, Browser() as x, Browser() as y:
            for br, who in ((b, admin), (x, ap1), (y, ap2)):
                signed_in(br, who)
            ep, prod = _redis_ep(b), _redis_ep(b, production=True)
            url = f"/api/retention/endpoints/{ep['id']}/redis/delete"
            dry = _ok(b.post(url, {"db": DB, "match": "old:*"}))
            assert (
                dry["matched"] == 25 and not dry["truncated"] and dry["confirm"] == "delete old:*"
            )
            assert r.dbsize() == 26  # a dry run changes nothing
            assert "pattern must start" in _msg(b.post(url, {"db": DB, "match": "*"}))
            real = {"db": DB, "match": "old:*", "dry_run": False, "confirm": "delete old:*"}
            assert "most keys" in _msg(b.post(url, real))
            assert "more than the limit" in _msg(b.post(url, {**real, "max_keys": 10}))
            assert r.dbsize() == 26
            assert "Type" in _msg(b.post(url, {**real, "max_keys": 25, "confirm": "old:*"}))
            assert _ok(b.post(url, {**real, "max_keys": 25}))["deleted"] == 25
            assert r.keys("*") == [b"keep:1"]

            for i in range(5):
                r.set(f"old:{i}", "x")
            purl = f"/api/retention/endpoints/{prod['id']}/redis/delete"
            pbody = {**real, "max_keys": 5}
            res = b.post(purl, pbody)
            assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
            res = b.post(purl, {**pbody, "reason": "Clear stale cache keys"})
            assert res.status_code == 202, res.text
            assert res.json()["approval"]["required"] == 2  # dual by default
            rid = res.json()["approval"]["id"]
            det = _ok(b.get(f"/api/approvals/{rid}"))
            assert det["kind"] == "redis_bulk_delete"
            assert det["plan"] == {
                "op": "redis_delete",
                "redis_db": DB,
                "match": "old:*",
                "max_keys": 5,
            }
            for br in (x, y):
                _ok(br.post(f"/api/approvals/{rid}/approve", {}))
            assert "changed" in _msg(b.post(purl, {**real, "max_keys": 6, "approval_id": rid}))
            assert _ok(b.post(purl, {**pbody, "approval_id": rid}))["deleted"] == 5
            assert "used" in _msg(b.post(purl, {**pbody, "approval_id": rid}))
        with Session(engine) as s:
            ev = s.scalars(
                select(AuditEvent).where(AuditEvent.action == "retention.redis.delete")
                .order_by(AuditEvent.id.desc())
            ).first()  # fmt: skip
            assert ev is not None and ev.outcome == "success" and ev.detail["deleted"] == 5
    finally:
        r.flushdb()
        r.close()


def test_policy_approval(engine: Any, worker: None) -> None:  # noqa: F811
    """On production a policy's definition is approved (D-099): saved paused, activated with
    the approval, paused again by any change to what it does."""
    db = f"dc13c_{uuid.uuid4().hex[:6]}"
    with _pg("pg17") as c:
        c.execute(f"CREATE DATABASE {db}")
    try:
        with _pg("pg17", db) as c:
            _monthly(c, "ev", ["2024-01", "2024-02"])
        _, admin = make(engine, "admin")
        _, approver = make(engine, "admin")
        with Browser() as b, Browser() as ap:
            signed_in(b, admin)
            signed_in(ap, approver)
            prod = _pg_ep(b, "pg17", db, production=True)
            body = {"endpoint_id": prod["id"], "schema_name": "public", "keep_days": 365,
                    "name": "ev", "table": "ev"}  # fmt: skip
            res = b.post("/api/retention/policies", body)
            assert res.status_code == 409
            pol = _ok(
                b.post("/api/retention/policies", {**body, "reason": "Archive old events"}), 201
            )
            assert pol["status"] == "paused" and pol["needs_approval"] == "single"
            url = f"/api/retention/policies/{pol['id']}"
            assert "isn't approved" in _msg(b.post(f"{url}/resume", {}))
            out = _ok(b.post(f"{url}/run", {}))
            assert out["state"] == "refused" and "isn't approved" in out["error"]
            req = next(
                q
                for q in _ok(b.get("/api/approvals?state=open"))
                if q["kind"] == "retention_change"
            )
            det = _ok(b.get(f"/api/approvals/{req['id']}"))
            assert det["plan"]["policy"] == pol["id"] and det["plan"]["keep_days"] == 365
            assert "not approved" in _msg(b.post(f"{url}/activate", {"approval_id": req["id"]}))
            _ok(ap.post(f"/api/approvals/{req['id']}/approve", {}))
            assert "not found" in _msg(ap.post(f"{url}/activate", {"approval_id": req["id"]}))
            pol = _ok(b.post(f"{url}/activate", {"approval_id": req["id"]}))
            assert pol["status"] == "active" and pol["needs_approval"] is None
            assert _ok(b.post(f"{url}/run", {}))["state"] == "succeeded"
            # A rename needs nothing; keeping less data needs a new approval and pauses it.
            assert _ok(b.patch(url, {"name": "events"}))["status"] == "active"
            res = b.patch(url, {"keep_days": 200})
            assert res.status_code == 409
            pol = _ok(b.patch(url, {"keep_days": 200, "reason": "Keep less"}))
            assert pol["status"] == "paused" and pol["needs_approval"] == "single"
            assert _ok(b.post(f"{url}/run", {}))["state"] == "refused"
    finally:
        with _pg("pg17") as c:
            c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
