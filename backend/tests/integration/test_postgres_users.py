"""Simple PostgreSQL users (Phase 17a) against disposable PostgreSQL 14 and 17."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.tasks import PostgresChangeTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, _ref, host, ip
from tests.integration.test_environments import _cluster, _endpoint, _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_postgres_admin import in_process_worker  # noqa: F401

pytestmark = pytest.mark.integration

RO, ALL, HEIR, SUPER = "dc17_ro", "dc17_all", "dc17_heir", "dc17_super"
DB_A, DB_B = "dc17_a", "dc17_b"
ROLES = (RO, ALL, HEIR, SUPER, "dc17_x")


@pytest.fixture
def worker_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Dev secrets and an allowlist for both PostgreSQL targets."""
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/pg14/PASSWORD": TPW, "datacore/dev/pg17/PASSWORD": TPW}))
    s = config.get_settings().model_copy(
        update={
            "secret_provider": "dev_file",
            "dev_secrets_file": str(f),
            "endpoint_allowed_networks": [f"{ip(n)}/32" for n in ("pg14", "pg17")],
        }
    )
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(secrets, "_provider", None)
    yield s
    secrets._provider = None


def _conn(target: str, db: str = "postgres", **kw: Any) -> psycopg.Connection[Any]:
    kw.setdefault("user", "probe")
    kw.setdefault("password", TPW)
    return psycopg.connect(host=host(target), dbname=db, autocommit=True, connect_timeout=5, **kw)


def _clean(target: str) -> None:
    with _conn(target) as c:
        dbs = [r[0] for r in c.execute("SELECT datname FROM pg_database WHERE datallowconn")]
        roles = [r[0] for r in c.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'dc17%'")]
        for db in dbs:
            if roles:
                with _conn(target, db) as d:
                    for r in roles:
                        d.execute(f'REASSIGN OWNED BY "{r}" TO probe')  # type: ignore[arg-type]
                        d.execute(f'DROP OWNED BY "{r}"')  # type: ignore[arg-type]
        for r in roles:
            c.execute(f'DROP ROLE "{r}"')  # type: ignore[arg-type]
        for db in (DB_A, DB_B):
            c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")  # type: ignore[arg-type]


@pytest.fixture(params=["pg14", "pg17"])
def target(request: pytest.FixtureRequest) -> Iterator[str]:
    name: str = request.param
    _clean(name)
    with _conn(name) as c:
        c.execute(f"CREATE DATABASE {DB_A}")  # type: ignore[arg-type]
        c.execute(f"CREATE DATABASE {DB_B}")  # type: ignore[arg-type]
    with _conn(name, DB_A) as c:
        c.execute("CREATE SCHEMA app; CREATE TABLE app.orders (id serial PRIMARY KEY, v text)")
    with _conn(name, DB_B) as c:
        c.execute("CREATE TABLE public.items (id int)")
    yield name
    _clean(name)


def _ep(b: Browser, target: str, *, production: bool = False) -> dict[str, Any]:
    env = _env(b, is_production=production)
    return _endpoint(
        b,
        _cluster(b, env["id"])["id"],
        host=host(target),
        username="probe",
        secret_ref=_ref(f"/{target}"),
        manage_username="probe",
        manage_secret_ref=_ref(f"/{target}"),
    )


def _can(target: str, user: str, password: str, db: str, statement: str) -> bool:
    try:
        with _conn(target, db, user=user, password=password) as c:
            c.execute(statement)  # type: ignore[arg-type]
    except psycopg.Error:
        return False
    return True


class Api:
    def __init__(self, b: Browser, endpoint_id: str) -> None:
        self.b = b
        self.url = f"/api/endpoints/{endpoint_id}/postgres/changes"

    def call(self, op: str, params: dict[str, Any], code: int = 200) -> Any:
        r = self.b.post(f"{self.url}/{op}", {"params": params})
        assert r.status_code == code, r.text
        return r.json()

    def error(self, op: str, params: dict[str, Any], code: int = 400) -> str:
        return str(self.call(op, params, code)["error"]["message"])

    def preview(self, **spec: Any) -> Any:
        return self.call("access_preview", spec)

    def set_access(self, op: str, **spec: Any) -> Any:
        new = op == "create_user_with_access"
        plan = self.preview(**spec, new=new)
        return self.call(op, {**spec, "fingerprint": plan["fingerprint"]})

    def drop(self, name: str, reassign_to: str | None = None) -> Any:
        extra = {"reassign_to": reassign_to} if reassign_to else {}
        plan = self.call("drop_user_preview", {"name": name, **extra})
        return self.call(
            "drop_user",
            {"name": name, "confirm": name, "fingerprint": plan["fingerprint"], **extra},
        )

    def access(self, user: str) -> dict[str, Any]:
        users = self.call("users_overview", {})["users"]
        return next(u for u in users if u["name"] == user)["access"]  # type: ignore[no-any-return]


def test_create_edit_delete(
    engine: Any,  # noqa: F811
    target: str,
    worker_settings: Any,
    in_process_worker: None,  # noqa: F811
) -> None:
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ep = _ep(b, target)
        api = Api(b, ep["id"])

        over = api.call("users_overview", {})
        assert {DB_A, DB_B} <= {d["name"] for d in over["databases"] if d["reachable"]}
        probe = next(u for u in over["users"] if u["name"] == "probe")
        assert probe["protected"]  # DataCore's own login (and superuser)

        # Create a read-only user on one database: the plan stays in that database.
        plan = api.preview(name=RO, database=DB_A, level="read_only", new=True)
        assert plan["statements"][0]["database"] is None
        assert "PASSWORD '<generated" in plan["statements"][0]["sql"]
        assert {s["database"] for s in plan["statements"][1:]} == {DB_A}
        sqls = [s["sql"] for s in plan["statements"]]
        assert f'GRANT CONNECT ON DATABASE "{DB_A}" TO "{RO}"' in sqls
        assert f'GRANT SELECT ON ALL TABLES IN SCHEMA "app" TO "{RO}"' in sqls
        assert any(s.startswith('ALTER DEFAULT PRIVILEGES FOR ROLE "probe"') for s in sqls)
        one = {"name": RO, "database": DB_A}
        created = api.call(
            "create_user_with_access",
            {**one, "level": "read_only", "fingerprint": plan["fingerprint"]},
        )
        pw = created["password"]
        assert len(pw) == 32
        assert _can(target, RO, pw, DB_A, "SELECT * FROM app.orders")
        assert not _can(target, RO, pw, DB_A, "INSERT INTO app.orders (v) VALUES ('x')")
        assert not _can(target, RO, pw, DB_B, "SELECT * FROM public.items")
        # A table created later is covered by the default privileges.
        with _conn(target, DB_A) as c:
            c.execute("CREATE TABLE app.later (id int)")
        assert _can(target, RO, pw, DB_A, "SELECT * FROM app.later")
        # Nothing left to do, and the overview says read-only on that database only.
        again = api.preview(name=RO, database=DB_A, level="read_only")
        assert again["statements"] == []
        access = api.access(RO)
        assert access[DB_A]["level"] == "read_only" and access[DB_B]["level"] == "none"
        # A plan that is no longer current is refused.
        msg = api.error(
            "set_user_access",
            {**one, "level": "read_write", "fingerprint": plan["fingerprint"]},
        )
        assert "changed since the preview" in msg

        # Edit: only the difference is applied.
        up = api.preview(name=RO, database=DB_A, level="read_write")
        assert up["statements"] and all("REVOKE" not in s["sql"] for s in up["statements"])
        assert up["current"][DB_A]["level"] == "read_only"
        api.call(
            "set_user_access",
            {"name": RO, "database": DB_A, "level": "read_write", "fingerprint": up["fingerprint"]},
        )
        assert _can(target, RO, pw, DB_A, "INSERT INTO app.orders (v) VALUES ('x')")
        assert api.access(RO)[DB_A]["level"] == "read_write"
        down = api.preview(name=RO, database=DB_A, level="read_only")
        assert down["statements"] and all("REVOKE" in s["sql"] for s in down["statements"])
        api.set_access("set_user_access", name=RO, database=DB_A, level="read_only")
        assert not _can(target, RO, pw, DB_A, "INSERT INTO app.orders (v) VALUES ('y')")
        assert _can(target, RO, pw, DB_A, "SELECT * FROM app.orders")
        custom = {"table": ["SELECT", "TRUNCATE"], "schema": ["USAGE"], "database": ["CONNECT"]}
        api.set_access("set_user_access", name=RO, database=DB_A, level="custom", privileges=custom)
        assert _can(target, RO, pw, DB_A, "TRUNCATE app.later")
        assert api.access(RO)[DB_A]["level"] == "custom"

        # All databases: every reachable one, future tables included, with the note.
        plan = api.preview(name=ALL, level="read_only", new=True)
        assert any("Databases created later" in n for n in plan["notes"])
        assert {DB_A, DB_B, "postgres"} <= {s["database"] for s in plan["statements"][1:]}
        pw_all = api.set_access("create_user_with_access", name=ALL, level="read_only")["password"]
        assert _can(target, ALL, pw_all, DB_B, "SELECT * FROM public.items")
        with _conn(target, DB_B) as c:
            c.execute("CREATE SCHEMA later; CREATE TABLE later.t (id int)")
        assert _can(target, ALL, pw_all, DB_B, "SELECT * FROM later.t")
        access = api.access(ALL)
        assert access[DB_A]["level"] == access[DB_B]["level"] == "read_only"

        # Delete a user that owns nothing: typed confirmation, then gone everywhere.
        plan = api.call("drop_user_preview", {"name": ALL})
        assert plan["blocked"] is None and plan["statements"][-1]["sql"] == f'DROP ROLE "{ALL}"'
        assert any(s["sql"].startswith("DROP OWNED") for s in plan["statements"])
        msg = api.error(
            "drop_user", {"name": ALL, "confirm": "dc17", "fingerprint": plan["fingerprint"]}
        )
        assert "confirm" in msg
        api.drop(ALL)
        with _conn(target) as c:
            assert c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ALL,)).fetchone() is None

        # Delete a user that owns objects: refused until a role takes them over.
        with _conn(target, DB_A) as c:
            c.execute(f"CREATE TABLE app.owned (id int); ALTER TABLE app.owned OWNER TO {RO}")  # type: ignore[arg-type]
            c.execute(f"CREATE ROLE {HEIR} NOLOGIN")  # type: ignore[arg-type]
        # Another user's access sets default privileges FOR ROLE dc17_ro (it owns a table now);
        # those entries are no objects of its own.
        api.set_access("create_user_with_access", name="dc17_x", database=DB_A, level="read_only")
        plan = api.call("drop_user_preview", {"name": RO})
        assert plan["blocked"] and "owns objects" in plan["blocked"]
        owned = next(o for o in plan["owned"] if o["database"] == DB_A)
        assert owned["count"] == 1 and "app.owned" in owned["objects"][0]
        msg = api.error(
            "drop_user", {"name": RO, "confirm": RO, "fingerprint": plan["fingerprint"]}
        )
        assert "owns objects" in msg
        assert "dc17_nobody" in api.error(
            "drop_user_preview", {"name": RO, "reassign_to": "dc17_nobody"}
        )
        plan = api.call("drop_user_preview", {"name": RO, "reassign_to": HEIR})
        assert plan["blocked"] is None
        assert f'REASSIGN OWNED BY "{RO}" TO "{HEIR}"' in [s["sql"] for s in plan["statements"]]
        result = api.drop(RO, reassign_to=HEIR)
        api.drop("dc17_x")
        assert "Ownership went to" in result["message"]
        with _conn(target, DB_A) as c:
            row = c.execute(
                "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'owned'"
            ).fetchone()
            assert row == (HEIR,)
            assert c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (RO,)).fetchone() is None

    with Session(engine) as s:
        events = (
            s.execute(select(AuditEvent).where(AuditEvent.target == f"endpoint:{ep['id']}"))
            .scalars()
            .all()
        )
    dump = json.dumps([[e.action, e.detail, e.before] for e in events], default=str)
    assert pw not in dump and pw_all not in dump and TPW not in dump
    actions = {(e.action, e.outcome) for e in events}
    assert {
        ("postgres.create_user_with_access", "success"),
        ("postgres.set_user_access", "success"),
        ("postgres.set_user_access", "failure"),
        ("postgres.drop_user", "success"),
        ("postgres.drop_user", "failure"),
    } <= actions
    assert not any(e.action.endswith(("_preview", "users_overview")) for e in events)
    edit = next(
        e for e in events if e.action == "postgres.set_user_access" and e.outcome == "success"
    )
    assert edit.before and DB_A in edit.before and edit.detail["statements"]


def test_protected_roles_permissions_and_worker_recheck(
    engine: Any,  # noqa: F811
    worker_settings: Any,
    in_process_worker: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = "pg14"
    _clean(target)
    with _conn(target) as c:
        c.execute(f"CREATE ROLE {SUPER} SUPERUSER NOLOGIN")  # type: ignore[arg-type]
        c.execute(f"CREATE ROLE {HEIR} NOLOGIN")  # type: ignore[arg-type]
    admin_id, admin_email = make(engine, "admin")
    viewer_id, viewer_email = make(engine, "viewer")
    roles_only_id, roles_only_email = make(
        engine, perms=("connection.read", "postgres.read", "postgres.role.manage")
    )
    try:
        with Browser() as admin, Browser() as viewer, Browser() as roles_only:
            signed_in(admin, admin_email)
            ep = _ep(admin, target)
            prod = _ep(admin, target, production=True)
            api = Api(admin, ep["id"])
            spec = {"database": "postgres", "level": "read_only"}
            for name, why in (
                ("probe", "logins it connects with"),
                ("postgres", "postgres role"),
                (SUPER, "privileged role"),
                ("pg_monitor", "privileged role"),
            ):
                assert why in api.error("access_preview", {"name": name, **spec})
                assert why in api.error("drop_user_preview", {"name": name})
            assert "reserved" in api.error("access_preview", {"name": "probe", **spec, "new": True})
            assert "already exists" in api.error(
                "access_preview", {"name": HEIR, **spec, "new": True}
            )
            over = {u["name"]: u for u in api.call("users_overview", {})["users"]}
            assert over[SUPER]["protected"] == "superuser"
            assert over[HEIR]["protected"] is None

            # Viewers see the users but can't plan or change anything.
            signed_in(viewer, viewer_email)
            v = Api(viewer, ep["id"])
            v.call("users_overview", {})
            v.call("access_preview", {"name": HEIR, **spec}, 403)
            v.call("drop_user_preview", {"name": HEIR}, 403)
            # Deleting needs both role and privilege management.
            signed_in(roles_only, roles_only_email)
            r = Api(roles_only, ep["id"])
            r.call("drop_user_preview", {"name": HEIR})
            fp = "0" * 64
            r.call("drop_user", {"name": HEIR, "confirm": HEIR, "fingerprint": fp}, 403)
            r.call("create_user_with_access", {"name": "dc17_x", **spec, "fingerprint": fp}, 403)

            # Production: previews work; changes need an approval.
            p = Api(admin, prod["id"])
            plan = p.preview(name="dc17_x", **spec, new=True)
            body = p.call(
                "create_user_with_access",
                {"name": "dc17_x", **spec, "fingerprint": plan["fingerprint"]},
                409,
            )
            assert body["error"]["code"] == "approval_required"

        # The worker checks again: permissions (both of them) and approvals.
        replies: list[dict[str, Any]] = []
        monkeypatch.setattr(rpc, "reply", lambda _s, _id, body: replies.append(body))
        params = {"name": HEIR, "confirm": HEIR, "fingerprint": "0" * 64}
        base = {"job_id": "5f0f0000-0000-4000-8000-000000000017", "actor_kind": "employee"}
        for actor in (viewer_id, roles_only_id):
            PostgresChangeTask().run(
                {**base, "actor_id": actor, "endpoint_id": ep["id"], "op": "drop_user",
                 "params": params}
            )  # fmt: skip
            assert replies[-1]["code"] == "forbidden"
        PostgresChangeTask().run(
            {**base, "actor_id": admin_id, "endpoint_id": prod["id"], "op": "drop_user",
             "params": params}
        )  # fmt: skip
        assert replies[-1]["code"] == "refused" and "approved request" in replies[-1]["message"]
        # A wrong fingerprint is refused by the worker too, and nothing is dropped.
        PostgresChangeTask().run(
            {**base, "actor_id": admin_id, "endpoint_id": ep["id"], "op": "drop_user",
             "params": params}
        )  # fmt: skip
        assert replies[-1]["code"] == "refused" and "Preview again" in replies[-1]["message"]
        with _conn(target) as c:
            assert c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (HEIR,)).fetchone()
    finally:
        _clean(target)


def test_createdb_only_role_is_delete_only(
    engine: Any,  # noqa: F811
    worker_settings: Any,
    in_process_worker: None,  # noqa: F811
) -> None:
    """A role whose only extra right is CREATEDB can be deleted, with a warning, but not
    edited; one with any other administrative right stays protected."""
    target = "pg17"
    _clean(target)
    cdb, admin_like = "dc17_cdb", "dc17_cdb_cr"
    with _conn(target) as c:
        c.execute(f"CREATE ROLE {cdb} LOGIN CREATEDB")  # type: ignore[arg-type]
        c.execute(f"CREATE ROLE {admin_like} LOGIN CREATEDB CREATEROLE")  # type: ignore[arg-type]
    _, admin_email = make(engine, "admin")
    try:
        with Browser() as admin:
            signed_in(admin, admin_email)
            api = Api(admin, _ep(admin, target)["id"])
            over = {u["name"]: u for u in api.call("users_overview", {})["users"]}
            assert over[cdb]["protected"] is None and over[cdb]["delete_only"] is True
            assert over[admin_like]["protected"] == "administrative role"
            assert over[admin_like]["delete_only"] is False
            spec = {"database": "postgres", "level": "read_only"}
            assert "privileged role" in api.error("access_preview", {"name": cdb, **spec})
            assert "privileged role" in api.error("drop_user_preview", {"name": admin_like})

            plan = api.call("drop_user_preview", {"name": cdb})
            assert any("can create databases" in n for n in plan["notes"])
            api.drop(cdb)
        with _conn(target) as c:
            assert not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (cdb,)).fetchone()
            assert c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (admin_like,)).fetchone()
    finally:
        _clean(target)


def test_membership_in_admin_role_is_protected(
    engine: Any,  # noqa: F811
    worker_settings: Any,
    target: str,
    in_process_worker: None,  # noqa: F811
) -> None:
    """KI-140: a role that can SET ROLE to a superuser (or a risky pg_* role), directly or
    through another role, is as protected as the superuser itself."""
    su, mid, bob, wrap, alice = "dc17_su", "dc17_mid", "dc17_bob", "dc17_wrap", "dc17_alice"
    with _conn(target) as c:
        c.execute(f"CREATE ROLE {su} SUPERUSER NOLOGIN")  # type: ignore[arg-type]
        c.execute(f"CREATE ROLE {mid} NOLOGIN IN ROLE {su}")  # type: ignore[arg-type]
        c.execute(f"CREATE ROLE {bob} LOGIN IN ROLE {mid}")  # type: ignore[arg-type]
        c.execute(f"CREATE ROLE {wrap} NOLOGIN IN ROLE pg_execute_server_program")  # type: ignore[arg-type]
        c.execute(f"CREATE ROLE {alice} LOGIN")  # type: ignore[arg-type]
    _, admin_email = make(engine, "admin")
    with Browser() as admin:
        signed_in(admin, admin_email)
        api = Api(admin, _ep(admin, target)["id"])
        over = {u["name"]: u for u in api.call("users_overview", {})["users"]}
        assert over[bob]["protected"] == "member of an administrative role"
        assert over[wrap]["protected"] == "member of an administrative role"
        assert over[alice]["protected"] is None

        assert "privileged role" in api.error("rotate_password", {"name": bob})
        assert "privileged role" in api.error("set_login", {"name": bob, "enabled": False})
        msg = api.error("grant_membership", {"role": wrap, "member": alice})
        assert "administrative rights" in msg
        assert "administrative rights" in api.error(
            "grant_membership", {"role": mid, "member": alice}
        )
        spec = {"database": "postgres", "level": "read_only"}
        assert "privileged role" in api.error("access_preview", {"name": bob, **spec})
        assert "privileged role" in api.error("drop_user_preview", {"name": bob})
    with _conn(target) as c:
        members = c.execute(
            "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member"
            " WHERE r.rolname = %s",
            (alice,),
        ).fetchone()
        assert members is not None and members[0] == 0
