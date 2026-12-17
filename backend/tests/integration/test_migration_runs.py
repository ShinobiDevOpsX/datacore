"""Running migrations on stages: order, dependencies, failures, recovery (Phase 10b)."""
# ruff: noqa: E501  (SQL against random disposable test databases)

import json
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import clickhouse_connect
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.modules.migrations import rules
from app.modules.migrations.models import MigrationRun
from app.workers.celery_app import celery_app
from app.workers.migration_tasks import MigrationDryRunTask, MigrationRunTask, MigrationSchemaTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import _endpoints, _msg, _ok, _pg

pytestmark = pytest.mark.integration


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bool]]:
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

    switch = {"run": True}

    def send_task(name: str, args: list[Any]) -> None:
        assert name == "datacore.migration.run"
        if switch["run"]:  # synchronously, so the reply already shows the outcome
            MigrationRunTask().run(args[0])

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    monkeypatch.setattr(celery_app, "send_task", send_task)
    yield switch
    secrets._provider = None


def _new(b: Browser, tid: str, name: str, script: str, **kw: Any) -> dict[str, Any]:
    res = b.post(f"/api/migrations/tracks/{tid}/migrations", {"name": name, "script": script, **kw})
    assert res.status_code == 201, res.text
    return dict(res.json())


def _dry(b: Browser, mid: str, stage: str) -> dict[str, Any]:
    return dict(_ok(b.post(f"/api/migrations/{mid}/dry-run", {"stage_id": stage})))


def _run(
    b: Browser,
    mid: str,
    stage: str,
    kind: str = "apply",
    confirm: str | None = None,
    code: int = 202,
) -> Any:
    res = b.post(
        f"/api/migrations/{mid}/runs", {"stage_id": stage, "kind": kind, "confirm": confirm}
    )
    assert res.status_code == code, res.text
    return res.json() if code == 202 else _msg(res)


def _status(b: Browser, mid: str, stage: str) -> str:
    return str(_ok(b.get(f"/api/migrations/{mid}"))["stages"][stage]["status"])


def test_postgres_runs(engine: Any, worker: dict[str, bool]) -> None:  # noqa: F811
    one, two = (f"dc10b_{n}_{uuid.uuid4().hex[:6]}" for n in ("one", "two"))
    with _pg("pg17") as c:
        for d in (one, two):
            c.execute(f"CREATE DATABASE {d}")
    try:
        admin_id, admin = make(engine, "admin")
        editor_id, editor = make(engine, "editor")
        with Browser() as b:
            signed_in(b, admin)
            src, dst = _endpoints(b, "postgresql")
            res = b.post(
                "/api/migrations/tracks",
                {"name": f"runs-{uuid.uuid4().hex[:6]}", "engine": "postgresql",
                 "stages": [{"endpoint_id": dst["id"], "database": one}, {"endpoint_id": dst["id"], "database": two}, {"endpoint_id": src["id"]}]},
            )  # fmt: skip
            assert res.status_code == 201, res.text
            t = res.json()
            s1, s2, s3 = (s["id"] for s in t["stages"])
            v1 = _new(
                b,
                t["id"],
                "widgets",
                "CREATE TABLE widgets (id int PRIMARY KEY)",
                recovery_script="DROP TABLE widgets",
            )

            # Order: dry run first, lower stage first; no management login, no run.
            assert "passing dry run" in _run(b, v1["id"], s1, code=400)
            msg = _run(b, v1["id"], s2, code=400)
            assert "first" in msg and one in msg
            assert "management login" in _run(b, v1["id"], s3, code=400)
            _dry(b, v1["id"], s1)
            r = _run(b, v1["id"], s1)
            r = _ok(b.get(f"/api/migrations/runs/{r['id']}"))
            assert r["state"] == "succeeded" and r["changed"] == "all" and r["transactional"]
            assert [x["status"] for x in r["results"]] == ["passed"] and r["results"][0][
                "ms"
            ] is not None
            with _pg("pg17", one) as c:
                assert c.execute("SELECT to_regclass('widgets')").fetchone() == ("widgets",)
            m = _ok(b.get(f"/api/migrations/{v1['id']}"))
            assert m["status"] == "locked" and m["stages"][s1]["status"] == "applied"
            assert (
                not m["stages"][s1]["apply"]["ok"]
                and "Already applied" in m["stages"][s1]["apply"]["problems"][0]
            )
            res = b.patch(f"/api/migrations/{v1['id']}", {"name": "x", "script": "SELECT 1"})
            assert res.status_code == 400 and "locked" in _msg(res)
            res = b.patch(
                f"/api/migrations/tracks/{t['id']}",
                {
                    "name": t["name"],
                    "engine": "postgresql",
                    "stages": [{"endpoint_id": dst["id"], "database": one}],
                },
            )
            assert res.status_code == 400 and "can't change" in _msg(res)

            # A failing transactional run changes nothing; dependencies are applied first.
            v2 = _new(
                b,
                t["id"],
                "price",
                "ALTER TABLE widgets ADD COLUMN price int;\nCREATE TABLE gadgets (id int)",
                depends_on=[1],
            )
            _dry(b, v2["id"], s2)  # widgets doesn't exist on two yet
            assert "Version 1 isn't applied" in _run(b, v2["id"], s2, code=400)
            _dry(b, v2["id"], s1)
            with _pg("pg17", one) as c:
                c.execute("CREATE TABLE gadgets (id int)")  # someone got there first
            r = _ok(b.get(f"/api/migrations/runs/{_run(b, v2['id'], s1)['id']}"))
            assert (
                r["state"] == "failed" and r["changed"] == "none" and "already exists" in r["error"]
            )
            assert [x["status"] for x in r["results"]] == ["passed", "failed"]
            with _pg("pg17", one) as c:
                assert c.execute(
                    "SELECT count(*) FROM information_schema.columns WHERE table_name = 'widgets' AND column_name = 'price'"
                ).fetchone() == (0,)
                c.execute("DROP TABLE gadgets")
            assert _status(b, v2["id"], s1) == "pending"
            r = _ok(b.get(f"/api/migrations/runs/{_run(b, v2['id'], s1)['id']}"))
            assert r["state"] == "succeeded"
            # Recovery of v1 is refused while v2 (which depends on it) is applied.
            assert "Version 2 depends on it" in _run(
                b, v1["id"], s1, kind="recovery", confirm=one, code=400
            )

            # Non-transactional: statement by statement, a failure leaves the earlier ones.
            v3 = _new(
                b, t["id"], "indexes",
                "CREATE INDEX CONCURRENTLY widgets_price ON widgets (price);\nCREATE INDEX CONCURRENTLY nope_x ON nope (x)",
                depends_on=[2], recovery_script="DROP INDEX CONCURRENTLY IF EXISTS widgets_price",
            )  # fmt: skip
            assert (
                _dry(b, v3["id"], s1)["ok"] is False
            )  # "not checked" isn't a pass, but isn't a failure
            assert f"Type the database name ({one})" in _run(b, v3["id"], s1, code=400)
            r = _ok(b.get(f"/api/migrations/runs/{_run(b, v3['id'], s1, confirm=one)['id']}"))
            assert r["state"] == "failed" and r["changed"] == "partial" and not r["transactional"]
            assert [x["status"] for x in r["results"]] == ["passed", "failed"]
            with _pg("pg17", one) as c:
                assert c.execute("SELECT to_regclass('widgets_price')").fetchone() == (
                    "widgets_price",
                )
            assert _status(b, v3["id"], s1) == "partial"
            assert "Version 3 depends on it" in str(
                _ok(b.get(f"/api/migrations/{v2['id']}"))["stages"][s1]["recovery"]
            )
            r = _ok(
                b.get(
                    f"/api/migrations/runs/{_run(b, v3['id'], s1, kind='recovery', confirm=one)['id']}"
                )
            )
            assert r["state"] == "succeeded" and r["kind"] == "recovery"
            with _pg("pg17", one) as c:
                assert c.execute("SELECT to_regclass('widgets_price')").fetchone() == (None,)
            assert _status(b, v3["id"], s1) == "recovered"
            assert "Nothing of this migration" in _run(
                b, v3["id"], s1, kind="recovery", confirm=one, code=400
            )

            # Promotion to the next stage.
            _dry(b, v1["id"], s2)
            assert (
                _ok(b.get(f"/api/migrations/runs/{_run(b, v1['id'], s2)['id']}"))["state"]
                == "succeeded"
            )

            # Queued runs: one per stage, cancellable; the worker skips cancelled ones.
            worker["run"] = False
            _dry(b, v2["id"], s2)
            queued = _run(b, v2["id"], s2)
            assert "queued or running" in _run(b, v2["id"], s2, code=400)
            assert (
                _ok(b.post(f"/api/migrations/runs/{queued['id']}/cancel", {}))["state"]
                == "cancelled"
            )
            MigrationRunTask().run(
                {
                    "job_id": queued["id"],
                    "actor_id": admin_id,
                    "actor_kind": "employee",
                    "run_id": queued["id"],
                }
            )
            assert _ok(b.get(f"/api/migrations/runs/{queued['id']}"))["state"] == "cancelled"

            # The worker checks again: a run queued by someone who lost access fails.
            queued = _run(b, v2["id"], s2)
            with Session(engine) as s:
                s.execute(
                    update(MigrationRun)
                    .where(MigrationRun.id == uuid.UUID(queued["id"]))
                    .values(actor_id=uuid.UUID(editor_id))
                )
                s.commit()
            MigrationRunTask().run(
                {
                    "job_id": queued["id"],
                    "actor_id": editor_id,
                    "actor_kind": "employee",
                    "run_id": queued["id"],
                }
            )
            r = _ok(b.get(f"/api/migrations/runs/{queued['id']}"))
            assert (
                r["state"] == "failed" and r["changed"] == "none" and "Not permitted" in r["error"]
            )

            # A lost worker: the run stays "running" until a person marks it interrupted.
            queued = _run(b, v2["id"], s2)
            res = b.post(f"/api/migrations/runs/{queued['id']}/mark-interrupted", {})
            assert res.status_code == 400
            with Session(engine) as s:
                s.execute(
                    update(MigrationRun).where(MigrationRun.id == uuid.UUID(queued["id"]))
                    .values(state="running", started_at=datetime.now(UTC) - timedelta(hours=1))
                )  # fmt: skip
                s.commit()
            assert _ok(b.get(f"/api/migrations/runs/{queued['id']}"))["can_mark_interrupted"]
            r = _ok(b.post(f"/api/migrations/runs/{queued['id']}/mark-interrupted", {}))
            assert r["state"] == "interrupted" and r["changed"] == "unknown"
            assert _status(b, v2["id"], s2) == "unknown"
            worker["run"] = True
            assert f"({two})" in _run(b, v2["id"], s2, code=400)  # retrying needs the typed name
            assert (
                _ok(b.get(f"/api/migrations/runs/{_run(b, v2['id'], s2, confirm=two)['id']}"))[
                    "state"
                ]
                == "succeeded"
            )

            history = _ok(b.get(f"/api/migrations/tracks/{t['id']}/runs"))
            assert history[0]["version"] == 2 and history[0]["stage"].startswith("2. ")
            assert {h["state"] for h in history} >= {
                "succeeded",
                "failed",
                "cancelled",
                "interrupted",
            }
            tv = _ok(b.get(f"/api/migrations/tracks/{t['id']}"))
            assert [m["stage_status"][s1] for m in tv["migrations"]] == [
                "applied",
                "applied",
                "recovered",
            ]
        with Browser() as b:
            signed_in(b, editor)
            res = b.post(
                f"/api/migrations/{v1['id']}/runs",
                {"stage_id": s1, "kind": "recovery", "confirm": one},
            )
            assert res.status_code == 403
        with Session(engine) as s:
            actions = set(
                s.scalars(select(AuditEvent.action).where(AuditEvent.action.like("migration.%")))
            )
        assert {
            "migration.apply.queue",
            "migration.apply",
            "migration.recovery.queue",
            "migration.recovery",
            "migration.run.cancel",
            "migration.run.interrupted",
        } <= actions
    finally:
        with _pg("pg17") as c:
            for d in (one, two):
                c.execute(f"DROP DATABASE IF EXISTS {d} WITH (FORCE)")


def test_clickhouse_runs(engine: Any, worker: dict[str, bool]) -> None:  # noqa: F811
    db = f"dc10b_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    ch.command(f"CREATE DATABASE {db}")
    try:
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            _, dst = _endpoints(b, "clickhouse")
            res = b.post(
                "/api/migrations/tracks",
                {
                    "name": f"ch-{uuid.uuid4().hex[:6]}",
                    "engine": "clickhouse",
                    "stages": [{"endpoint_id": dst["id"], "database": db}],
                },
            )
            assert res.status_code == 201, res.text
            t = res.json()
            stage = t["stages"][0]["id"]
            m = _new(
                b, t["id"], "events",
                "CREATE TABLE events (id UInt32) ENGINE = MergeTree ORDER BY id;\nALTER TABLE events ADD COLUMN bad NoSuchType",
                recovery_script="DROP TABLE IF EXISTS events",
            )  # fmt: skip
            _dry(b, m["id"], stage)  # syntax only: the bad type isn't caught
            assert f"({db})" in _run(
                b, m["id"], stage, code=400
            )  # ClickHouse always needs the typed name
            r = _ok(b.get(f"/api/migrations/runs/{_run(b, m['id'], stage, confirm=db)['id']}"))
            assert r["state"] == "failed" and r["changed"] == "partial" and not r["transactional"]
            assert ch.command(f"EXISTS TABLE {db}.events") == 1
            r = _ok(
                b.get(
                    f"/api/migrations/runs/{_run(b, m['id'], stage, kind='recovery', confirm=db)['id']}"
                )
            )
            assert r["state"] == "succeeded" and ch.command(f"EXISTS TABLE {db}.events") == 0
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {db}")
        ch.close()


def test_rules_units() -> None:
    now = datetime.now(UTC)
    mid, sid = uuid.uuid4(), uuid.uuid4()

    class R:
        def __init__(self, kind: str, state: str, changed: str | None, minutes: int) -> None:
            self.id, self.migration_id, self.stage_id = uuid.uuid4(), mid, sid
            self.kind, self.state, self.changed = kind, state, changed
            self.created_at = now + timedelta(minutes=minutes)

    def st(*runs: R) -> str:
        return rules.statuses(runs).get((mid, sid), rules.PENDING)

    assert st() == "pending"
    assert st(R("apply", "failed", "none", 1)) == "pending"
    assert st(R("apply", "succeeded", "all", 1), R("recovery", "failed", "none", 2)) == "applied"
    assert (
        st(R("apply", "failed", "partial", 1), R("recovery", "succeeded", "all", 2)) == "recovered"
    )
    assert (
        st(R("apply", "succeeded", "all", 2), R("apply", "interrupted", "unknown", 1)) == "applied"
    )
    assert st(R("apply", "cancelled", "none", 1)) == "pending"

    class M:
        id, version, depends_on, checksum = mid, 1, [], "x"
        script, recovery_script, recovery_notes, dry_runs = "CREATE TABLE a (id int)", "", "", {}

    prod = rules.StageInfo(sid, 0, "prod", "db", True, True, True)
    d = rules.decide(
        "apply",
        M(),
        prod,
        engine="postgresql",
        track_active=True,
        migrations=[M()],
        stages=[prod],
        runs=[],
    )
    assert any("lower stage to test on first" in p for p in d.problems)
    assert not any("dry run" in p for p in d.problems)  # production isn't dry-run (D-099)


def test_production_run_with_approval(engine: Any, worker: dict[str, bool]) -> None:  # noqa: F811
    low, high = (f"dc13c_{n}_{uuid.uuid4().hex[:6]}" for n in ("low", "prod"))
    with _pg("pg17") as c:
        for d in (low, high):
            c.execute(f"CREATE DATABASE {d}")
    try:
        _, admin = make(engine, "admin")
        _, approver = make(engine, "admin")
        with Browser() as b, Browser() as ap:
            signed_in(b, admin)
            signed_in(ap, approver)
            _, dst = _endpoints(b, "postgresql")
            _, pdst = _endpoints(b, "postgresql", production=True)
            res = b.post(
                "/api/migrations/tracks",
                {"name": f"prod-{uuid.uuid4().hex[:6]}", "engine": "postgresql",
                 "stages": [{"endpoint_id": dst["id"], "database": low}, {"endpoint_id": pdst["id"], "database": high}]},
            )  # fmt: skip
            assert res.status_code == 201, res.text
            t = res.json()
            s1, s2 = (s["id"] for s in t["stages"])
            v1 = _new(b, t["id"], "gadgets", "CREATE TABLE gadgets (id int PRIMARY KEY)",
                      recovery_script="DROP TABLE gadgets")  # fmt: skip
            assert "production" in _msg(
                b.post(f"/api/migrations/{v1['id']}/dry-run", {"stage_id": s2})
            )
            assert "first" in _run(b, v1["id"], s2, confirm=high, code=400)  # lower stage first
            _dry(b, v1["id"], s1)
            _run(b, v1["id"], s1)
            url = f"/api/migrations/{v1['id']}/runs"
            res = b.post(url, {"stage_id": s2, "confirm": high})
            assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
            res = b.post(url, {"stage_id": s2, "reason": "Ship gadgets"})
            assert res.status_code == 202 and "approval" in res.json()
            rid = res.json()["approval"]["id"]
            det = _ok(b.get(f"/api/approvals/{rid}"))
            assert det["kind"] == "migration" and det["plan"]["script"].startswith(
                "CREATE TABLE gadgets"
            )
            assert det["plan"]["stage"] == s2 and det["plan"]["database"] == high
            _ok(ap.post(f"/api/approvals/{rid}/approve", {}))
            assert "database name" in _msg(b.post(url, {"stage_id": s2, "approval_id": rid}))
            res = b.post(url, {"stage_id": s2, "approval_id": rid, "confirm": high})
            assert res.status_code == 202, res.text
            r = _ok(b.get(f"/api/migrations/runs/{res.json()['id']}"))
            assert r["state"] == "succeeded", r
            with _pg("pg17", high) as c:
                assert c.execute("SELECT to_regclass('gadgets')").fetchone() == ("gadgets",)
            assert _ok(b.get(f"/api/approvals/{rid}"))["state"] == "used"
            # Recovery is its own operation: destructive, so it needs its own (dual) approval.
            res = b.post(url, {"stage_id": s2, "kind": "recovery", "reason": "Roll back"})
            assert res.status_code == 202 and res.json()["approval"]["required"] == 2
        with Session(engine) as s:
            run = s.get(MigrationRun, uuid.UUID(r["id"]))
            assert run is not None and str(run.approval_id) == rid
    finally:
        with _pg("pg17") as c:
            for d in (low, high):
                c.execute(f"DROP DATABASE IF EXISTS {d} WITH (FORCE)")
