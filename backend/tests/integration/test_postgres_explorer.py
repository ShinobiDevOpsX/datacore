"""PostgreSQL explorer and monitoring against disposable PostgreSQL 14 and 17 (Phase 4a)."""

import contextlib
import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.postgres_catalog import OPS
from app.adapters.postgres_catalog import run as run_op
from app.core import rpc
from app.modules.audit.models import AuditEvent
from app.workers.tasks import PostgresReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import (  # noqa: F401
    META,
    TPW,
    _ref,
    host,
    target,
    worker_settings,
)
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

SETUP = """
DROP SCHEMA IF EXISTS app CASCADE;
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'reporting_ro') THEN
    CREATE ROLE reporting_ro NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'analyst') THEN
    CREATE ROLE analyst LOGIN IN ROLE reporting_ro;
  END IF;
END $$;
CREATE SCHEMA app;
CREATE TABLE app.orders (
  id bigserial PRIMARY KEY,
  customer text NOT NULL,
  total numeric(12,2) DEFAULT 0 CHECK (total >= 0)
);
CREATE INDEX orders_customer_idx ON app.orders (customer);
CREATE FUNCTION app.order_total(o app.orders) RETURNS numeric LANGUAGE sql AS 'SELECT o.total';
GRANT USAGE ON SCHEMA app TO reporting_ro;
GRANT SELECT ON app.orders TO reporting_ro;
INSERT INTO app.orders (customer, total) VALUES ('a', 1), ('b', 2);
ANALYZE app.orders;
"""


def _pg14() -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=host("pg14"), user="probe", password=TPW, dbname="postgres", autocommit=True
    )


@pytest.fixture(scope="module")
def sample() -> Iterator[None]:
    with _pg14() as conn:
        conn.execute(SETUP)  # type: ignore[arg-type]
    yield


@pytest.fixture
def in_process_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs the worker task in a thread instead of going through the broker."""

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        assert task == "datacore.postgres.read"
        threading.Thread(target=PostgresReadTask().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)


def _pg_endpoint(b: Browser) -> tuple[dict[str, Any], dict[str, Any]]:
    env = _env(b)
    cluster = _cluster(b, env["id"])
    ep = _endpoint(b, cluster["id"], host=host("pg14"), username="probe", secret_ref=_ref("/pg14"))
    return env, ep


def _names(result: dict[str, Any], key: str = "name") -> set[str]:
    return {r[key] for r in result["rows"]}


def test_explorer(engine: Any, sample: None, worker_settings: Any, in_process_worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        _, ep = _pg_endpoint(b)
        assert ep["id"] in {e["id"] for e in _ok(b.get("/api/postgres/endpoints"))}
        base = f"/api/endpoints/{ep['id']}/postgres"
        q = "?database=postgres&schema=app"

        dbs = _ok(b.get(f"{base}/databases"))
        assert "postgres" in _names(dbs) and dbs["server_version"] // 10000 == 14
        assert "app" in _names(_ok(b.get(f"{base}/schemas?database=postgres")))
        tables = {r["name"]: r for r in _ok(b.get(f"{base}/tables{q}"))["rows"]}
        assert tables["orders"]["kind"] == "table" and tables["orders"]["estimated_rows"] == 2

        t = f"{q}&table=orders"
        cols = _ok(b.get(f"{base}/columns{t}"))["rows"]
        assert [c["name"] for c in cols] == ["id", "customer", "total"]
        assert cols[1]["not_null"] and cols[2]["type"] == "numeric(12,2)"
        idx = {r["name"]: r for r in _ok(b.get(f"{base}/indexes{t}"))["rows"]}
        assert idx["orders_pkey"]["primary"] and "orders_customer_idx" in idx
        types = {r["type"] for r in _ok(b.get(f"{base}/constraints{t}"))["rows"]}
        assert {"primary key", "check"} <= types
        stats = _ok(b.get(f"{base}/table_stats{t}"))["row"]
        assert stats["total_bytes"] > 0
        privs = _ok(b.get(f"{base}/table_privileges{t}"))["rows"]
        assert {"grantee": "reporting_ro", "privilege": "SELECT"}.items() <= next(
            p for p in privs if p["grantee"] == "reporting_ro"
        ).items()

        assert "orders_id_seq" in _names(_ok(b.get(f"{base}/sequences{q}")))
        assert "order_total" in _names(_ok(b.get(f"{base}/functions{q}")))
        sp = _ok(b.get(f"{base}/schema_privileges?database=postgres&schema=app"))["rows"]
        assert any(r["object_type"] == "schema" and r["grantee"] == "reporting_ro" for r in sp)
        assert any(
            r["database"] == "postgres" for r in _ok(b.get(f"{base}/database_privileges"))["rows"]
        )
        roles = {r["name"]: r for r in _ok(b.get(f"{base}/roles"))["rows"]}
        assert roles["analyst"]["member_of"] == ["reporting_ro"] and roles["analyst"]["can_login"]
        assert any(
            r["database"] == "postgres" for r in _ok(b.get(f"{base}/database_stats"))["rows"]
        )
        assert "orders" in _names(_ok(b.get(f"{base}/table_sizes?database=postgres")))

        assert b.get(f"{base}/tables?database=postgres").status_code == 400  # schema missing
        assert b.get(f"{base}/drop_everything").status_code == 404
        r = b.get(f"{base}/schemas?database=nope")
        assert r.status_code == 502 and "nope" in r.json()["error"]["message"]


def test_monitoring_permissions_and_audit(
    engine: Any,  # noqa: F811
    sample: None,
    worker_settings: Any,  # noqa: F811
    in_process_worker: None,
) -> None:
    _, admin_email = make(engine, "admin")
    viewer_id, viewer_email = make(engine)
    editor_id, editor_email = make(engine)
    with Browser() as admin, Browser() as viewer, Browser() as editor:
        signed_in(admin, admin_email)
        env, ep = _pg_endpoint(admin)
        scope = {"level": "environment", "id": env["id"]}
        admin.post(f"/api/employees/{viewer_id}/grants", {"role": "viewer", "scope": scope})
        admin.post(f"/api/employees/{editor_id}/grants", {"role": "editor", "scope": scope})
        base = f"/api/endpoints/{ep['id']}/postgres"

        signed_in(viewer, viewer_email)
        assert viewer.get(f"{base}/databases").status_code == 200
        assert viewer.get(f"{base}/sessions").status_code == 403

        # A blocked session: the holder keeps a lock while another waits for it.
        holder = _pg14()
        holder.autocommit = False
        holder.execute("SET application_name = 'dc-holder'")
        holder.execute("LOCK TABLE app.orders IN ACCESS EXCLUSIVE MODE")

        def wait_for_lock() -> None:
            with _pg14() as w:
                w.execute("SET application_name = 'dc-waiter'; SET lock_timeout = '20s'")
                with contextlib.suppress(psycopg.Error):
                    w.execute("SELECT count(*) FROM app.orders")

        waiter = threading.Thread(target=wait_for_lock, daemon=True)
        waiter.start()
        time.sleep(1)
        try:
            signed_in(editor, editor_email)
            sessions = _ok(editor.get(f"{base}/sessions"))["rows"]
            apps = {s["application_name"]: s for s in sessions}
            assert apps["dc-waiter"]["blocked_by"] == [apps["dc-holder"]["pid"]]
            assert "SELECT count(*)" in apps["dc-waiter"]["query"]
            locks = _ok(editor.get(f"{base}/locks"))["rows"]
            assert any(not lk["granted"] for lk in locks)
            assert any(lk["granted"] and lk["pid"] == apps["dc-holder"]["pid"] for lk in locks)
        finally:
            holder.rollback()
            holder.close()
            waiter.join(timeout=10)

    with Session(engine) as s:
        actions = set(
            s.execute(
                select(AuditEvent.action).where(AuditEvent.target == f"endpoint:{ep['id']}")
            ).scalars()
        )
        assert {"postgres.sessions.view", "postgres.locks.view"} <= actions
        assert "postgres.databases.view" not in actions  # catalog browsing is logged, not audited


def test_refusals(engine: Any, worker_settings: Any, in_process_worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        env, ep = _pg_endpoint(b)
        rp = _endpoint(
            b, _cluster(b, env["id"], "redpanda")["id"], host=host("redpanda"), port=9092
        )
        assert b.get(f"/api/endpoints/{rp['id']}/postgres/databases").status_code == 400
        outside = _endpoint(b, _cluster(b, env["id"])["id"], host=host("ch"), port=8123)
        r = b.get(f"/api/endpoints/{outside['id']}/postgres/databases")
        assert (
            r.status_code == 502 and "outside the allowed networks" in r.json()["error"]["message"]
        )
        b.post(f"/api/endpoints/{ep['id']}/status", {"status": "disabled"})
        assert b.get(f"/api/endpoints/{ep['id']}/postgres/databases").status_code == 400


def test_worker_refuses_without_permission(
    engine: Any,  # noqa: F811
    worker_settings: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_email = make(engine, "admin")
    nobody_id, _ = make(engine)
    with Browser() as b:
        signed_in(b, admin_email)
        _, ep = _pg_endpoint(b)
    replies: list[dict[str, Any]] = []
    monkeypatch.setattr(rpc, "reply", lambda _s, _id, body: replies.append(body))
    payload = {
        "job_id": "5f0f0000-0000-4000-8000-000000000001",
        "actor_id": nobody_id,
        "actor_kind": "employee",
        "endpoint_id": ep["id"],
        "op": "databases",
        "params": {},
    }
    PostgresReadTask().run(payload)
    assert replies == [{"ok": False, "code": "forbidden", "message": "Not permitted."}]
    PostgresReadTask().run({**payload, "op": "pg_read_file"})
    assert replies[-1]["code"] == "forbidden"
    assert TPW not in json.dumps(replies)


def test_every_operation_on_postgresql_17() -> None:
    """The same SQL must work on 17 (the metadata database stands in as the target)."""
    t = target("postgresql", "pg", 5432, username=META.username, password=META.password)
    params = {"database": "t", "schema": "public", "table": "employee"}
    for name, op in OPS.items():
        needed = set(op.params) | ({"database"} if op.per_database else set())
        out = run_op(t, name, {k: params[k] for k in needed})
        assert out["server_version"] // 10000 == 17, name
        assert ("row" in out) if op.single else isinstance(out["rows"], list), name
