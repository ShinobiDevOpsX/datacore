"""ClickHouse explorer and monitoring against a disposable ClickHouse 26.5 (Phase 5a)."""

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import ProbeError
from app.adapters.clickhouse_catalog import OPS, check_params, table_ttl
from app.adapters.clickhouse_catalog import run as run_op
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.tasks import ClickHouseReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip, target
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

SETUP = [
    "DROP DATABASE IF EXISTS dc_test",
    "DROP USER IF EXISTS dc_reader",
    "DROP ROLE IF EXISTS dc_readers",
    "CREATE DATABASE dc_test",
    """CREATE TABLE dc_test.events (
         ts DateTime, user_id UInt64, kind LowCardinality(String) COMMENT 'event kind',
         payload String CODEC(ZSTD(3))
       ) ENGINE = MergeTree PARTITION BY toYYYYMM(ts) ORDER BY (user_id, ts)
       TTL ts + INTERVAL 90 DAY""",
    "INSERT INTO dc_test.events SELECT now() - number * 3600, number % 10, 'click', 'x'"
    " FROM numbers(1000)",
    "CREATE ROLE dc_readers",
    "GRANT SELECT ON dc_test.* TO dc_readers",
    "CREATE USER dc_reader IDENTIFIED BY 'reader-pw-123' DEFAULT ROLE dc_readers",
    "GRANT dc_readers TO dc_reader",
    "SELECT throwIf(1, 'dc deliberate failure')",  # one failed query for the history
]


def _ch() -> Any:
    import clickhouse_connect

    return clickhouse_connect.get_client(host=ip("ch"), port=8123, username="probe", password=TPW)


@pytest.fixture(scope="module")
def sample() -> Iterator[None]:
    client = _ch()
    for stmt in SETUP:
        try:
            client.command(stmt)
        except Exception:
            if "throwIf" not in stmt:
                raise
    client.command("SYSTEM FLUSH LOGS")
    client.close()
    yield


@pytest.fixture
def ch_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/ch/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip('ch')}/32"],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        assert task == "datacore.clickhouse.read"
        threading.Thread(target=ClickHouseReadTask().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


def _ch_endpoint(b: Browser) -> tuple[dict[str, Any], dict[str, Any]]:
    env = _env(b)
    ep = _endpoint(
        b,
        _cluster(b, env["id"], "clickhouse")["id"],
        host=host("ch"),
        port=8123,
        username="probe",
        secret_ref={"project": "datacore", "environment": "dev", "path": "/ch", "key": "PASSWORD"},
    )
    return env, ep


def _names(result: dict[str, Any], key: str = "name") -> set[str]:
    return {r[key] for r in result["rows"]}


def test_explorer_and_monitoring(engine: Any, sample: None, ch_worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        _, ep = _ch_endpoint(b)
        assert ep["id"] in {e["id"] for e in _ok(b.get("/api/clickhouse/endpoints"))}
        base = f"/api/endpoints/{ep['id']}/clickhouse"

        server = _ok(b.get(f"{base}/server"))
        assert server["row"]["version"].startswith("26.5") and server["server_version"].startswith(
            "26.5"
        )
        dbs = {r["name"]: r for r in _ok(b.get(f"{base}/databases"))["rows"]}
        assert dbs["dc_test"]["tables"] == 1 and "system" in dbs
        tables = {r["name"]: r for r in _ok(b.get(f"{base}/tables?database=dc_test"))["rows"]}
        ev = tables["events"]
        assert ev["engine"] == "MergeTree" and ev["total_rows"] == 1000 and ev["parts"] >= 1
        assert ev["sorting_key"] == "user_id, ts" and ev["compressed_bytes"] > 0

        q = "?database=dc_test&table=events"
        cols = {c["name"]: c for c in _ok(b.get(f"{base}/columns{q}"))["rows"]}
        assert (
            cols["kind"]["comment"] == "event kind"
            and "ZSTD(3)" in cols["payload"]["compression_codec"]
        )
        assert cols["user_id"]["is_in_sorting_key"] == 1
        definition = _ok(b.get(f"{base}/table_definition{q}"))["row"]
        assert definition["ttl"] and "toIntervalDay(90)" in definition["ttl"]
        assert definition["partition_key"] == "toYYYYMM(ts)"
        partitions = _ok(b.get(f"{base}/partitions{q}"))["rows"]
        assert sum(p["rows"] for p in partitions) == 1000 and partitions[0]["ttl_delete_max"]
        assert _ok(b.get(f"{base}/parts{q}"))["rows"]

        assert "dc_reader" in _names(_ok(b.get(f"{base}/users")))
        assert "dc_readers" in _names(_ok(b.get(f"{base}/roles")))
        rg = _ok(b.get(f"{base}/role_grants"))["rows"]
        assert any(
            r["user_name"] == "dc_reader" and r["granted_role_name"] == "dc_readers" for r in rg
        )
        grants = _ok(b.get(f"{base}/grants"))["rows"]
        assert any(
            g["role_name"] == "dc_readers"
            and g["access_type"] == "SELECT"
            and g["database"] == "dc_test"
            for g in grants
        )

        storage = _ok(b.get(f"{base}/table_storage"))["rows"]
        assert any(r["database"] == "dc_test" and r["table"] == "events" for r in storage)
        assert _ok(b.get(f"{base}/disks"))["rows"][0]["total_space"] > 0
        assert "MemoryTracking" in _names(_ok(b.get(f"{base}/memory")), "metric")
        assert isinstance(_ok(b.get(f"{base}/merges"))["rows"], list)
        assert isinstance(_ok(b.get(f"{base}/mutations"))["rows"], list)

        procs = _ok(b.get(f"{base}/processes"))["rows"]
        assert all("system.processes" not in p["query"] for p in procs)  # its own query hidden
        failed = _ok(b.get(f"{base}/query_history?hours=24&failed=1"))["rows"]
        assert any("dc deliberate failure" in r["exception"] for r in failed)
        assert all(r["exception_code"] != 0 for r in failed)
        by_user = _ok(b.get(f"{base}/query_history?user=nobody_at_all"))["rows"]
        assert by_user == []

        assert b.get(f"{base}/tables").status_code == 400  # database missing
        assert b.get(f"{base}/query_history?hours=48").status_code == 502  # over the limit
        assert b.get(f"{base}/drop_table").status_code == 404
        r = b.get(f"{base}/tables?database=dc_test&hours=1")
        assert r.status_code == 400  # unexpected parameter

    with Session(engine) as s:
        events = (
            s.execute(
                select(AuditEvent)
                .where(AuditEvent.target == f"endpoint:{ep['id']}")
                .order_by(AuditEvent.id)
            )
            .scalars()
            .all()
        )
        actions = {e.action for e in events}
        assert {"clickhouse.processes.view", "clickhouse.query_history.view"} <= actions
        assert "clickhouse.tables.view" not in actions
        hist = next(
            e
            for e in events
            if e.action == "clickhouse.query_history.view" and e.detail and e.detail.get("failed")
        )
        assert hist.detail["hours"] == "24"


def test_permissions_and_refusals(engine: Any, sample: None, ch_worker: None) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    viewer_id, viewer_email = make(engine)
    with Browser() as admin, Browser() as viewer:
        signed_in(admin, admin_email)
        env, ep = _ch_endpoint(admin)
        admin.post(
            f"/api/employees/{viewer_id}/grants",
            {"role": "viewer", "scope": {"level": "environment", "id": env["id"]}},
        )
        signed_in(viewer, viewer_email)
        base = f"/api/endpoints/{ep['id']}/clickhouse"
        assert viewer.get(f"{base}/databases").status_code == 200
        assert viewer.get(f"{base}/processes").status_code == 403
        assert viewer.get(f"{base}/query_history").status_code == 403
        perms = {e["id"]: e for e in _ok(viewer.get("/api/clickhouse/endpoints"))}[ep["id"]][
            "permissions"
        ]
        assert perms == ["clickhouse.read"]

        pg = _endpoint(admin, _cluster(admin, env["id"])["id"], host=host("ch"), port=8123)
        assert admin.get(f"/api/endpoints/{pg['id']}/clickhouse/databases").status_code == 400
        assert admin.get(f"/api/endpoints/{ep['id']}/postgres/databases").status_code == 400
        wrong = _endpoint(
            admin,
            _cluster(admin, env["id"], "clickhouse")["id"],
            host=host("ch"),
            port=8123,
            username="probe",
            secret_ref={
                "project": "datacore",
                "environment": "dev",
                "path": "/nope",
                "key": "PASSWORD",
            },
        )
        r = admin.get(f"/api/endpoints/{wrong['id']}/clickhouse/databases")
        assert r.status_code == 502 and "not found" in r.json()["error"]["message"]
        assert TPW not in r.text


def test_catalog_units() -> None:
    assert check_params(OPS["query_history"], {}) == {"hours": 1, "user": "", "failed": 0}
    with pytest.raises(ProbeError):
        check_params(OPS["query_history"], {"hours": "0"})
    with pytest.raises(ProbeError):
        check_params(OPS["tables"], {"database": ""})
    assert (
        table_ttl(
            "CREATE TABLE t (...) ENGINE = MergeTree ORDER BY a"
            " TTL ts + toIntervalDay(7) SETTINGS index_granularity = 8192"
        )
        == "ts + toIntervalDay(7)"
    )
    assert table_ttl("CREATE TABLE t (...) ENGINE = Memory") is None
    # Every operation runs directly (no permission layer) against the real server.
    t = target("clickhouse", "ch", 8123, username="probe", password=TPW)
    params = {"database": "system", "table": "one"}
    for name, op in OPS.items():
        out = run_op(t, name, {k: params[k] for k in op.params})
        assert ("row" in out) if op.single else isinstance(out["rows"], list), name
