"""Data transfers (Phase 9a) between disposable PostgreSQL 14 → 17 and ClickHouse databases."""
# ruff: noqa: S608  (SQL against random disposable test databases)

import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import clickhouse_connect
import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import transfer_engine as te
from app.adapters.base import ProbeError
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.modules.transfers import plan as plans
from app.modules.transfers.models import Transfer
from app.workers import transfer_tasks
from app.workers.celery_app import celery_app
from app.workers.transfer_tasks import TransferPreviewTask, TransferRunTask, TransferTablesTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

REF = {"project": "datacore", "environment": "dev", "path": "/tr", "key": "PASSWORD"}
SRC_DB, DST_DB = "dc9_src", "dc9_dst"


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/tr/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip(n)}/32" for n in ("pg14", "pg17", "ch")],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    tasks = {
        "datacore.transfer.preview": TransferPreviewTask,
        "datacore.transfer.tables": TransferTablesTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    def send_task(name: str, args: list[Any]) -> None:
        assert name == "datacore.transfer.run"
        threading.Thread(target=TransferRunTask().run, args=(args[0],), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    monkeypatch.setattr(celery_app, "send_task", send_task)
    monkeypatch.setattr(transfer_tasks.time, "sleep", lambda _s: None)  # no retry back-off
    yield
    secrets._provider = None


def _pg(name: str, db: str = "postgres") -> psycopg.Connection[Any]:
    return psycopg.connect(host=host(name), user="probe", password=TPW, dbname=db, autocommit=True)


@pytest.fixture
def pg_data() -> None:
    for name, db in (("pg14", SRC_DB), ("pg17", DST_DB)):
        with _pg(name) as c:
            c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
            c.execute(f"CREATE DATABASE {db}")
    with _pg("pg14", SRC_DB) as c:
        c.execute("CREATE TYPE mood AS ENUM ('ok', 'meh')")
        c.execute(
            "CREATE TABLE items (id int PRIMARY KEY, name text NOT NULL, price numeric(10,2),"
            " tags text[], meta jsonb, created timestamptz, blob bytea,"
            " twice int GENERATED ALWAYS AS (id * 2) STORED)"
        )
        c.execute("CREATE INDEX items_name ON items (name)")
        c.execute(
            "INSERT INTO items (id, name, price, tags, meta, created, blob)"
            " SELECT g, 'item ' || g, g * 1.25, ARRAY['a', 'b''c', E'tab\\there'],"
            " jsonb_build_object('g', g, 'q', 'x\"y'),"
            " '2026-01-01'::timestamptz + g * interval '1 min',"
            " decode(lpad(to_hex(g), 8, '0'), 'hex') FROM generate_series(1, 2500) g"
        )
        c.execute("CREATE TABLE events (id int, kind text)")
        c.execute(
            "INSERT INTO events SELECT g, CASE WHEN g % 2 = 0 THEN 'a' ELSE NULL END"
            " FROM generate_series(1, 1200) g"
        )
        c.execute("CREATE TABLE moods (id int PRIMARY KEY, m mood)")


def _endpoints(
    b: Browser, engine_: str, *, production: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    env = _env(b, is_production=production)
    pg = engine_ == "postgresql"
    cl = _cluster(b, env["id"], engine_)["id"]
    src = _endpoint(
        b, cl, host=host("pg14" if pg else "ch"), port=5432 if pg else 8123,
        username="probe", secret_ref=REF, database=SRC_DB if pg else None,
    )  # fmt: skip
    dst = _endpoint(
        b, cl, host=host("pg17" if pg else "ch"), port=5432 if pg else 8123,
        username="probe", secret_ref=REF, database=DST_DB if pg else None,
        manage_username="probe", manage_secret_ref=REF,
    )  # fmt: skip
    return src, dst


def _plan(
    src: dict[str, Any], dst: dict[str, Any], tables: list[dict[str, Any]], **kw: Any
) -> dict[str, Any]:
    return {
        "source_endpoint_id": src["id"],
        "target_endpoint_id": dst["id"],
        "tables": tables,
        "batch_size": 300,
        **kw,
    }


def _preview(b: Browser, plan: dict[str, Any], code: int = 200) -> Any:
    res = b.post("/api/transfers/preview", plan)
    assert res.status_code == code, res.text
    return res.json()


def _start(b: Browser, plan: dict[str, Any], confirm: str | None = None) -> dict[str, Any]:
    p = _preview(b, plan)
    assert p["startable"], p["tables"]
    res = b.post(
        "/api/transfers",
        {"plan": plan, "plan_token": p["plan_token"], "confirm": confirm or p["confirm_phrase"]},
    )
    assert res.status_code == 202, res.text
    return dict(res.json())


def _wait(
    b: Browser, tid: str, states: tuple[str, ...] = ("succeeded", "failed", "cancelled")
) -> dict[str, Any]:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        t = _ok(b.get(f"/api/transfers/{tid}"))
        if t["state"] in states:
            return dict(t)
        time.sleep(0.2)
    raise AssertionError(f"transfer {tid} did not finish: {t}")


def _msg(res: Any) -> str:
    return str(res.json()["error"]["message"])


def test_postgres_transfer(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        eps = {e["id"]: e for e in _ok(b.get("/api/transfers/endpoints"))}
        assert eps[dst["id"]]["can_target"] and not eps[src["id"]]["can_target"]
        assert "management login" in eps[src["id"]]["blocked"]
        listed = _ok(b.get("/api/transfers/source-tables", params={"endpoint_id": src["id"]}))
        assert listed["database"] == SRC_DB
        assert {t["name"] for t in listed["tables"]} >= {"items", "events", "moods"}

        tables = [
            {"name": "items", "where": "id <= 2000"},
            {"name": "events"},
            {"name": "moods"},
        ]
        p = _preview(b, _plan(src, dst, tables))
        by = {t["table"]: t for t in p["tables"]}
        assert p["startable"] is False and p["plan_token"] is None
        assert "Type mood doesn't exist" in by["public.moods"]["issues"][0]
        assert by["public.items"]["action"] == "create and copy" and by["public.items"]["resumable"]
        assert by["public.items"]["source_rows"] == 2000 and by["public.items"]["key"] == ["id"]
        assert not by["public.events"]["resumable"] and by["public.events"]["source_rows"] == 1200

        plan = _plan(src, dst, tables[:2])
        res = b.post("/api/transfers", {"plan": plan, "plan_token": "1.x"})
        assert res.status_code == 400 and "Preview the transfer again" in _msg(res)
        # A token for one plan doesn't start another.
        token = _preview(b, plan)["plan_token"]
        other = _plan(src, dst, [{"name": "items", "where": "id <= 1999"}, {"name": "events"}])
        res = b.post("/api/transfers", {"plan": other, "plan_token": token})
        assert res.status_code == 400

        t = _wait(b, _start(b, plan)["id"])
        assert t["state"] == "succeeded", t
        assert t["validation"] == "passed" and t["rows_copied"] == 3200
        assert [x["validation"]["status"] for x in t["tables"]] == ["passed", "passed"]
        assert "1 index(es) created" in t["tables"][0]["notes"][0]

        with _pg("pg14", SRC_DB) as s, _pg("pg17", DST_DB) as d:
            q = (
                "SELECT id, name, price, tags, meta, created, blob, twice FROM items"
                " WHERE id <= 2000 ORDER BY id"
            )
            assert s.execute(q).fetchall() == d.execute(q).fetchall()
            assert d.execute("SELECT count(*), count(kind) FROM events").fetchone() == (1200, 600)
            assert d.execute("SELECT 1 FROM pg_indexes WHERE indexname = 'items_name'").fetchone()

        # Rows already there: refused unless the table says what to do.
        p = _preview(b, plan)
        assert any("already has rows" in i for i in p["tables"][0]["issues"])
        tables2 = [
            {"name": "items", "where": "id > 2000", "mode": "append"},
            {"name": "events", "mode": "replace"},
        ]
        plan2 = _plan(src, dst, tables2, content="data")
        p = _preview(b, plan2)
        assert p["confirm_phrase"] == f"REPLACE in {p['target_environment_name']}"
        assert any("deleted first" in w for w in p["tables"][1]["warnings"])
        res = b.post(
            "/api/transfers", {"plan": plan2, "plan_token": p["plan_token"], "confirm": "REPLACE"}
        )
        assert res.status_code == 400 and "doesn't match" in _msg(res)
        t = _wait(b, _start(b, plan2)["id"])
        assert t["state"] == "succeeded" and t["validation"] == "passed", t
        with _pg("pg17", DST_DB) as d:
            assert d.execute("SELECT count(*) FROM items").fetchone() == (2500,)
            assert d.execute("SELECT count(*) FROM events").fetchone() == (1200,)

        # Upsert updates rows in place.
        with _pg("pg14", SRC_DB) as s:
            s.execute("UPDATE items SET name = 'renamed' WHERE id <= 10")
        up = _plan(
            src,
            dst,
            [{"name": "items", "columns": ["id", "name"], "mode": "upsert"}],
            content="data",
        )
        t = _wait(b, _start(b, up)["id"])
        assert t["state"] == "succeeded", t
        with _pg("pg17", DST_DB) as d:
            assert d.execute("SELECT count(*) FROM items WHERE name = 'renamed'").fetchone() == (
                10,
            )
            assert d.execute("SELECT count(*) FROM items").fetchone() == (2500,)

        hist = _ok(b.get("/api/transfers"))
        assert len([h for h in hist if h["source_endpoint_id"] == src["id"]]) == 3

    with Session(engine) as s:
        actions = {
            e.action
            for e in s.execute(
                select(AuditEvent).where(AuditEvent.target == f"transfer:{t['id']}")
            ).scalars()
        }
        assert {"transfer.create", "transfer.run"} <= actions
        assert TPW not in str([e.detail for e in s.execute(select(AuditEvent)).scalars()])


def test_resume_retry_cancel(
    engine: Any,  # noqa: F811
    worker: None,
    pg_data: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin = make(engine, "admin")
    real = te.PgEngine.copy
    calls = {"n": 0}
    fail: dict[str, Any] = {
        "at": {2: psycopg.OperationalError("lost"), 6: psycopg.DataError("bad")}
    }

    def flaky(self: Any, *a: Any, **kw: Any) -> int:
        calls["n"] += 1
        exc = fail["at"].pop(calls["n"], None)
        if exc is not None:
            raise exc
        if fail.get("slow"):
            time.sleep(0.3)
        return int(real(self, *a, **kw))

    monkeypatch.setattr(te.PgEngine, "copy", flaky)
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        plan = _plan(src, dst, [{"name": "items"}], batch_size=100)
        t = _wait(b, _start(b, plan)["id"])
        # Batch 2 hit a lost connection and was retried; batch 6 failed for good.
        assert t["state"] == "failed" and "PostgreSQL" in t["error"], t
        assert t["tables"][0]["status"] == "started" and 0 < t["rows_copied"] < 2500
        t = b.post(f"/api/transfers/{t['id']}/resume", {}).json()
        t = _wait(b, t["id"])
        assert t["state"] == "succeeded" and t["validation"] == "passed", t
        assert t["rows_copied"] == 2500 and t["attempts"] == 2
        with _pg("pg17", DST_DB) as d:
            assert d.execute("SELECT count(*), count(DISTINCT id) FROM items").fetchone() == (
                2500,
                2500,
            )
        assert b.post(f"/api/transfers/{t['id']}/resume", {}).status_code == 400

        # Cancel between batches; resume finishes the rest.
        fail["slow"] = True
        with _pg("pg17", DST_DB) as d:
            d.execute("TRUNCATE items")
        replan = _plan(
            src, dst, [{"name": "items", "mode": "replace"}], batch_size=100, content="data"
        )
        tid = _start(b, replan)["id"]
        _wait(b, tid, ("running",))
        time.sleep(0.8)
        assert b.post(f"/api/transfers/{tid}/cancel", {}).status_code == 200
        t = _wait(b, tid)
        assert t["state"] == "cancelled" and 0 < t["rows_copied"] < 2500, t
        fail["slow"] = False
        b.post(f"/api/transfers/{tid}/resume", {})
        t = _wait(b, tid)
        assert t["state"] == "succeeded" and t["validation"] == "passed", t
        with _pg("pg17", DST_DB) as d:
            assert d.execute("SELECT count(*) FROM items").fetchone() == (2500,)


def test_clickhouse_transfer(engine: Any, worker: None) -> None:  # noqa: F811
    sdb, ddb = f"dc9s_{uuid.uuid4().hex[:6]}", f"dc9t_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    try:
        ch.command(f"CREATE DATABASE {sdb}")
        ch.command(f"CREATE DATABASE {ddb}")
        ch.command(
            f"CREATE TABLE {sdb}.t1 (id UInt64, s String, d DateTime64(3, 'UTC'),"
            " twice UInt64 MATERIALIZED id * 2) ENGINE = MergeTree ORDER BY id"
        )
        ch.command(
            f"INSERT INTO {sdb}.t1 (id, s, d)"
            " SELECT number, toString(number), now64() FROM numbers(2500)"
        )
        ch.command(f"CREATE TABLE {sdb}.t2 (k UInt32, v String) ENGINE = MergeTree ORDER BY k")
        ch.command(f"INSERT INTO {sdb}.t2 SELECT number % 700, toString(number) FROM numbers(3000)")
        ch.command(f"CREATE TABLE {sdb}.t3 (a UInt32) ENGINE = Log")
        ch.command(f"INSERT INTO {sdb}.t3 SELECT number FROM numbers(500)")
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            _, ep = _endpoints(b, "clickhouse")
            same = _plan(ep, ep, [{"name": "t1"}], source_database=sdb, target_database=sdb)
            assert "same table" in _preview(b, same)["tables"][0]["issues"][0]
            tables = [{"name": "t1", "where": "id < 2000"}, {"name": "t2"}, {"name": "t3"}]
            plan = _plan(ep, ep, tables, source_database=sdb, target_database=ddb, batch_size=100)
            p = _preview(b, plan)
            assert p["startable"], p["tables"]
            assert [t["resumable"] for t in p["tables"]] == [True, True, False]
            assert p["tables"][0]["columns"] == ["id", "s", "d"]  # MATERIALIZED isn't copied
            t = _wait(b, _start(b, plan)["id"])
            assert t["state"] == "succeeded" and t["validation"] == "passed", t
            assert ch.command(f"SELECT count() FROM {ddb}.t1") == 2000
            assert ch.command(f"SELECT sum(twice) FROM {ddb}.t1") == ch.command(
                f"SELECT sum(twice) FROM {sdb}.t1 WHERE id < 2000"
            )
            assert ch.query(f"SELECT count(), uniqExact(v) FROM {ddb}.t2").result_rows == [
                (3000, 3000)
            ]
            assert ch.command(f"SELECT count() FROM {ddb}.t3") == 500
            assert "MergeTree" in ch.command(
                f"SELECT engine FROM system.tables WHERE database = '{ddb}' AND name = 't1'"
            )

            up = _plan(
                ep,
                ep,
                [{"name": "t2", "mode": "upsert"}],
                source_database=sdb,
                target_database=ddb,
                content="data",
            )
            assert "Upsert isn't available" in _preview(b, up)["tables"][0]["issues"][0]
            again = _plan(
                ep,
                ep,
                [{"name": "t3", "mode": "replace"}],
                source_database=sdb,
                target_database=ddb,
                content="data",
            )
            t = _wait(b, _start(b, again)["id"])
            assert t["state"] == "succeeded" and ch.command(f"SELECT count() FROM {ddb}.t3") == 500
            bad = _plan(
                ep,
                ep,
                [{"name": "t1", "where": "id IN (SELECT * FROM url('http://x', CSV, 'a UInt8'))"}],
                source_database=sdb,
                target_database=ddb,
            )
            assert "url()" in _msg(b.post("/api/transfers/preview", bad))
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {sdb}")
        ch.command(f"DROP DATABASE IF EXISTS {ddb}")
        ch.close()


def test_transfer_permissions(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    editor_id, editor = make(engine, "editor")
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        psrc, pdst = _endpoints(b, "postgresql", production=True)
        # Production takes part since 13c: previews read, starting needs approval.
        for s_, d_ in ((psrc, dst), (src, pdst)):
            res = b.post("/api/transfers/preview", _plan(s_, d_, [{"name": "items"}]))
            assert res.status_code == 200, res.text
        assert "management login" in _msg(
            b.post("/api/transfers/preview", _plan(dst, src, [{"name": "items"}]))
        )
        for where in ("1=1; DROP TABLE items", "true) OR (1=1", "id > 1 ORDER BY 1", "id > 1 -- x"):
            res = b.post(
                "/api/transfers/preview", _plan(src, dst, [{"name": "items", "where": where}])
            )
            assert res.status_code == 400, where
        plan = _plan(src, dst, [{"name": "items"}])
        tid = _start(b, plan)["id"]
        _wait(b, tid)
    with Browser() as b:
        signed_in(b, editor)  # transfer.read only
        assert any(t["id"] == tid and not t["can_act"] for t in _ok(b.get("/api/transfers")))
        assert _ok(b.get(f"/api/transfers/{tid}"))["state"] == "succeeded"
        assert b.post("/api/transfers/preview", plan).status_code == 403
        assert b.post(f"/api/transfers/{tid}/resume", {}).status_code == 403
        assert _ok(b.get("/api/transfers/endpoints")) == []

    # The worker checks again: a queued transfer run by an Editor is refused.
    with Session(engine) as s:
        t = s.get(Transfer, uuid.UUID(tid))
        assert t is not None
        t.state, t.checkpoint = "queued", {}
        s.commit()
    TransferRunTask().run(
        {"job_id": tid, "actor_id": editor_id, "actor_kind": "employee", "transfer_id": tid}
    )
    with Session(engine) as s:
        t = s.get(Transfer, uuid.UUID(tid))
        assert t is not None and t.state == "failed" and "Not permitted" in (t.error or "")


def test_units() -> None:
    ok = ("id > 5", "name = 'a;b -- c'", "created >= now() - interval '1 day' AND (x IS NULL OR y)")
    for w in ok:
        te.check_filter(w, "postgresql")
    for w in (
        "a = 1; DELETE FROM t",
        "a = 1 /* x */",
        "(a = 1",
        "a = 1)",
        "a = 1 UNION SELECT 1",
        "1 LIMIT 1",
    ):
        with pytest.raises(ProbeError):
            te.check_filter(w, "postgresql")
    for w in ("a = 1 # c", "a IN (SELECT 1 FROM s3('x'))", "a = 1 SETTINGS max_threads = 1"):
        with pytest.raises(ProbeError):
            te.check_filter(w, "clickhouse")
    e1, e2 = uuid.uuid4(), uuid.uuid4()
    p = plans.TransferPlan.model_validate(
        {
            "source_endpoint_id": str(e1),
            "target_endpoint_id": str(e2),
            "tables": [{"name": "t", "mode": "replace"}],
        }
    )
    n = p.normalized("postgresql", "a", "b")
    assert n.tables[0].schema_name == "public" and n.replaces()
    assert plans.phrase(n, "UAT") == "REPLACE in UAT"
    schema_only = p.model_copy(update={"content": "schema"}).normalized("postgresql", "a", "b")
    assert schema_only.tables[0].mode == "empty_only" and plans.phrase(schema_only, "UAT") is None
    assert n.sha256() != p.normalized("postgresql", "a", "c").sha256()
    actor = uuid.uuid4()
    tok = plans.issue("k" * 40, actor, n.sha256())
    assert plans.valid("k" * 40, tok, actor, n.sha256())
    assert not plans.valid("k" * 40, tok, uuid.uuid4(), n.sha256())
    assert not plans.valid("k" * 40, tok, actor, "0" * 64)
    with pytest.raises(ValueError):
        plans.TransferPlan.model_validate(
            {
                "source_endpoint_id": str(e1),
                "target_endpoint_id": str(e2),
                "tables": [{"name": "t"}, {"name": "t"}],
            }
        )


def test_transfer_from_production_with_approval(
    engine: Any,  # noqa: F811
    worker: None,
    pg_data: None,
) -> None:
    """Production data going to a lower environment needs two approvals by default (13c)."""
    _, admin = make(engine, "admin")
    _, ap1 = make(engine, "admin")
    _, ap2 = make(engine, "admin")
    with Browser() as b, Browser() as x, Browser() as y:
        for br, who in ((b, admin), (x, ap1), (y, ap2)):
            signed_in(br, who)
        psrc, _ = _endpoints(b, "postgresql", production=True)
        _, dst = _endpoints(b, "postgresql")
        plan = _plan(psrc, dst, [{"name": "events"}])
        p = _preview(b, plan)
        start = {"plan": p["plan"], "plan_token": p["plan_token"]}
        res = b.post("/api/transfers", {**start, "confirm": p["confirm_phrase"]})
        assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
        res = b.post("/api/transfers", {**start, "reason": "Refresh staging events"})
        assert res.status_code == 202 and res.json()["approval"]["required"] == 2
        rid = res.json()["approval"]["id"]
        det = _ok(b.get(f"/api/approvals/{rid}"))
        assert det["kind"] == "transfer_to_lower" and det["plan"] == p["plan"]
        listed = {e["id"]: e for e in _ok(b.get("/api/transfers/endpoints"))}
        assert det["environment_id"] == listed[psrc["id"]]["environment_id"]  # source decides
        assert det["endpoint_id"] == psrc["id"]
        for br in (x, y):
            _ok(br.post(f"/api/approvals/{rid}/approve", {}))
        p = _preview(b, plan)  # a fresh preview token; the plan is the same
        run = {"plan": p["plan"], "plan_token": p["plan_token"], "approval_id": rid,
               "confirm": p["confirm_phrase"]}  # fmt: skip
        res = b.post("/api/transfers", run)
        assert res.status_code == 202, res.text
        t = _wait(b, res.json()["id"])
        assert t["state"] == "succeeded", t
        with _pg("pg17", DST_DB) as c:
            assert c.execute("SELECT count(*) FROM events").fetchone() == (1200,)
        assert _ok(b.get(f"/api/approvals/{rid}"))["state"] == "used"
        # Used once: starting again with it is refused at the API.
        res = b.post("/api/transfers", run)
        assert res.status_code == 400 and "used" in _msg(res)
    with Session(engine) as s:
        row = s.get(Transfer, uuid.UUID(t["id"]))
        assert row is not None and str(row.approval_id) == rid
