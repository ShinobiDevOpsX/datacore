"""Schema migration tracks, drafts, checks, dry runs and comparison (Phase 10a)."""
# ruff: noqa: E501  (SQL against random disposable test databases)

import json
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import clickhouse_connect
import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import migrations as checks
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.migration_tasks import MigrationDryRunTask, MigrationSchemaTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import DST_DB, SRC_DB, _endpoints, _msg, _ok, _pg, pg_data  # noqa: F401

pytestmark = pytest.mark.integration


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
        "datacore.migration.dry_run": MigrationDryRunTask,
        "datacore.migration.schema": MigrationSchemaTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


def _track(b: Browser, name: str, engine_: str, stages: list[dict[str, Any]]) -> dict[str, Any]:
    res = b.post("/api/migrations/tracks", {"name": name, "engine": engine_, "stages": stages})
    assert res.status_code == 201, res.text
    return dict(res.json())


def _migration(b: Browser, tid: str, name: str, script: str, **kw: Any) -> dict[str, Any]:
    res = b.post(f"/api/migrations/tracks/{tid}/migrations", {"name": name, "script": script, **kw})
    assert res.status_code == 201, res.text
    return dict(res.json())


def _dry(b: Browser, mid: str, stage_id: str, code: int = 200) -> Any:
    res = b.post(f"/api/migrations/{mid}/dry-run", {"stage_id": stage_id})
    assert res.status_code == code, res.text
    return res.json()


def test_postgres_migrations(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        _, ch = _endpoints(b, "clickhouse")
        listed = {e["id"]: e for e in _ok(b.get("/api/migrations/endpoints"))}
        assert (
            listed[dst["id"]]["has_manage_login"]
            and "migration.run" in listed[dst["id"]]["permissions"]
        )
        name = f"orders-{uuid.uuid4().hex[:6]}"
        stages = [{"endpoint_id": dst["id"]}, {"endpoint_id": src["id"]}]
        t = _track(b, name, "postgresql", stages)
        assert [s["database"] for s in t["stages"]] == [DST_DB, SRC_DB]
        staging, upper = (s["id"] for s in t["stages"])
        res = b.post(
            "/api/migrations/tracks", {"name": name, "engine": "postgresql", "stages": stages}
        )
        assert res.status_code == 400 and "already exists" in _msg(res)
        res = b.post(
            "/api/migrations/tracks",
            {"name": name + "x", "engine": "postgresql", "stages": [{"endpoint_id": ch["id"]}]},
        )
        assert res.status_code == 400 and "isn't a postgresql endpoint" in _msg(res)
        res = b.post(
            "/api/migrations/tracks",
            {"name": name + "y", "engine": "postgresql", "stages": stages + stages[:1]},
        )
        assert res.status_code == 400 and "listed twice" in _msg(res)

        v1 = _migration(
            b,
            t["id"],
            "widgets",
            "CREATE TABLE widgets (id int PRIMARY KEY, name text);\r\nCREATE INDEX ON widgets (name);\n\n\n",
        )
        assert v1["version"] == 1 and v1["analysis"]["ok"] and not v1["analysis"]["destructive"]
        assert v1["script"].endswith(");\n") and v1["checksum"] == checks.checksum(v1["script"])
        assert len(v1["analysis"]["statements"]) == 2 and not v1["recovery_needed"]
        r = _dry(b, v1["id"], staging)
        assert r["ok"] and [x["status"] for x in r["results"]] == ["passed", "passed"]
        with _pg("pg17", DST_DB) as c:
            assert c.execute("SELECT to_regclass('widgets')").fetchone() == (None,)  # rolled back
        res = b.post(f"/api/migrations/{v1['id']}/dry-run", {"stage_id": upper})
        assert res.status_code == 400 and "no management login" in _msg(res)

        v2 = _migration(
            b, t["id"], "reshape",
            "ALTER TABLE widgets ADD COLUMN price numeric;\nALTER TABLE widgets DROP COLUMN name;\nALTER TABLE widgets RENAME TO gadgets;",
            depends_on=[1],
        )  # fmt: skip
        assert v2["analysis"]["destructive"] and v2["recovery_needed"]
        reasons = " ".join(" ".join(s["destructive"]) for s in v2["analysis"]["statements"])
        assert "drops, clears or deletes" in reasons and "Renaming" in reasons
        r = _dry(b, v2["id"], staging)  # v1 was never applied, so widgets doesn't exist
        assert not r["ok"] and [x["status"] for x in r["results"]] == [
            "failed",
            "not checked",
            "not checked",
        ]
        assert 'relation "widgets" does not exist' in r["error"]

        v3 = _migration(
            b,
            t["id"],
            "concurrent",
            "CREATE INDEX CONCURRENTLY ON items (price)",
            depends_on=[1, 2],
        )
        assert not v3["analysis"]["transactional"]
        r = _dry(b, v3["id"], staging)
        assert not r["ok"] and r["results"][0]["status"] == "not checked"

        # Locks are waited for briefly, never for long.
        with _pg("pg17", DST_DB) as c:
            c.execute("CREATE TABLE busy (id int)")
        holder = psycopg.connect(host=host("pg17"), user="probe", password=TPW, dbname=DST_DB)
        try:
            holder.execute("LOCK TABLE busy IN ACCESS EXCLUSIVE MODE")
            v4 = _migration(b, t["id"], "busy", "ALTER TABLE busy ADD COLUMN x int")
            r = _dry(b, v4["id"], staging)
            assert not r["ok"] and "Waited too long for a lock" in r["error"]
        finally:
            holder.rollback()
            holder.close()

        # Track view: dry-run results per stage, bound to the checksum.
        tv = _ok(b.get(f"/api/migrations/tracks/{t['id']}"))
        assert [m["version"] for m in tv["migrations"]] == [1, 2, 3, 4]
        assert (
            tv["migrations"][0]["dry_runs"][staging]["ok"]
            and tv["migrations"][0]["dry_runs"][staging]["current"]
        )
        assert tv["migrations"][0]["dry_runs"][upper] is None

        # Editing a draft changes the checksum and drops stale results.
        body = {
            "name": "widgets",
            "script": "CREATE TABLE widgets (id bigint PRIMARY KEY, name text);",
            "depends_on": [],
        }
        edited = _ok(b.patch(f"/api/migrations/{v1['id']}", body))
        assert edited["checksum"] != v1["checksum"] and edited["dry_runs"][staging] is None
        res = b.patch(f"/api/migrations/{v2['id']}", {**body, "depends_on": [0]})
        assert res.status_code == 400 and "doesn't exist" in _msg(res)
        res = b.patch(f"/api/migrations/{v2['id']}", {**body, "depends_on": [3]})
        assert res.status_code == 400 and "earlier versions" in _msg(res)
        res = b.post(f"/api/migrations/{v1['id']}/delete")
        assert res.status_code == 400 and "depend on it" in _msg(res)
        assert b.post(f"/api/migrations/{v4['id']}/delete").status_code == 204

        # Scripts that can't be migrations.
        for script, words in (
            ("GRANT SELECT ON items TO public", "can't run in a migration"),
            ("BEGIN; CREATE TABLE x (id int); COMMIT", "can't run in a migration"),
            ("VACUUM items", "maintenance"),
            ("DO $$ BEGIN END $$", "DO blocks"),
        ):
            a = _ok(b.post("/api/migrations/analyze", {"engine": "postgresql", "script": script}))
            errors = [s["error"] for s in a["statements"] if s["error"]]
            assert not a["ok"] and any(words in e for e in errors), (script, a)
        bad = _migration(b, t["id"], "bad", "GRANT SELECT ON items TO public")
        assert not bad["analysis"]["ok"]
        res = b.post(f"/api/migrations/{bad['id']}/dry-run", {"stage_id": staging})
        assert res.status_code == 400 and "Fix the script" in _msg(res)

        # Comparison: the two databases differ.
        with _pg("pg17", DST_DB) as c:
            c.execute("CREATE TABLE items (id bigint PRIMARY KEY, name text, extra int)")
        cmp = _ok(
            b.post(
                "/api/migrations/compare",
                {"a": {"endpoint_id": src["id"]}, "b": {"endpoint_id": dst["id"]}},
            )
        )
        assert (
            not cmp["same"]
            and "public.events" in cmp["only_in_a"]
            and "public.busy" in cmp["only_in_b"]
        )
        items = next(c for c in cmp["changed"] if c["table"] == "public.items")["changes"]
        joined = " | ".join(items)
        assert "column id type: integer → bigint" in joined and "column extra only in B" in joined
        assert "column price only in A" in joined and "index items_name only in A" in joined
        same = _ok(
            b.post(
                "/api/migrations/compare",
                {"a": {"endpoint_id": src["id"]}, "b": {"endpoint_id": src["id"]}},
            )
        )
        assert same["same"]
        res = b.post(
            "/api/migrations/compare",
            {"a": {"endpoint_id": src["id"]}, "b": {"endpoint_id": ch["id"]}},
        )
        assert res.status_code == 400 and "same engine" in _msg(res)

        # Stages can change while nothing has run; the engine can't.
        res = b.patch(
            f"/api/migrations/tracks/{t['id']}",
            {"name": name, "engine": "clickhouse", "stages": [{"endpoint_id": ch["id"]}]},
        )
        assert res.status_code == 400 and "engine can't change" in _msg(res)
        t2 = _ok(
            b.patch(
                f"/api/migrations/tracks/{t['id']}",
                {"name": name, "engine": "postgresql", "stages": stages[:1]},
            )
        )
        assert len(t2["stages"]) == 1
        assert _ok(b.get(f"/api/migrations/{v2['id']}"))["dry_runs"] == {
            t2["stages"][0]["id"]: None
        }
        assert _ok(b.post(f"/api/migrations/tracks/{t['id']}/archive", {}))["status"] == "archived"
        res = b.post(
            f"/api/migrations/tracks/{t['id']}/migrations", {"name": "x", "script": "SELECT 1"}
        )
        assert res.status_code == 400 and "archived" in _msg(res)
    with Session(engine) as s:
        actions = set(
            s.scalars(select(AuditEvent.action).where(AuditEvent.action.like("migration.%")))
        )
    assert {
        "migration.track.create",
        "migration.create",
        "migration.update",
        "migration.delete",
        "migration.dry_run",
        "migration.track.archive",
    } <= actions


def test_clickhouse_migrations(engine: Any, worker: None) -> None:  # noqa: F811
    db_a, db_b = f"dc10a_{uuid.uuid4().hex[:6]}", f"dc10b_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    try:
        for d in (db_a, db_b):
            ch.command(f"CREATE DATABASE {d}")
        ch.command(
            f"CREATE TABLE {db_a}.t (id UInt32, v String, d DateTime) ENGINE = MergeTree ORDER BY id TTL d + INTERVAL 1 YEAR"
        )
        ch.command(f"CREATE TABLE {db_b}.t (id UInt64) ENGINE = MergeTree ORDER BY id")
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            src, _ = _endpoints(b, "clickhouse")  # the read-only endpoint is enough for ClickHouse
            t = _track(
                b,
                f"events-{uuid.uuid4().hex[:6]}",
                "clickhouse",
                [{"endpoint_id": src["id"], "database": db_a}],
            )
            stage = t["stages"][0]["id"]
            m = _migration(
                b,
                t["id"],
                "t2",
                "CREATE TABLE t2 (id UInt32) ENGINE = MergeTree ORDER BY id;\nALTER TABLE t2 MODIFY COLUMN id UInt64",
            )
            assert (
                m["analysis"]["destructive"] and m["recovery_needed"]
            )  # ClickHouse always needs a recovery plan
            r = _dry(b, m["id"], stage)
            assert r["ok"], r
            assert not ch.command(f"EXISTS TABLE {db_a}.t2")  # only parsed
            m2 = _migration(b, t["id"], "broken", "CREATE TABLE (", recovery_notes="drop it")
            assert not m2["recovery_needed"]
            r = _dry(b, m2["id"], stage)
            assert not r["ok"] and "Syntax error" in r["error"]
            a = _ok(
                b.post(
                    "/api/migrations/analyze",
                    {
                        "engine": "clickhouse",
                        "script": "INSERT INTO t SELECT * FROM url('http://x', CSV, 'a Int32')",
                    },
                )
            )
            assert not a["ok"] and "reaches outside the server" in a["statements"][0]["error"]
            cmp = _ok(
                b.post(
                    "/api/migrations/compare",
                    {
                        "a": {"endpoint_id": src["id"], "database": db_a},
                        "b": {"endpoint_id": src["id"], "database": db_b},
                    },
                )
            )
            changes = " | ".join(cmp["changed"][0]["changes"])
            assert (
                "column id type: UInt32 → UInt64" in changes
                and "column v only in A" in changes
                and "engine:" in changes
            )
    finally:
        for d in (db_a, db_b):
            ch.command(f"DROP DATABASE IF EXISTS {d}")
        ch.close()


def test_migration_permissions(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    _, editor = make(engine, "editor")
    _, viewer = make(engine, "viewer")
    with Browser() as b:
        signed_in(b, admin)
        _, dst = _endpoints(b, "postgresql")
        prod_src, prod_dst = _endpoints(b, "postgresql", production=True)
        t = _track(
            b,
            f"perm-{uuid.uuid4().hex[:6]}",
            "postgresql",
            [{"endpoint_id": dst["id"]}, {"endpoint_id": prod_dst["id"]}],
        )
        prod_stage = t["stages"][1]
        assert prod_stage["is_production"]
        m = _migration(b, t["id"], "one", "CREATE TABLE p (id int)")
        res = b.post(f"/api/migrations/{m['id']}/dry-run", {"stage_id": prod_stage["id"]})
        assert res.status_code == 400 and "production" in _msg(res)
    with Browser() as b:
        signed_in(b, editor)
        assert any(x["id"] == t["id"] for x in _ok(b.get("/api/migrations/tracks")))
        m2 = _migration(b, t["id"], "two", "CREATE TABLE q (id int)")
        assert (
            b.post(
                f"/api/migrations/{m2['id']}/dry-run", {"stage_id": t["stages"][0]["id"]}
            ).status_code
            == 403
        )
        assert (
            b.post(
                "/api/migrations/tracks",
                {"name": "nope", "engine": "postgresql", "stages": [{"endpoint_id": dst["id"]}]},
            ).status_code
            == 403
        )
        assert b.post(f"/api/migrations/tracks/{t['id']}/archive", {}).status_code == 403
    with Browser() as b:
        signed_in(b, viewer)
        assert all(x["id"] != t["id"] for x in _ok(b.get("/api/migrations/tracks")))
        assert b.get(f"/api/migrations/tracks/{t['id']}").status_code == 404
        assert b.get(f"/api/migrations/{m['id']}").status_code == 404
        assert (
            b.post(
                "/api/migrations/analyze", {"engine": "postgresql", "script": "SELECT 1"}
            ).status_code
            == 403
        )
        assert (
            b.post(
                "/api/migrations/compare",
                {"a": {"endpoint_id": dst["id"]}, "b": {"endpoint_id": dst["id"]}},
            ).status_code
            == 403
        )
    del prod_src


def test_units() -> None:
    sql = "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1; $$;\n-- a; comment\nSELECT 'a;b' /* ; */;;"
    assert checks.split_statements(sql, "postgresql") == [
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1; $$",
        "-- a; comment\nSELECT 'a;b' /* ; */",
    ]
    assert checks.split_statements("SELECT `a;b`; # x;\nSELECT 2", "clickhouse") == [
        "SELECT `a;b`",
        "# x;\nSELECT 2",
    ]
    a = checks.analyze(
        "ALTER TABLE t ALTER COLUMN c TYPE bigint; ALTER TABLE t ALTER c SET NOT NULL", "postgresql"
    )
    assert (
        a.ok
        and a.destructive
        and len(a.statements[0].destructive) == 1
        and "NOT NULL" in a.statements[1].destructive[0]
    )
    assert (
        not checks.analyze("", "postgresql").ok and not checks.analyze("SELECT 'x", "postgresql").ok
    )
    assert checks.checksum("a\r\nb\n\n") == checks.checksum("a\nb")
    d = checks.diff(
        {
            "t": {
                "kind": "table",
                "columns": {"a": {"type": "int", "nullable": True, "default": None}},
                "indexes": {},
                "constraints": {},
            }
        },
        {
            "t": {
                "kind": "table",
                "columns": {"a": {"type": "int", "nullable": False, "default": None}},
                "indexes": {},
                "constraints": {"pk": "PRIMARY KEY (a)"},
            }
        },
    )
    assert d["changed"][0]["changes"] == [
        "column a nullable: True → False",
        "constraint pk only in B",
    ]
