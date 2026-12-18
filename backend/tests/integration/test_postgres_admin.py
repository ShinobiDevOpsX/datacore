"""PostgreSQL changes against a disposable PostgreSQL 14 (Phase 4b)."""

import contextlib
import json
import threading
import time
from typing import Any

import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import rpc
from app.modules.audit.models import AuditEvent
from app.workers.tasks import PostgresChangeTask, PostgresReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, _ref, host, worker_settings  # noqa: F401
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_postgres_explorer import _pg14, sample  # noqa: F401

pytestmark = pytest.mark.integration

USER = "dc_app_user"


@pytest.fixture
def in_process_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    tasks = {
        "datacore.postgres.read": PostgresReadTask,
        "datacore.postgres.change": PostgresChangeTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)


def _drop_user(conn: psycopg.Connection[Any]) -> None:
    conn.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{USER}') THEN"  # type: ignore[arg-type]
        f" DROP OWNED BY {USER}; DROP ROLE {USER}; END IF; END $$"
    )


@pytest.fixture
def clean_user() -> None:
    with _pg14() as conn:
        _drop_user(conn)


def _endpoint_with_login(b: Browser, *, production: bool = False) -> dict[str, Any]:
    env = _env(b, is_production=production)
    return _endpoint(
        b,
        _cluster(b, env["id"])["id"],
        host=host("pg14"),
        username="probe",
        secret_ref=_ref("/pg14"),
        manage_username="probe",
        manage_secret_ref=_ref("/pg14"),
    )


def _login_works(password: str) -> bool:
    try:
        psycopg.connect(
            host=host("pg14"), user=USER, password=password, dbname="postgres", connect_timeout=3
        ).close()
    except psycopg.OperationalError:
        return False
    return True


def _has(privilege_sql: str) -> bool:
    with _pg14() as conn:
        row = conn.execute(privilege_sql).fetchone()  # type: ignore[arg-type]
        return bool(row and row[0])


def test_user_lifecycle_and_privileges(
    engine: Any,  # noqa: F811
    sample: None,  # noqa: F811
    clean_user: None,
    worker_settings: Any,  # noqa: F811
    in_process_worker: None,
) -> None:
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        # Without a management login the endpoint is read-only.
        env = _env(b)
        ro = _endpoint(
            b,
            _cluster(b, env["id"])["id"],
            host=host("pg14"),
            username="probe",
            secret_ref=_ref("/pg14"),
        )
        r = b.post(
            f"/api/endpoints/{ro['id']}/postgres/changes/create_user", {"params": {"name": USER}}
        )
        assert r.status_code == 400 and "no management login" in r.json()["error"]["message"]
        listed = {e["id"]: e for e in _ok(b.get("/api/postgres/endpoints"))}
        assert listed[ro["id"]]["changes_blocked"] and not listed[ro["id"]]["has_manage_login"]
        # Half a management login is refused.
        r = b.patch(f"/api/endpoints/{ro['id']}", {"manage_username": "probe"})
        assert r.status_code == 400

        ep = _endpoint_with_login(b)
        assert ep["manage_username"] == "probe" and ep["manage_secret_ref"]["path"] == "/pg14"
        listed = {e["id"]: e for e in _ok(b.get("/api/postgres/endpoints"))}
        assert listed[ep["id"]]["changes_blocked"] is None
        assert "postgres.role.manage" in listed[ep["id"]]["permissions"]
        url = f"/api/endpoints/{ep['id']}/postgres/changes"

        def change(op: str, code: int = 200, **params: Any) -> Any:
            res = b.post(f"{url}/{op}", {"params": params})
            assert res.status_code == code, res.text
            return res.json()

        # Create: generated password, works once, never in the audit log.
        created = change("create_user", name=USER, member_of=["reporting_ro"], connection_limit=5)
        password = created["password"]
        assert len(password) == 32 and _login_works(password)
        assert _has(f"SELECT pg_has_role('{USER}', 'reporting_ro', 'MEMBER')")
        attrs = "NOT rolsuper AND NOT rolcreaterole AND rolconnlimit = 5"
        assert _has(f"SELECT {attrs} FROM pg_roles WHERE rolname = '{USER}'")  # noqa: S608
        change("create_user", 400, name="Bad-Name")
        change("create_user", 400, name="other_user", member_of=["probe"])  # its own login
        change("create_user", 400, name="other_user", member_of=["pg_execute_server_program"])
        change("create_user", 400, name="probe")

        # Rotate: new password works, old one doesn't.
        rotated = change("rotate_password", name=USER)["password"]
        assert rotated != password and _login_works(rotated) and not _login_works(password)
        change("rotate_password", 400, name="probe")
        change("rotate_password", 400, name="pg_monitor")

        # Disable / enable login.
        change("set_login", name=USER, enabled=False)
        assert not _login_works(rotated)
        change("set_login", name=USER, enabled=True)
        assert _login_works(rotated)

        # KI-037: disabling can also end the login's open sessions.
        change("set_login", 400, name=USER, enabled=True, end_sessions=True)
        session = psycopg.connect(
            host=host("pg14"), user=USER, password=rotated, dbname="postgres", connect_timeout=3
        )
        msg = change("set_login", name=USER, enabled=False, end_sessions=True)["message"]
        assert "1 open session(s) ended" in msg, msg
        with pytest.raises(psycopg.OperationalError):
            session.execute("SELECT 1")
        session.close()
        change("set_login", name=USER, enabled=True)
        assert _login_works(rotated)

        # Membership in safe built-ins only.
        change("grant_membership", role="pg_monitor", member=USER)
        assert _has(f"SELECT pg_has_role('{USER}', 'pg_monitor', 'MEMBER')")
        change("revoke_membership", role="pg_monitor", member=USER)
        change("grant_membership", 400, role="pg_signal_backend", member=USER)

        # Privileges.
        tbl = {"grantee": USER, "database": "postgres", "schema": "app"}
        change(
            "grant", object_type="table", objects=["orders"], privileges=["select", "INSERT"], **tbl
        )
        assert _has(f"SELECT has_table_privilege('{USER}', 'app.orders', 'INSERT')")
        change("revoke", object_type="table", objects=["orders"], privileges=["INSERT"], **tbl)
        assert not _has(f"SELECT has_table_privilege('{USER}', 'app.orders', 'INSERT')")
        change("grant", object_type="sequence", all_in_schema=True, privileges=["USAGE"], **tbl)
        assert _has(f"SELECT has_sequence_privilege('{USER}', 'app.orders_id_seq', 'USAGE')")
        change("grant", object_type="schema", privileges=["USAGE"], **tbl)
        change("grant", object_type="function", all_in_schema=True, privileges=["EXECUTE"], **tbl)
        change(
            "grant",
            object_type="database",
            privileges=["CONNECT"],
            grantee=USER,
            database="postgres",
        )
        assert _has(f"SELECT has_database_privilege('{USER}', 'postgres', 'CONNECT')")
        change("grant", 400, object_type="table", objects=["orders"], privileges=["CONNECT"], **tbl)
        change(
            "grant",
            400,
            object_type="table",
            objects=["orders"],
            privileges=["SELECT"],
            **{**tbl, "grantee": "probe"},
        )
        change(
            "grant",
            400,
            object_type="table",
            objects=["orders"],
            privileges=["SELECT"],
            **{**tbl, "grantee": "PUBLIC"},
        )
        # A hostile object name is quoted, not executed.
        r = b.post(
            f"{url}/grant",
            {
                "params": {
                    **tbl,
                    "object_type": "table",
                    "objects": ["orders; DROP TABLE app.orders"],
                    "privileges": ["SELECT"],
                }
            },
        )
        assert r.status_code == 400 and "does not exist" in r.json()["error"]["message"]
        assert _has("SELECT to_regclass('app.orders') IS NOT NULL")
        assert b.post(f"{url}/drop_database", {"params": {}}).status_code == 404

    with Session(engine) as s:
        events = (
            s.execute(select(AuditEvent).where(AuditEvent.target == f"endpoint:{ep['id']}"))
            .scalars()
            .all()
        )
        dump = json.dumps([[e.action, e.outcome, e.detail, e.before] for e in events], default=str)
        assert password not in dump and rotated not in dump and TPW not in dump
        actions = {(e.action, e.outcome) for e in events}
        assert {
            ("postgres.create_user", "success"),
            ("postgres.rotate_password", "success"),
            ("postgres.grant", "success"),
            ("postgres.grant", "failure"),
        } <= actions
        disable = next(
            e for e in events if e.action == "postgres.set_login" and e.detail["enabled"] is False
        )
        assert disable.before == {"can_login": True}


def test_cancel_query_and_production(
    engine: Any,  # noqa: F811
    sample: None,  # noqa: F811
    worker_settings: Any,  # noqa: F811
    in_process_worker: None,
) -> None:
    _, admin_email = make(engine, "admin")
    editor_id, editor_email = make(engine)
    with Browser() as admin, Browser() as editor:
        signed_in(admin, admin_email)
        prod = _endpoint_with_login(admin, production=True)
        listed = {e["id"]: e for e in _ok(admin.get("/api/postgres/endpoints"))}
        assert listed[prod["id"]]["changes_blocked"] is None  # approvals decide (D-097)
        r = admin.post(
            f"/api/endpoints/{prod['id']}/postgres/changes/create_user",
            {"params": {"name": "x_user"}},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required"

        env_id = next(e["environment_id"] for e in listed.values() if e["id"] == prod["id"])
        admin.post(
            f"/api/employees/{editor_id}/grants",
            {"role": "editor", "scope": {"level": "environment", "id": env_id}},
        )
        signed_in(editor, editor_email)
        url = f"/api/endpoints/{prod['id']}/postgres/changes"
        # Editors cancel queries (allowed on production) but can't manage roles.
        assert editor.post(f"{url}/create_user", {"params": {"name": "x_user"}}).status_code == 403

        errors: list[str] = []

        def long_query() -> None:
            with _pg14() as conn:
                conn.execute("SET application_name = 'dc-long'")
                try:
                    conn.execute("SELECT pg_sleep(30)")
                except psycopg.errors.QueryCanceled as exc:
                    errors.append(type(exc).__name__)

        t = threading.Thread(target=long_query, daemon=True)
        t.start()
        time.sleep(1)
        with _pg14() as conn:
            row = conn.execute(
                "SELECT pid FROM pg_stat_activity WHERE application_name = 'dc-long'"
            ).fetchone()
        assert row
        # The endpoint's own login ran the query: DataCore refuses to cancel its own sessions.
        r = editor.post(f"{url}/cancel_query", {"params": {"pid": row[0]}})
        assert r.status_code == 400 and "its own" in r.json()["error"]["message"]
        with contextlib.suppress(psycopg.Error), _pg14() as conn:
            conn.execute("SELECT pg_cancel_backend(%s)", (row[0],))
        t.join(timeout=10)

        # A session of another user is cancelled.
        with _pg14() as conn:
            _drop_user(conn)
            conn.execute(f"CREATE ROLE {USER} LOGIN PASSWORD 'cancel-me-pw'")  # type: ignore[arg-type]

        def other_user_query() -> None:
            with psycopg.connect(
                host=host("pg14"), user=USER, password="cancel-me-pw", dbname="postgres"
            ) as conn:
                try:
                    conn.execute("SELECT pg_sleep(30)")
                except psycopg.errors.QueryCanceled as exc:
                    errors.append(type(exc).__name__)

        t = threading.Thread(target=other_user_query, daemon=True)
        t.start()
        time.sleep(1)
        with _pg14() as conn:
            row = conn.execute(
                "SELECT pid FROM pg_stat_activity WHERE usename = %s", (USER,)
            ).fetchone()
        assert row
        assert (
            "Cancel sent"
            in _ok(editor.post(f"{url}/cancel_query", {"params": {"pid": row[0]}}))["message"]
        )
        t.join(timeout=10)
        assert errors == ["QueryCanceled", "QueryCanceled"]
        r = editor.post(f"{url}/cancel_query", {"params": {"pid": 999999}})
        assert r.status_code == 400 and "already ended" in r.json()["error"]["message"]


def test_worker_rechecks_change(
    engine: Any,  # noqa: F811
    worker_settings: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_email = make(engine, "admin")
    nobody_id, _ = make(engine)
    with Browser() as b:
        signed_in(b, admin_email)
        ep = _endpoint_with_login(b)
        prod = _endpoint_with_login(b, production=True)
    replies: list[dict[str, Any]] = []
    monkeypatch.setattr(rpc, "reply", lambda _s, _id, body: replies.append(body))
    base = {
        "job_id": "5f0f0000-0000-4000-8000-000000000002",
        "actor_kind": "employee",
        "params": {"name": "w_user"},
    }
    PostgresChangeTask().run(
        {**base, "actor_id": nobody_id, "endpoint_id": ep["id"], "op": "create_user"}
    )
    assert replies[-1]["code"] == "forbidden"
    PostgresChangeTask().run(
        {**base, "actor_id": nobody_id, "endpoint_id": ep["id"], "op": "drop_database"}
    )
    assert replies[-1]["code"] == "forbidden"
    # An admin request queued for production without an approval is refused by the worker.
    with Session(engine) as s:
        from app.modules.employees.models import Employee

        admin_id = s.execute(select(Employee.id).where(Employee.email == admin_email)).scalar_one()
    PostgresChangeTask().run(
        {**base, "actor_id": str(admin_id), "endpoint_id": prod["id"], "op": "create_user"}
    )
    assert replies[-1]["code"] == "refused" and "approved request" in replies[-1]["message"]
    assert not _has("SELECT 1 FROM pg_roles WHERE rolname = 'w_user'")
