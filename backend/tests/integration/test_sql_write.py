"""SQL workspace writes (Phase 8b) against disposable PostgreSQL 14 and ClickHouse 26.5."""

import time
import uuid
from typing import Any

import clickhouse_connect
import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import sql_workspace as sw
from app.adapters.base import ProbeError
from app.core import rpc
from app.modules.audit.models import AuditEvent
from app.modules.sql import plan
from app.workers.sql_tasks import SqlQueryTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_sql_workspace import REF, worker  # noqa: F401

pytestmark = pytest.mark.integration


def _pg() -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=host("pg14"), user="probe", password=TPW, dbname="postgres", autocommit=True
    )


@pytest.fixture
def items() -> None:
    with _pg() as c:
        c.execute("DROP TABLE IF EXISTS dc8w_items, dc8w_new")
        c.execute("CREATE TABLE dc8w_items (id int PRIMARY KEY, n int NOT NULL DEFAULT 0)")
        c.execute("INSERT INTO dc8w_items SELECT g, 0 FROM generate_series(1, 5) g")


def _ep(
    b: Browser, engine_: str, *, production: bool = False, manage: bool = True
) -> dict[str, Any]:
    env = _env(b, is_production=production)
    pg = engine_ == "postgresql"
    extra = {"manage_username": "probe", "manage_secret_ref": REF} if manage else {}
    return _endpoint(
        b,
        _cluster(b, env["id"], engine_)["id"],
        host=host("pg14" if pg else "ch"),
        port=5432 if pg else 8123,
        username="probe",
        secret_ref=REF,
        database="postgres" if pg else None,
        **extra,
    )


class Writer:
    def __init__(self, b: Browser, ep: dict[str, Any]) -> None:
        self.b, self.ep = b, ep

    def preview(self, sql: str, code: int = 200, **extra: Any) -> Any:
        res = self.b.post(
            "/api/sql/write/preview", {"endpoint_id": self.ep["id"], "sql": sql, **extra}
        )
        assert res.status_code == code, (sql, res.text)
        return res.json()

    def execute(
        self, sql: str, code: int = 200, *, confirm: str | None = None, **extra: Any
    ) -> Any:
        p = self.preview(sql, **{k: v for k, v in extra.items() if k == "database"})
        body = {
            "endpoint_id": self.ep["id"],
            "sql": sql,
            "mode": "write",
            "plan_token": p["plan_token"],
            "confirm": p["confirm_phrase"] if confirm is None else confirm,
            **extra,
        }
        res = self.b.post("/api/sql/queries", body)
        assert res.status_code == code, (sql, res.text)
        return res.json()


def _msg(res: Any) -> str:
    return str(res["error"]["message"])


def _n(id_: int) -> int:
    with _pg() as c:
        row = c.execute("SELECT n FROM dc8w_items WHERE id = %s", (id_,)).fetchone()
        return int(row[0]) if row else -1


def test_postgres_writes(engine: Any, worker: None, items: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        ep = _ep(b, "postgresql")
        listed = next(e for e in _ok(b.get("/api/sql/endpoints")) if e["id"] == ep["id"])
        assert listed["can_write"] is True and listed["write_blocked"] is None
        w = Writer(b, ep)

        sql = "UPDATE dc8w_items SET n = 7 WHERE id = 1"
        p = w.preview(sql)
        assert p["statement"] == "UPDATE" and p["destructive"] is False
        assert p["confirm_phrase"] == "UPDATE" and p["transactional"] is True
        # The confirmation is bound to the exact statement, and needs the right phrase.
        base = {"endpoint_id": ep["id"], "mode": "write", "confirm": "UPDATE"}
        assert "Preview the statement again" in _msg(
            b.post("/api/sql/queries", {**base, "sql": sql}).json()
        )
        other = "UPDATE dc8w_items SET n = 8 WHERE id = 1"
        assert "Preview the statement again" in _msg(
            b.post("/api/sql/queries", {**base, "sql": other, "plan_token": p["plan_token"]}).json()
        )
        assert "doesn't match" in _msg(w.execute(sql, 400, confirm="update"))
        assert _n(1) == 0
        r = w.execute(sql)
        assert r["affected_rows"] == 1 and r["statement"] == "UPDATE" and _n(1) == 7

        r = w.execute("INSERT INTO dc8w_items VALUES (10, 1), (11, 2) RETURNING id")
        assert r["affected_rows"] == 2 and r["rows"] == [[10], [11]]
        dup = w.execute("INSERT INTO dc8w_items VALUES (10, 1)", 400)
        assert "Nothing was changed" in _msg(dup)

        slow = "UPDATE dc8w_items SET n = 99 WHERE pg_sleep(3) IS NOT NULL"
        assert "rolled back" in _msg(w.execute(slow, 400, timeout_seconds=1))
        assert _n(2) == 0

        everything = "DELETE FROM dc8w_items"
        p = w.preview(everything)
        assert p["destructive"] is True and "every row" in p["reasons"][0]
        assert p["confirm_phrase"] == f"DELETE in {p['environment_name']}"
        assert "doesn't match" in _msg(w.execute(everything, 400, confirm="DELETE"))
        assert w.execute(everything)["affected_rows"] == 7

        assert w.preview("CREATE TABLE dc8w_new (a int)")["statement"] == "CREATE TABLE"
        w.execute("CREATE TABLE dc8w_new (a int)")
        drop = w.preview("DROP TABLE dc8w_new")
        assert drop["destructive"] is True and drop["statement"] == "DROP TABLE"
        w.execute("DROP TABLE dc8w_new")

        for refused_sql in (
            "GRANT SELECT ON dc8w_items TO PUBLIC",
            "CREATE ROLE dc8w_r",
            "ALTER USER probe WITH PASSWORD 'x'",
            "COPY dc8w_items TO '/tmp/x'",
            "BEGIN",
            "SET search_path = x",
            "DO $$BEGIN END$$",
        ):
            w.preview(refused_sql, 400)

        hist = [h for h in _ok(b.get("/api/sql/history", params={"endpoint_id": ep["id"]}))]
        assert {h["mode"] for h in hist} == {"write"}
        assert any(h["state"] == "failed" for h in hist)

    with Session(engine) as s:
        events = list(
            s.execute(
                select(AuditEvent).where(
                    AuditEvent.target == f"endpoint:{ep['id']}", AuditEvent.action == "sql.write"
                )
            ).scalars()
        )
    ok = [e for e in events if e.outcome == "success"]
    assert any(e.detail and e.detail["query"] == sql and e.detail["affected_rows"] == 1 for e in ok)
    assert any(e.detail and e.detail["destructive"] for e in ok)
    assert TPW not in str([e.detail for e in events])


def test_clickhouse_writes(engine: Any, worker: None) -> None:  # noqa: F811
    db = f"dc8w_{uuid.uuid4().hex[:6]}"
    _, admin = make(engine, "admin")
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    try:
        with Browser() as b:
            signed_in(b, admin)
            w = Writer(b, _ep(b, "clickhouse"))
            assert w.preview("SELECT 1 FROM system.one")["transactional"] is False
            w.execute(f"CREATE DATABASE {db}")
            w.execute(f"CREATE TABLE {db}.t (a UInt32) ENGINE = MergeTree ORDER BY a")
            r = w.execute(f"INSERT INTO {db}.t SELECT number FROM numbers(10)")  # noqa: S608 (random test database name)
            assert r["affected_rows"] == 10
            assert ch.command(f"SELECT count() FROM {db}.t") == 10  # noqa: S608
            p = w.preview(f"ALTER TABLE {db}.t DELETE WHERE a < 5")
            assert p["destructive"] is True and p["statement"] == "ALTER TABLE"
            w.execute(f"ALTER TABLE {db}.t DELETE WHERE a < 5 ")  # mutation queued
            for refused_sql in (
                "INSERT INTO FUNCTION url('http://example.invalid/', CSV, 'a UInt32') SELECT 1",
                f"INSERT INTO {db}.t SETTINGS async_insert = 1 VALUES (1)",  # noqa: S608
                "CREATE USER dc8w_u",
                "GRANT SELECT ON *.* TO default",
                "SYSTEM SHUTDOWN",
                "KILL QUERY WHERE 1",
            ):
                w.preview(refused_sql, 400)
            w.execute(f"DROP DATABASE {db}")
            time.sleep(0.2)
            assert ch.command(f"EXISTS DATABASE {db}") == 0
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {db}")
        ch.close()


def test_write_blocked(engine: Any, worker: None, items: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    editor_id, editor = make(engine, "editor")
    with Browser() as b:
        signed_in(b, admin)
        ro = _ep(b, "postgresql", manage=False)
        prod = _ep(b, "postgresql", production=True)
        ep = _ep(b, "postgresql")
        listed = {e["id"]: e for e in _ok(b.get("/api/sql/endpoints"))}
        assert "no management login" in listed[ro["id"]]["write_blocked"]
        assert listed[prod["id"]]["write_blocked"] is None
        assert listed[prod["id"]]["write_approval"] == "single"
        assert listed[ep["id"]]["write_approval"] == "none"
        assert "no management login" in _msg(Writer(b, ro).preview("DELETE FROM x", 400))
        assert Writer(b, prod).preview("DELETE FROM x")["approval"] == {
            "kind": "sql_destructive",
            "mode": "dual",
        }
        token = Writer(b, ep).preview("UPDATE dc8w_items SET n = 1 WHERE id = 3")["plan_token"]
    with Browser() as b:
        signed_in(b, editor)  # writes are Admin-only
        listed = {e["id"]: e for e in _ok(b.get("/api/sql/endpoints"))}
        assert listed[ep["id"]]["can_write"] is False and listed[ep["id"]]["write_blocked"] is None
        Writer(b, ep).preview("UPDATE dc8w_items SET n = 1 WHERE id = 3", 403)

    # The worker checks again: an Editor holding an Admin's token is refused.
    replies: list[dict[str, Any]] = []
    orig = rpc.reply
    rpc.reply = lambda _s, _id, body: replies.append(body)  # type: ignore[assignment]
    try:
        SqlQueryTask().run(
            {
                "job_id": str(uuid.uuid4()),
                "actor_id": editor_id,
                "actor_kind": "employee",
                "endpoint_id": ep["id"],
                "sql": "UPDATE dc8w_items SET n = 1 WHERE id = 3",
                "row_limit": 10,
                "timeout": 5,
                "mode": "write",
                "plan": token,
                "confirm": "UPDATE",
            }
        )
    finally:
        rpc.reply = orig  # type: ignore[assignment]
    assert replies[-1]["code"] == "forbidden" and _n(3) == 0


def test_units() -> None:
    cw = sw.check_write
    assert cw("update t set a = 1 where id = 2", "postgresql").destructive is False
    assert cw("UPDATE t SET a = 1", "postgresql").destructive is True
    assert cw("TRUNCATE t", "postgresql").destructive is True
    assert cw("ALTER TABLE t DROP COLUMN a", "postgresql").destructive is True
    assert cw("ALTER TABLE t ADD COLUMN b int", "postgresql").destructive is False
    assert cw("-- WHERE\nDELETE FROM t", "postgresql").destructive is True  # comment ignored
    assert cw("DELETE FROM t WHERE 'WHERE' = 'x'", "postgresql").destructive is False
    with pytest.raises(ProbeError):
        cw("ALTER ROW POLICY p ON t", "clickhouse")
    actor, ep = uuid.uuid4(), uuid.uuid4()
    tok = plan.issue("k" * 40, actor, ep, "db", "SELECT 1")
    assert plan.valid("k" * 40, tok, actor, ep, "db", "SELECT 1")
    assert not plan.valid("k" * 40, tok, actor, ep, "db", "SELECT 2")
    assert not plan.valid("k" * 40, tok, uuid.uuid4(), ep, "db", "SELECT 1")
    assert not plan.valid("k" * 40, tok, actor, ep, None, "SELECT 1")
    assert not plan.valid("j" * 40, tok, actor, ep, "db", "SELECT 1")
    assert not plan.valid("k" * 40, "1." + tok.split(".")[1], actor, ep, "db", "SELECT 1")
    assert plan.phrase("DROP TABLE", True, "UAT") == "DROP TABLE in UAT"
