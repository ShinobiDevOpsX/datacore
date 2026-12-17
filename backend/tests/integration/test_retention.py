"""Retention: partition lifecycle on PostgreSQL 14/17 and ClickHouse (Phase 11a)."""
# ruff: noqa: S608, E501  (SQL against random disposable test databases)

import json
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import clickhouse_connect
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import retention
from app.adapters.base import ProbeError
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.retention_tasks import RetentionChangeTask, RetentionReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import REF, _endpoints, _msg, _ok, _pg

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
        "datacore.retention.read": RetentionReadTask,
        "datacore.retention.change": RetentionChangeTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


def _pg_ep(b: Browser, server: str, db: str, *, production: bool = False) -> dict[str, Any]:
    env = _env(b, is_production=production)
    return _endpoint(
        b, _cluster(b, env["id"], "postgresql")["id"], host=host(server), port=5432,
        username="probe", secret_ref=REF, database=db, manage_username="probe", manage_secret_ref=REF,
    )  # fmt: skip


def _names(preview: dict[str, Any], eligible: bool = True) -> list[str]:
    return [p["name"] for p in preview["partitions"] if p["eligible"] is eligible]


def test_postgres_partitions(engine: Any, worker: None) -> None:  # noqa: F811
    db = f"dc11_{uuid.uuid4().hex[:6]}"
    for server in ("pg17", "pg14"):
        with _pg(server) as c:
            c.execute(f"CREATE DATABASE {db}")
    try:
        with _pg("pg17", db) as c:
            c.execute("CREATE TABLE events (id int, at date NOT NULL) PARTITION BY RANGE (at)")
            for m in (1, 2, 3, 4):
                c.execute(
                    f"CREATE TABLE events_2024_0{m} PARTITION OF events FOR VALUES FROM ('2024-0{m}-01') TO ('2024-0{m + 1}-01')"
                )
            c.execute("CREATE TABLE events_default PARTITION OF events DEFAULT")
            c.execute(
                "INSERT INTO events SELECT g, date '2024-01-01' + (g % 120) FROM generate_series(1, 1200) g"
            )
            c.execute("INSERT INTO events VALUES (0, '2030-01-01')")  # lands in the default
            c.execute("ANALYZE events")
            c.execute("CREATE TABLE kinds (id int, kind text) PARTITION BY LIST (kind)")
            c.execute("CREATE TABLE kinds_a PARTITION OF kinds FOR VALUES IN ('a')")
        with _pg("pg14", db) as c:
            c.execute("CREATE TABLE ticks (at timestamptz NOT NULL) PARTITION BY RANGE (at)")
            for d in (1, 2, 3):
                c.execute(
                    f"CREATE TABLE ticks_0{d} PARTITION OF ticks FOR VALUES FROM ('2024-01-0{d} 00:00+00') TO ('2024-01-0{d + 1} 00:00+00')"
                )

        _, admin = make(engine, "admin")
        _, viewer = make(engine, "viewer")
        with Browser() as b:
            signed_in(b, admin)
            ep17, ep14 = _pg_ep(b, "pg17", db), _pg_ep(b, "pg14", db)
            prod = _pg_ep(b, "pg17", db, production=True)
            base = f"/api/retention/endpoints/{ep17['id']}"
            listed = {e["id"]: e for e in _ok(b.get("/api/retention/endpoints"))}
            assert listed[ep17["id"]]["can_manage"] and listed[ep17["id"]]["has_manage_login"]

            tables = {t["name"]: t for t in _ok(b.post(f"{base}/tables", {}))["tables"]}
            assert tables["events"]["supported"] and tables["events"]["column"] == "at"
            assert tables["events"]["partitions"] == 5 and tables["events"]["has_default"]
            assert not tables["kinds"]["supported"]

            body = {"schema_name": "public", "table": "events", "cutoff": "2024-03-01"}
            p = _ok(b.post(f"{base}/preview", body))
            assert _names(p) == ["public.events_2024_01", "public.events_2024_02"]
            reasons = {x["name"]: x["reason"] for x in p["partitions"]}
            assert (
                "newest" in reasons["public.events_2024_04"]
                and "default" in reasons["public.events_default"]
            )
            assert "on or after" in reasons["public.events_2024_03"]
            jan = next(x for x in p["partitions"] if x["name"] == "public.events_2024_01")
            assert (
                jan["rows"] > 0
                and jan["bytes"] > 0
                and jan["from"] == "2024-01-01"
                and jan["to"] == "2024-02-01"
            )
            assert p["confirm"] == "events" and p["confirm_drop"] == "drop events"
            kinds = _ok(
                b.post(
                    f"{base}/preview",
                    {"schema_name": "public", "table": "kinds", "cutoff": "2024-03-01"},
                )
            )
            assert _names(kinds) == [] and "RANGE" in kinds["partitions"][0]["reason"]

            res = b.post(f"{base}/preview", {**body, "cutoff": "2999-01-01"})
            assert res.status_code == 400 and "future" in _msg(res)
            apply = {**body, "action": "archive", "partitions": ["public.events_2024_01"]}
            res = b.post(f"{base}/apply", {**apply, "confirm": "nope"})
            assert res.status_code == 400 and "Type “events”" in _msg(res)
            res = b.post(
                f"{base}/apply",
                {**apply, "partitions": ["public.events_2024_03"], "confirm": "events"},
            )
            assert res.status_code == 400 and "can't be changed now" in _msg(res)
            res = b.post(
                f"{base}/apply",
                {**apply, "partitions": ["public.events_default"], "confirm": "events"},
            )
            assert res.status_code == 400 and "default" in _msg(res)

            out = _ok(b.post(f"{base}/apply", {**apply, "confirm": "events"}))
            assert (
                out["done"] == 1 and out["error"] is None and out["results"][0]["status"] == "done"
            )
            with _pg("pg17", db) as c:  # archived: detached, data kept
                assert c.execute(
                    "SELECT relispartition FROM pg_class WHERE relname = 'events_2024_01'"
                ).fetchone() == (False,)
                assert c.execute("SELECT count(*) FROM events_2024_01").fetchone()[0] > 0
            res = b.post(
                f"{base}/apply",
                {
                    **apply,
                    "action": "drop",
                    "partitions": ["public.events_2024_02"],
                    "confirm": "events",
                },
            )
            assert res.status_code == 400 and "drop events" in _msg(res)
            out = _ok(
                b.post(
                    f"{base}/apply",
                    {
                        **apply,
                        "action": "drop",
                        "partitions": ["public.events_2024_02"],
                        "confirm": "drop events",
                    },
                )
            )
            assert out["done"] == 1
            with _pg("pg17", db) as c:
                assert c.execute("SELECT to_regclass('events_2024_02')").fetchone() == (None,)

            # Upcoming partitions continue after the newest; a clash with the default fails.
            up = _ok(
                b.post(
                    f"{base}/upcoming",
                    {"schema_name": "public", "table": "events", "interval": "month", "count": 2},
                )
            )
            assert [(x["name"], x["from"], x["to"]) for x in up["planned"]] == [
                ("public.events_p202405", "2024-05-01", "2024-06-01"),
                ("public.events_p202406", "2024-06-01", "2024-07-01"),
            ]
            out = _ok(
                b.post(
                    f"{base}/create",
                    {"schema_name": "public", "table": "events", "interval": "month", "count": 2},
                )
            )
            assert out["done"] == 2
            with _pg("pg17", db) as c:
                c.execute(
                    "INSERT INTO events VALUES (-1, '2024-07-15')"
                )  # the default holds July now
            out = _ok(
                b.post(
                    f"{base}/create",
                    {"schema_name": "public", "table": "events", "interval": "month", "count": 2},
                )
            )
            assert (
                out["done"] == 0
                and out["results"][0]["status"] == "failed"
                and out["results"][1]["status"] == "not run"
            )
            assert "default" in out["error"]
            res = b.post(
                f"{base}/create",
                {"schema_name": "public", "table": "kinds", "interval": "day", "count": 1},
            )
            assert res.status_code == 400 and "RANGE" in _msg(res)

            # PostgreSQL 14, timestamptz bounds.
            b14 = f"/api/retention/endpoints/{ep14['id']}"
            p = _ok(
                b.post(
                    f"{b14}/preview",
                    {"schema_name": "public", "table": "ticks", "cutoff": "2024-01-03"},
                )
            )
            assert _names(p) == ["public.ticks_01", "public.ticks_02"]
            out = _ok(
                b.post(
                    f"{b14}/create",
                    {"schema_name": "public", "table": "ticks", "interval": "day", "count": 1},
                )
            )
            assert out["done"] == 1 and out["results"][0]["name"] == "public.ticks_p20240104"
            with _pg("pg14", db) as c:
                bound = c.execute(
                    "SELECT pg_get_expr(relpartbound, oid) FROM pg_class WHERE relname = 'ticks_p20240104'"
                ).fetchone()[0]
            assert "2024-01-04" in bound and "2024-01-05" in bound

            res = b.post(
                f"/api/retention/endpoints/{prod['id']}/apply",
                {**apply, "partitions": ["public.events_2024_03"], "confirm": "events"},
            )
            assert res.status_code == 409 and res.json()["error"]["code"] == "approval_required"
        with Browser() as b:
            signed_in(b, viewer)
            assert _ok(b.post(f"{base}/preview", body))["partitions"]
            assert b.post(f"{base}/apply", {**apply, "confirm": "events"}).status_code == 403
            assert (
                b.post(
                    f"{base}/create",
                    {"schema_name": "public", "table": "events", "interval": "day", "count": 1},
                ).status_code
                == 403
            )
        with Session(engine) as s:
            actions = set(
                s.scalars(select(AuditEvent.action).where(AuditEvent.action.like("retention.%")))
            )
        assert {
            "retention.partition.archive",
            "retention.partition.drop",
            "retention.partition.create",
        } <= actions
    finally:
        for server in ("pg17", "pg14"):
            with _pg(server) as c:
                c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")


def test_clickhouse_partitions(engine: Any, worker: None) -> None:  # noqa: F811
    db = f"dc11_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    ch.command(f"CREATE DATABASE {db}")
    try:
        ch.command(
            f"CREATE TABLE {db}.ev (d Date, v UInt32) ENGINE = MergeTree PARTITION BY toYYYYMM(d) ORDER BY v TTL d + INTERVAL 10 YEAR"
        )
        ch.command(
            f"INSERT INTO {db}.ev SELECT toDate('2024-01-01') + number % 80, number FROM numbers(800)"
        )
        ch.command(
            f"CREATE TABLE {db}.byv (v UInt32) ENGINE = MergeTree PARTITION BY v % 3 ORDER BY v"
        )
        ch.command(f"INSERT INTO {db}.byv SELECT number FROM numbers(30)")
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            _, dst = _endpoints(b, "clickhouse")
            base = f"/api/retention/endpoints/{dst['id']}"
            tables = {
                t["name"]: t for t in _ok(b.post(f"{base}/tables", {"database": db}))["tables"]
            }
            assert (
                tables["ev"]["partition_key"] == "toYYYYMM(d)"
                and tables["ev"]["ttl"] == "d + toIntervalYear(10)"
            )
            assert tables["ev"]["rows"] == 800
            body = {"database": db, "table": "ev", "cutoff": "2024-03-01"}
            p = _ok(b.post(f"{base}/preview", body))
            assert _names(p) == ["202401", "202402"] and _names(p, False) == ["202403"]
            jan = p["partitions"][0]
            assert jan["from"] == "2024-01-01" and jan["to"] == "2024-02-01" and jan["rows"] > 0
            byv = _ok(
                b.post(f"{base}/preview", {"database": db, "table": "byv", "cutoff": "2024-03-01"})
            )
            assert _names(byv) == [] and "age is unknown" in byv["partitions"][0]["reason"]

            out = _ok(
                b.post(
                    f"{base}/apply",
                    {**body, "action": "archive", "partitions": ["202401"], "confirm": "ev"},
                )
            )
            assert out["done"] == 1
            assert (
                ch.command(
                    f"SELECT count() FROM system.detached_parts WHERE database = '{db}' AND table = 'ev' AND partition_id = '202401'"
                )
                >= 1
            )
            out = _ok(
                b.post(
                    f"{base}/apply",
                    {**body, "action": "drop", "partitions": ["202402"], "confirm": "drop ev"},
                )
            )
            assert out["done"] == 1
            assert (
                ch.command(f"SELECT count() FROM {db}.ev WHERE toYYYYMM(d) IN (202401, 202402)")
                == 0
            )
            res = b.post(
                f"{base}/apply",
                {**body, "action": "drop", "partitions": ["202403"], "confirm": "drop ev"},
            )
            assert res.status_code == 400 and "newest" in _msg(res)
            res = b.post(
                f"{base}/upcoming", {"database": db, "table": "ev", "interval": "day", "count": 1}
            )
            assert res.status_code == 400 and "PostgreSQL" in _msg(res)
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {db}")
        ch.close()


def test_units() -> None:
    from datetime import date, datetime

    assert retention._bound_value("'2024-01-01'") == (date(2024, 1, 1), "2024-01-01")
    assert retention._bound_value("MAXVALUE") == (None, None)
    v, _ = retention._bound_value("'2024-01-01 00:00:00+00'")
    assert isinstance(v, datetime) and v.utcoffset() is not None
    assert retention._add(date(2024, 11, 1), "month", 2) == date(2025, 1, 1)
    assert retention._add(date(2024, 1, 31), "month") == date(2024, 2, 28)
    assert retention._before(date(2024, 3, 1), date(2024, 3, 1)) and not retention._before(
        date(2024, 3, 2), date(2024, 3, 1)
    )
    with pytest.raises(ProbeError):
        retention.parse_cutoff("2024/01/01")
    with pytest.raises(ProbeError, match="At most"):
        retention._check_request([], [f"p{i}" for i in range(51)])
