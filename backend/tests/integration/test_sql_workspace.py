"""SQL workspace (Phase 8a) against disposable PostgreSQL 14 and ClickHouse 26.5."""

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import sql_workspace as sw
from app.adapters.base import ProbeError
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.sql_tasks import SqlCancelTask, SqlPurgeTask, SqlQueryTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

REF = {"project": "datacore", "environment": "dev", "path": "/sql", "key": "PASSWORD"}


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/sql/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip(n)}/32" for n in ("pg14", "ch")],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    tasks = {"datacore.sql.query": SqlQueryTask, "datacore.sql.cancel": SqlCancelTask}

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


@pytest.fixture(scope="module")
def pg_data() -> None:
    with psycopg.connect(
        host=host("pg14"), user="probe", password=TPW, dbname="postgres", autocommit=True
    ) as c:
        c.execute("DROP TABLE IF EXISTS dc8_orders")
        c.execute("CREATE TABLE dc8_orders (id int PRIMARY KEY, note text, payload bytea)")
        c.execute(
            "INSERT INTO dc8_orders SELECT g, repeat('x', g * 100), '\\xff00'::bytea"
            " FROM generate_series(1, 60) g"
        )


def _ep(b: Browser, engine_: str, *, production: bool = False) -> dict[str, Any]:
    env = _env(b, is_production=production)
    pg = engine_ == "postgresql"
    return _endpoint(
        b,
        _cluster(b, env["id"], engine_)["id"],
        host=host("pg14" if pg else "ch"),
        port=5432 if pg else 8123,
        username="probe",
        secret_ref=REF,
        database="postgres" if pg else None,
    )


def _runner(b: Browser, ep: dict[str, Any]) -> Any:
    def run(sql: str, code: int = 200, **extra: Any) -> Any:
        res = b.post("/api/sql/queries", {"endpoint_id": ep["id"], "sql": sql, **extra})
        assert res.status_code == code, (sql, res.text)
        return res.json()

    return run


def _msg(res: Any) -> str:
    return str(res["error"]["message"])


def _audit(engine: Any, ep: dict[str, Any]) -> list[AuditEvent]:  # noqa: F811
    with Session(engine) as s:
        return list(
            s.execute(
                select(AuditEvent).where(
                    AuditEvent.target == f"endpoint:{ep['id']}", AuditEvent.action == "sql.query"
                )
            ).scalars()
        )


def test_postgres(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, editor = make(engine, "editor")
    with Browser() as b:
        signed_in(b, admin)
        ep = _ep(b, "postgresql")
    with Browser() as b:
        signed_in(b, editor)
        listed = next(e for e in _ok(b.get("/api/sql/endpoints")) if e["id"] == ep["id"])
        assert listed["can_query"] is True and listed["engine"] == "postgresql"
        run = _runner(b, ep)

        r = run("SELECT id, note, payload FROM dc8_orders WHERE id <= 3 ORDER BY id")
        assert [c["name"] for c in r["columns"]] == ["id", "note", "payload"]
        assert r["columns"][0]["type"] == "int4"
        assert r["rows"][0][0] == 1 and r["rows"][0][1] == "x" * 100
        assert r["rows"][0][2].startswith("base64:")  # binary shown safely
        assert r["truncated"] is False and r["row_count"] == 3

        r = run("SELECT * FROM dc8_orders ORDER BY id", row_limit=10)
        assert r["row_count"] == 10 and r["truncated"] is True
        long = run("SELECT repeat('y', 10000) AS v")["rows"][0][0]
        assert len(long) == sw.CELL_LIMIT + 1 and long.endswith("…")
        assert run("SELECT '%' AS p, $$a;b$$ AS q")["rows"] == [["%", "a;b"]]
        assert run("EXPLAIN SELECT 1")["columns"][0]["name"] == "QUERY PLAN"

        # Writes never run: refused by the guard, or by the read-only transaction.
        for sql in (
            "INSERT INTO dc8_orders VALUES (99)",
            "DELETE FROM dc8_orders",
            "DO $$BEGIN END$$",
        ):
            assert "Only reading queries" in _msg(run(sql, 400))
        assert "read-only transaction" in _msg(
            run("WITH x AS (DELETE FROM dc8_orders RETURNING 1) SELECT * FROM x", 400)
        )
        assert "multiple commands" in _msg(run("SELECT 1; DELETE FROM dc8_orders", 400))
        assert "does not exist" in _msg(run("SELECT * FROM dc8_missing", 400))
        timed = run("SELECT pg_sleep(5)", 400, timeout_seconds=1)
        assert "longer than 1 s" in _msg(timed)
        with psycopg.connect(host=host("pg14"), user="probe", password=TPW, dbname="postgres") as c:
            assert c.execute("SELECT count(*) FROM dc8_orders").fetchone() == (60,)

        b.post("/api/sql/queries", {"endpoint_id": ep["id"], "sql": "x", "row_limit": 0})
        assert (
            b.post(
                "/api/sql/queries", {"endpoint_id": ep["id"], "sql": "SELECT 1", "row_limit": 10001}
            ).status_code
            == 422
        )
        assert "20 KB" in _msg(run("SELECT 1 -- " + "z" * 21000, 400))
        qid = "5f0f0000-0000-4000-8000-0000000000a1"
        assert run("SELECT 1", query_id=qid)["query_id"] == qid
        assert "already used" in _msg(run("SELECT 1", 400, query_id=qid))

        hist = _ok(b.get("/api/sql/history", params={"endpoint_id": ep["id"]}))
        states = {h["state"] for h in hist}
        assert {"succeeded", "failed"} <= states
        assert hist[0]["started_at"] >= hist[-1]["started_at"]
        assert any(h["query_text"].startswith("SELECT pg_sleep") for h in hist)

    _, admin2 = make(engine, "admin")
    with Browser() as b:  # someone else's history stays private, even from Admins
        signed_in(b, admin2)
        assert not [h for h in _ok(b.get("/api/sql/history")) if h["endpoint_id"] == ep["id"]]

    events = _audit(engine, ep)
    assert any(
        e.outcome == "success" and e.detail and e.detail["query"].startswith("SELECT id, note")
        for e in events
    )
    assert any(
        e.outcome == "failure" and e.detail and e.detail["statement"] is None for e in events
    )
    assert TPW not in str([e.detail for e in events])
    assert "x" * 100 not in str([e.detail for e in events])  # results are never stored


def test_cancel(engine: Any, worker: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, other = make(engine, "editor")
    with Browser() as b:
        signed_in(b, admin)
        eps = {e: _ep(b, e) for e in ("postgresql", "clickhouse")}
        slow = {
            "postgresql": "SELECT pg_sleep(30)",
            "clickhouse": "SELECT sum(number) FROM numbers_mt(1000000000000)",
        }
        for engine_, ep in eps.items():
            out: dict[str, Any] = {}

            def go(
                ep: dict[str, Any] = ep, engine_: str = engine_, out: dict[str, Any] = out
            ) -> None:
                out["res"] = b.post(
                    "/api/sql/queries",
                    {"endpoint_id": ep["id"], "sql": slow[engine_], "timeout_seconds": 60},
                )

            t = threading.Thread(target=go)
            t.start()
            deadline, qid = time.time() + 20, None
            while qid is None:
                assert time.time() < deadline, "query never started"
                time.sleep(0.5)
                running = [
                    h
                    for h in _ok(b.get("/api/sql/history", params={"endpoint_id": ep["id"]}))
                    if h["state"] == "running"
                ]
                qid = running[0]["id"] if running else None
            time.sleep(1.5)  # let it reach the server
            if engine_ == "postgresql":  # someone else can't cancel it
                with Browser() as b2:
                    signed_in(b2, other)
                    assert b2.post(f"/api/sql/queries/{qid}/cancel").status_code == 404
            assert "Cancel sent" in _ok(b.post(f"/api/sql/queries/{qid}/cancel"))["message"]
            t.join(30)
            assert out["res"].status_code == 400 and "cancelled" in _msg(out["res"].json()), (
                engine_,
                out["res"].text,
            )
            h = next(
                x
                for x in _ok(b.get("/api/sql/history", params={"endpoint_id": ep["id"]}))
                if x["id"] == qid
            )
            assert h["state"] == "cancelled"
            assert "already finished" in _msg(b.post(f"/api/sql/queries/{qid}/cancel").json())


def test_clickhouse(engine: Any, worker: None) -> None:  # noqa: F811
    _, editor = make(engine, "editor")
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        ep = _ep(b, "clickhouse")
    with Browser() as b:
        signed_in(b, editor)
        run = _runner(b, ep)
        r = run("SELECT number, toString(number) AS s FROM numbers(100)", row_limit=10)
        assert r["row_count"] == 10 and r["truncated"] is True
        assert [c["type"] for c in r["columns"]] == ["UInt64", "String"]
        assert run("SELECT 'SETTINGS' AS `format`")["rows"] == [["SETTINGS"]]
        assert run("SHOW DATABASES")["row_count"] >= 1
        assert run("SELECT name FROM system.tables LIMIT 1", database="system")["row_count"] == 1
        for sql, words in (
            ("SELECT 1 SETTINGS max_result_rows = 1000000", "SETTINGS isn't allowed"),
            ("SELECT 1 FORMAT JSON", "FORMAT isn't allowed"),
            (
                "SELECT * FROM url('http://example.invalid/x', CSV, 'a String')",
                "url() reaches outside",
            ),
            ("SELECT * FROM remote('x', system.one)", "remote() reaches outside"),
            ("INSERT INTO t VALUES (1)", "Only reading queries"),
            ("CREATE TABLE t (a Int8) ENGINE = Memory", "Only reading queries"),
            ("SELECT 1; SELECT 2", "Multi-statements"),
        ):
            assert words in _msg(run(sql, 400)), sql
        timed = run("SELECT sum(number) FROM numbers_mt(1000000000000)", 400, timeout_seconds=1)
        assert "longer than 1 s" in _msg(timed)


def test_permissions(engine: Any, worker: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, editor = make(engine, "editor")
    viewer_id, viewer = make(engine, "viewer")
    with Browser() as b:
        signed_in(b, admin)
        ep = _ep(b, "postgresql")
        prod = _ep(b, "postgresql", production=True)
        assert _runner(b, prod)("SELECT 1")["rows"] == [[1]]  # Admins hold the production grant
    with Browser() as b:
        signed_in(b, editor)
        listed = {e["id"]: e for e in _ok(b.get("/api/sql/endpoints"))}
        assert listed[prod["id"]]["can_query"] is False and listed[ep["id"]]["can_query"] is True
        _runner(b, prod)("SELECT 1", 403)
    with Browser() as b:
        signed_in(b, viewer)  # viewers don't get the SQL workspace by default
        assert not [e for e in _ok(b.get("/api/sql/endpoints")) if e["id"] == ep["id"]]
        _runner(b, ep)("SELECT 1", 403)

    replies: list[dict[str, Any]] = []
    orig = rpc.reply
    rpc.reply = lambda _s, _id, body: replies.append(body)  # type: ignore[assignment]
    try:
        SqlQueryTask().run(
            {
                "job_id": "5f0f0000-0000-4000-8000-000000000081",
                "actor_id": viewer_id,
                "actor_kind": "employee",
                "endpoint_id": ep["id"],
                "sql": "SELECT 1",
                "row_limit": 10,
                "timeout": 5,
            }
        )
    finally:
        rpc.reply = orig  # type: ignore[assignment]
    assert replies[-1]["code"] == "forbidden"
    assert SqlPurgeTask().run({"actor_kind": "system"})["deleted"] >= 0
    with pytest.raises(PermissionError):
        SqlPurgeTask().run({"actor_kind": "employee", "actor_id": viewer_id})


def test_units() -> None:
    ok = (
        ("postgresql", "  -- DELETE\n /* DROP /* nested */ */ select 1"),
        ("postgresql", "WITH a AS (SELECT 'x;DELETE') SELECT * FROM a"),
        ("postgresql", "SELECT $tag$ DELETE $tag$, E'it\\'s'"),
        ("postgresql", "TABLE dc8_orders"),
        ("clickhouse", "SELECT 'SETTINGS', \"format\", `url` FROM t"),
        ("clickhouse", "# comment\nDESCRIBE TABLE system.one"),
        ("clickhouse", "SELECT urlx(1), my_url (2)"),
    )
    for engine_, sql in ok:
        sw.check_query(sql, engine_)
    bad = (
        ("clickhouse", "SELECT `url`(1) FROM t"),  # a quoted name still calls it (KI-144)
        ("postgresql", "UPDATE t SET a = 1"),
        ("postgresql", "COPY t TO STDOUT"),
        ("postgresql", "CALL p()"),
        ("postgresql", "SET search_path = x"),
        ("postgresql", "BEGIN"),
        ("postgresql", "-- only a comment"),
        ("postgresql", "SELECT 'open"),
        ("postgresql", "SELECT $x$ open"),
        ("clickhouse", "SELECT * FROM S3('x')"),
        ("clickhouse", "SELECT * FROM file ('x')"),
        ("clickhouse", "SELECT 1 INTO OUTFILE 'x'"),
        ("clickhouse", "OPTIMIZE TABLE t"),
        ("clickhouse", "SYSTEM FLUSH LOGS"),
    )
    for engine_, sql in bad:
        with pytest.raises(ProbeError):
            sw.check_query(sql, engine_)
    assert sw.cell(b"abc") == "abc" and sw.cell(b"\xff").startswith("base64:")
    assert sw.cell(float("nan")) == "nan" and sw.cell({"a": 1}) == '{"a": 1}'
    got = sw.collect(iter([[1]] * 5), 3)
    assert len(got.rows) == 3 and got.truncated
    assert not sw.collect(iter([[1]] * 3), 3).truncated
