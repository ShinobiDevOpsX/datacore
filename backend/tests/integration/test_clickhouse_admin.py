"""ClickHouse changes against a disposable ClickHouse 26.5 (Phase 5b)."""

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import clickhouse_connect
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.clickhouse_admin import quote_ident, ttl_days
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.modules.employees.models import Employee
from app.workers.tasks import ClickHouseChangeTask, ClickHouseReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_clickhouse_explorer import _ch, sample  # noqa: F401
from tests.integration.test_connectivity import TPW, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

DEFINITION = (
    "SELECT create_table_query FROM system.tables WHERE database = 'dc_test' AND name = 'events'"
)
REF = {"project": "datacore", "environment": "dev", "path": "/ch", "key": "PASSWORD"}


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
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
    tasks = {
        "datacore.clickhouse.read": ClickHouseReadTask,
        "datacore.clickhouse.change": ClickHouseChangeTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield
    secrets._provider = None


@pytest.fixture
def clean() -> None:
    c = _ch()
    for stmt in (
        "DROP USER IF EXISTS dc_app",
        "DROP ROLE IF EXISTS dc_writers",
        "DROP ROLE IF EXISTS dc_admins",
        "DROP ROLE IF EXISTS dc_new_role",
    ):
        c.command(stmt)
    c.command("CREATE ROLE dc_admins")
    c.command("GRANT ACCESS MANAGEMENT ON *.* TO dc_admins")
    c.close()


def _endpoint_with_login(
    b: Browser, *, production: bool = False, manage: bool = True
) -> dict[str, Any]:
    env = _env(b, is_production=production)
    extra = {"manage_username": "probe", "manage_secret_ref": REF} if manage else {}
    return _endpoint(
        b,
        _cluster(b, env["id"], "clickhouse")["id"],
        host=host("ch"),
        port=8123,
        username="probe",
        secret_ref=REF,
        **extra,
    )


def _login_works(user: str, password: str) -> bool:
    try:
        c = clickhouse_connect.get_client(
            host=ip("ch"), port=8123, username=user, password=password
        )
        c.command("SELECT 1")
        c.close()
    except Exception:
        return False
    return True


def _scalar(sql: str) -> Any:
    c = _ch()
    try:
        return c.query(sql).result_rows[0][0]
    finally:
        c.close()


def test_access_management(
    engine: Any,  # noqa: F811
    sample: None,  # noqa: F811
    clean: None,
    worker: None,
) -> None:
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ro = _endpoint_with_login(b, manage=False)
        r = b.post(
            f"/api/endpoints/{ro['id']}/clickhouse/changes/create_user",
            {"params": {"name": "dc_app"}},
        )
        assert r.status_code == 400 and "no management login" in r.json()["error"]["message"]

        ep = _endpoint_with_login(b)
        listed = {e["id"]: e for e in _ok(b.get("/api/clickhouse/endpoints"))}
        assert listed[ep["id"]]["changes_blocked"] is None
        assert "clickhouse.access.manage" in listed[ep["id"]]["permissions"]
        url = f"/api/endpoints/{ep['id']}/clickhouse/changes"

        def change(op: str, code: int = 200, **params: Any) -> Any:
            res = b.post(f"{url}/{op}", {"params": params})
            assert res.status_code == code, res.text
            return res.json()

        password = change(
            "create_user", name="dc_app", roles=["dc_readers"], default_database="dc_test"
        )["password"]
        assert _login_works("dc_app", password)
        assert (
            _scalar(
                "SELECT count() FROM system.role_grants WHERE user_name = 'dc_app'"
                " AND granted_role_name = 'dc_readers' AND granted_role_is_default"
            )
            == 1
        )
        change("create_user", 400, name="Bad-Name")
        change("create_user", 400, name="dc_other", roles=["probe"])  # a user, not a role
        change("create_user", 400, name="dc_other", roles=["dc_admins"])  # administrative role

        rotated = change("rotate_password", name="dc_app")["password"]
        assert _login_works("dc_app", rotated) and not _login_works("dc_app", password)
        change("rotate_password", 400, name="probe")  # DataCore's own login
        change("rotate_password", 400, name="default")  # defined in a config file

        change("set_login", name="dc_app", enabled=False)
        assert not _login_works("dc_app", rotated)
        change("set_login", name="dc_app", enabled=True)
        assert _login_works("dc_app", rotated)

        change("create_role", name="dc_writers")
        change("create_role", 400, name="dc_writers")
        on = {"grantee": "dc_writers", "database": "dc_test", "table": "events"}
        change("grant", privileges=["SELECT", "INSERT"], **on)
        grants = "SELECT groupArray(access_type) FROM system.grants WHERE role_name = 'dc_writers'"
        assert set(_scalar(grants)) == {"SELECT", "INSERT"}
        change("revoke", privileges=["INSERT"], **on)
        assert _scalar(grants) == ["SELECT"]
        change("grant", privileges=["SELECT"], grantee="dc_app", database="dc_test")  # dc_test.*
        change("grant", 400, privileges=["DROP DATABASE"], **on)  # not in the list
        change("grant", 400, privileges=["SELECT"], **{**on, "grantee": "probe"})
        change("grant", 400, privileges=["SELECT"], **{**on, "grantee": "dc_admins"})

        change("grant_role", role="dc_writers", member="dc_app")
        assert (
            _scalar(
                "SELECT count() FROM system.role_grants WHERE user_name = 'dc_app'"
                " AND granted_role_name = 'dc_writers'"
            )
            == 1
        )
        change("revoke_role", role="dc_writers", member="dc_app")
        change("grant_role", 400, role="dc_admins", member="dc_app")

        # A hostile table name is quoted, not executed.
        r = b.post(
            f"{url}/grant",
            {
                "params": {
                    **on,
                    "table": "events` ; DROP TABLE dc_test.events --",
                    "privileges": ["SELECT"],
                }
            },
        )
        assert r.status_code in (200, 400)
        assert (
            _scalar(
                "SELECT count() FROM system.tables WHERE database = 'dc_test' AND name = 'events'"
            )
            == 1
        )
        assert b.post(f"{url}/drop_database", {"params": {}}).status_code == 404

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
        dump = json.dumps([[e.action, e.detail, e.before] for e in events], default=str)
        assert password not in dump and rotated not in dump and TPW not in dump
        actions = {(e.action, e.outcome) for e in events}
        assert {("clickhouse.create_user", "success"), ("clickhouse.grant", "failure")} <= actions
        blocked = next(
            e for e in events if e.action == "clickhouse.set_login" and e.detail["enabled"] is False
        )
        assert blocked.before is not None and "host_ip" in blocked.before


def test_admin_through_roles_is_protected(
    engine: Any,  # noqa: F811
    sample: None,  # noqa: F811
    clean: None,
    worker: None,
) -> None:
    """KI-141: administrative rights held through a chain of roles protect the user, and a
    role that leads to them can't be handed out."""
    c = _ch()
    for stmt in (
        "DROP USER IF EXISTS dc_ops",
        "DROP USER IF EXISTS dc_app",
        "DROP ROLE IF EXISTS dc_wrapper",
        "CREATE ROLE dc_wrapper",
        "GRANT dc_admins TO dc_wrapper",
        "CREATE USER dc_ops IDENTIFIED WITH sha256_password BY 'x-Unused-1'",
        "GRANT dc_wrapper TO dc_ops",
        "CREATE USER dc_app IDENTIFIED WITH sha256_password BY 'x-Unused-2'",
    ):
        c.command(stmt)
    c.close()
    _, email = make(engine, "admin")
    try:
        with Browser() as b:
            signed_in(b, email)
            url = f"/api/endpoints/{_endpoint_with_login(b)['id']}/clickhouse/changes"

            def error(op: str, **params: Any) -> str:
                res = b.post(f"{url}/{op}", {"params": params})
                assert res.status_code == 400, res.text
                return str(res.json()["error"]["message"])

            assert "administrative rights" in error("rotate_password", name="dc_ops")
            assert "administrative rights" in error("set_login", name="dc_ops", enabled=False)
            assert "administrative rights" in error(
                "grant_role", role="dc_wrapper", member="dc_app"
            )
            assert "administrative rights" in error(
                "create_user", name="dc_x", roles=["dc_wrapper"]
            )
        assert _scalar("SELECT count() FROM system.role_grants WHERE user_name = 'dc_app'") == 0
    finally:
        c = _ch()
        for stmt in ("DROP USER IF EXISTS dc_ops", "DROP USER IF EXISTS dc_app"):
            c.command(stmt)
        c.command("DROP ROLE IF EXISTS dc_wrapper")
        c.close()


def test_ttl(engine: Any, sample: None, worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ep = _endpoint_with_login(b)
        url = f"/api/endpoints/{ep['id']}/clickhouse/changes"
        t = {"database": "dc_test", "table": "events"}

        preview = _ok(
            b.post(
                f"{url}/ttl_preview", {"params": {**t, "column": "ts", "amount": 30, "unit": "DAY"}}
            )
        )
        assert "toIntervalDay(90)" in preview["current"] and preview["deletes_data"] is True
        assert 200 < preview["rows_expiring_now"] < 400  # rows are hourly over ~41 days
        assert preview["proposed"] == "`ts` + INTERVAL 30 DAY"

        r = b.post(f"{url}/set_ttl", {"params": {**t, "column": "ts", "amount": 30, "unit": "DAY"}})
        assert r.status_code == 400 and "Confirm" in r.json()["error"]["message"]
        assert "toIntervalDay(90)" in _scalar(DEFINITION)
        _ok(
            b.post(
                f"{url}/set_ttl",
                {
                    "params": {
                        **t,
                        "column": "ts",
                        "amount": 30,
                        "unit": "DAY",
                        "confirm_data_loss": True,
                    }
                },
            )
        )
        longer = _ok(
            b.post(f"{url}/set_ttl", {"params": {**t, "column": "ts", "amount": 1, "unit": "YEAR"}})
        )
        assert longer["deletes_data"] is False  # lengthening needs no confirmation
        assert "toIntervalYear(1)" in _scalar(DEFINITION)

        bad = b.post(
            f"{url}/set_ttl", {"params": {**t, "column": "payload", "amount": 1, "unit": "DAY"}}
        )
        assert bad.status_code == 400 and "Date or DateTime" in bad.json()["error"]["message"]
        assert b.post(f"{url}/set_ttl", {"params": {**t, "column": "ts"}}).status_code == 400
        assert (
            b.post(
                f"{url}/set_ttl",
                {"params": {**t, "column": "ts", "amount": 1, "unit": "DAY; DROP"}},
            ).status_code
            == 400
        )
        removed = _ok(b.post(f"{url}/set_ttl", {"params": {**t, "remove": True}}))
        assert removed["proposed"] is None and removed["deletes_data"] is False

    with Session(engine) as s:
        actions = [
            e.action
            for e in s.execute(
                select(AuditEvent).where(AuditEvent.target == f"endpoint:{ep['id']}")
            ).scalars()
        ]
        assert "clickhouse.ttl_preview" not in actions and actions.count("clickhouse.set_ttl") >= 4


def test_cancel_and_production(
    engine: Any,  # noqa: F811
    sample: None,  # noqa: F811
    clean: None,
    worker: None,
) -> None:
    _, admin_email = make(engine, "admin")
    editor_id, editor_email = make(engine)
    with Browser() as admin, Browser() as editor:
        signed_in(admin, admin_email)
        prod = _endpoint_with_login(admin, production=True)
        url = f"/api/endpoints/{prod['id']}/clickhouse/changes"
        r = admin.post(f"{url}/create_user", {"params": {"name": "dc_app"}})
        assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required"
        r = admin.post(
            f"{url}/set_ttl", {"params": {"database": "dc_test", "table": "events", "remove": True}}
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required"
        preview = _ok(
            admin.post(
                f"{url}/ttl_preview",
                {"params": {"database": "dc_test", "table": "events", "remove": True}},
            )
        )
        assert preview["message"].startswith("Preview")

        env_id = next(
            e for e in _ok(admin.get("/api/clickhouse/endpoints")) if e["id"] == prod["id"]
        )["environment_id"]
        admin.post(
            f"/api/employees/{editor_id}/grants",
            {"role": "editor", "scope": {"level": "environment", "id": env_id}},
        )
        signed_in(editor, editor_email)
        assert (
            editor.post(f"{url}/create_role", {"params": {"name": "dc_new_role"}}).status_code
            == 403
        )

        c = _ch()
        c.command("CREATE USER dc_app IDENTIFIED BY 'cancel-me-pw-1'")
        c.command("GRANT SELECT ON system.* TO dc_app")
        c.close()
        errors: list[str] = []

        def slow(user: str, password: str) -> None:
            client = clickhouse_connect.get_client(
                host=ip("ch"), port=8123, username=user, password=password
            )
            try:
                client.query(
                    "SELECT sleepEachRow(0.5) FROM numbers(60) SETTINGS max_block_size = 1"
                )
            except Exception as exc:
                errors.append(str(exc))
            finally:
                client.close()

        def query_id(user: str) -> str:
            for _ in range(20):
                c = _ch()
                rows = c.query(
                    "SELECT any(query_id) FROM system.processes WHERE user = {u:String}"
                    " AND query LIKE '%sleepEachRow%' AND query NOT LIKE '%system.processes%'",
                    parameters={"u": user},
                ).result_rows
                c.close()
                qid = rows[0][0] if rows else ""
                if qid:
                    return str(qid)
                time.sleep(0.25)
            raise AssertionError("query not running")

        own = threading.Thread(target=slow, args=("probe", TPW), daemon=True)
        own.start()
        r = editor.post(f"{url}/cancel_query", {"params": {"query_id": query_id("probe")}})
        assert r.status_code == 400 and "its own" in r.json()["error"]["message"]
        c = _ch()
        c.command("KILL QUERY WHERE user = 'probe' AND query LIKE '%sleepEachRow%' SYNC")
        c.close()
        own.join(timeout=10)

        other = threading.Thread(target=slow, args=("dc_app", "cancel-me-pw-1"), daemon=True)
        other.start()
        res = _ok(editor.post(f"{url}/cancel_query", {"params": {"query_id": query_id("dc_app")}}))
        assert "Cancel sent" in res["message"]
        other.join(timeout=15)
        assert not other.is_alive() and len(errors) == 2
        r = editor.post(f"{url}/cancel_query", {"params": {"query_id": "no-such-query"}})
        assert r.status_code == 400 and "already finished" in r.json()["error"]["message"]
        assert (
            editor.post(f"{url}/cancel_query", {"params": {"query_id": "x' OR 1=1 --"}}).status_code
            == 400
        )

        nobody_id, _ = make(engine)
        replies: list[dict[str, Any]] = []
        orig = rpc.reply
        rpc.reply = lambda _s, _id, body: replies.append(body)  # type: ignore[assignment]
        try:
            base = {"job_id": "5f0f0000-0000-4000-8000-000000000003", "actor_kind": "employee"}
            ClickHouseChangeTask().run(
                {
                    **base,
                    "actor_id": nobody_id,
                    "endpoint_id": prod["id"],
                    "op": "cancel_query",
                    "params": {"query_id": "q1"},
                }
            )
            assert replies[-1]["code"] == "forbidden"
            with Session(engine) as s:
                admin_id = s.execute(
                    select(Employee.id).where(Employee.email == admin_email)
                ).scalar_one()
            ClickHouseChangeTask().run(
                {
                    **base,
                    "actor_id": str(admin_id),
                    "endpoint_id": prod["id"],
                    "op": "create_role",
                    "params": {"name": "dc_new_role"},
                }
            )
            assert replies[-1]["code"] == "refused" and "approved request" in replies[-1]["message"]
        finally:
            rpc.reply = orig  # type: ignore[assignment]
        assert _scalar("SELECT count() FROM system.roles WHERE name = 'dc_new_role'") == 0


def test_units() -> None:
    assert quote_ident("a`b\\c") == "`a\\`b\\\\c`"
    assert ttl_days("ts + toIntervalDay(90)") == 90
    assert ttl_days("`ts` + INTERVAL 2 WEEK") == 14
    assert ttl_days("ts + toIntervalMonth(1) TO DISK 'cold'") is None
    assert ttl_days(None) is None
