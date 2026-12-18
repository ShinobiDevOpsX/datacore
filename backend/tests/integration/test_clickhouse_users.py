"""Simple ClickHouse users (Phase 17b) against a disposable ClickHouse 26.5: create with an
access level, edit by diff, delete; protected users; previews bound to the change."""

import json
from collections.abc import Iterator
from typing import Any

import clickhouse_connect
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditEvent
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_clickhouse_admin import _endpoint_with_login, _login_works, worker  # noqa: F401
from tests.integration.test_clickhouse_explorer import _ch
from tests.integration.test_connectivity import ip
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

DBS = ("dc17b_a", "dc17b_b", "dc17b_c")


def _clean() -> None:
    c = _ch()
    try:
        for (name,) in c.query(
            "SELECT name FROM system.users WHERE name LIKE 'dc17b%'"
        ).result_rows:
            c.command(f"DROP USER IF EXISTS `{name}`")
        c.command("DROP ROLE IF EXISTS dc17b_admins")
        for db in DBS:
            c.command(f"DROP DATABASE IF EXISTS {db}")
    finally:
        c.close()


@pytest.fixture
def dbs() -> Iterator[None]:
    _clean()
    c = _ch()
    for stmt in (
        "CREATE DATABASE dc17b_a",
        "CREATE TABLE dc17b_a.orders (id UInt32) ENGINE = MergeTree ORDER BY id",
        "INSERT INTO dc17b_a.orders VALUES (1), (2)",
        "CREATE DATABASE dc17b_b",
        "CREATE TABLE dc17b_b.items (id UInt32) ENGINE = MergeTree ORDER BY id",
        "CREATE TABLE dc17b_b.secrets (id UInt32) ENGINE = MergeTree ORDER BY id",
        "CREATE ROLE dc17b_admins",
        "GRANT ACCESS MANAGEMENT ON *.* TO dc17b_admins",
    ):
        c.command(stmt)
    c.close()
    yield
    _clean()


def _as(user: str, password: str, sql: str) -> Any:
    c = clickhouse_connect.get_client(host=ip("ch"), port=8123, username=user, password=password)
    try:
        return c.query(sql).result_rows
    finally:
        c.close()


def _denied(user: str, password: str, sql: str) -> bool:
    try:
        c = clickhouse_connect.get_client(
            host=ip("ch"), port=8123, username=user, password=password
        )
        c.command(sql)
        c.close()
    except Exception as exc:
        return "ACCESS_DENIED" in str(exc) or "Not enough privileges" in str(exc)
    return False


class Api:
    def __init__(self, b: Browser, ep: dict[str, Any]) -> None:
        self.b, self.url = b, f"/api/endpoints/{ep['id']}/clickhouse/changes"

    def __call__(self, op: str, code: int = 200, **params: Any) -> Any:
        r = self.b.post(f"{self.url}/{op}", {"params": params})
        assert r.status_code == code, r.text
        return r.json()

    def overview(self) -> dict[str, Any]:
        o = self("users_overview")
        return {**o, "by_name": {u["name"]: u for u in o["users"]}}

    def preview(self, **spec: Any) -> dict[str, Any]:
        return self("access_preview", **spec)

    def sqls(self, **spec: Any) -> list[str]:
        return [s["sql"] for s in self.preview(**spec)["statements"]]


def test_create_edit_delete(engine: Any, dbs: None, worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        ep = _endpoint_with_login(b)
        api = Api(b, ep)

        o = api.overview()
        names = [d["name"] for d in o["databases"]]
        assert {"dc17b_a", "dc17b_b"} <= set(names) and "system" not in names
        assert o["by_name"]["probe"]["protected"] == "DataCore's own login"
        assert o["presets"]["read_only"] == ["SELECT"]

        # Create: read-only on every database.
        spec = {"name": "dc17b_ro", "database": None, "level": "read_only"}
        plan = api.preview(**spec, new=True)
        sqls = [s["sql"] for s in plan["statements"]]
        assert sqls[0] == (
            "CREATE USER `dc17b_ro` IDENTIFIED WITH sha256_hash BY '<generated, shown once>'"
        )
        assert "GRANT SELECT ON `dc17b_a`.* TO `dc17b_ro`" in sqls
        assert "GRANT SELECT ON `dc17b_b`.* TO `dc17b_ro`" in sqls
        assert len(sqls) == 1 + len(names)
        assert any("created later" in n for n in plan["notes"])
        api("create_user_with_access", 400, **spec, fingerprint="0" * 64)  # not the preview
        made = api("create_user_with_access", **spec, fingerprint=plan["fingerprint"])
        pw = made["password"]
        assert _as("dc17b_ro", pw, "SELECT count() FROM dc17b_a.orders") == [(2,)]
        assert _denied("dc17b_ro", pw, "INSERT INTO dc17b_a.orders VALUES (3)")
        c = _ch()
        c.command("CREATE TABLE dc17b_a.later (id UInt32) ENGINE = MergeTree ORDER BY id")
        c.close()
        assert _as("dc17b_ro", pw, "SELECT count() FROM dc17b_a.later") == [(0,)]
        api("create_user_with_access", 400, **spec, fingerprint=plan["fingerprint"])  # exists
        user = api.overview()["by_name"]["dc17b_ro"]
        assert user["can_login"] and user["protected"] is None
        assert user["access"]["dc17b_a"] == {
            "level": "read_only",
            "privileges": ["SELECT"],
            "partial": [],
            "other": [],
        }
        # Nothing to change when asking for what it has.
        assert api.sqls(**spec) == []

        # A database created after the preview changes the plan: refused, preview again.
        spec2 = {"name": "dc17b_rw", "database": None, "level": "read_write"}
        stale = api.preview(**spec2, new=True)["fingerprint"]
        c = _ch()
        c.command("CREATE DATABASE dc17b_c")
        c.close()
        r = api("create_user_with_access", 400, **spec2, fingerprint=stale)
        assert "Preview again" in r["error"]["message"]
        assert "dc17b_rw" not in api.overview()["by_name"]

        # Edit: read-write on one database applies only the difference.
        one = {"name": "dc17b_ro", "database": "dc17b_a", "level": "read_write"}
        plan = api.preview(**one)
        assert [s["sql"] for s in plan["statements"]] == [
            "GRANT INSERT, ALTER UPDATE, ALTER DELETE ON `dc17b_a`.* TO `dc17b_ro`"
        ]
        assert plan["current"]["dc17b_a"]["level"] == "read_only"
        api("set_user_access", **one, fingerprint=plan["fingerprint"])
        _as("dc17b_ro", pw, "SELECT 1")
        c = clickhouse_connect.get_client(
            host=ip("ch"), port=8123, username="dc17b_ro", password=pw
        )
        c.command("INSERT INTO dc17b_a.orders VALUES (3)")
        c.close()
        access = api.overview()["by_name"]["dc17b_ro"]["access"]
        assert access["dc17b_a"]["level"] == "read_write"
        assert access["dc17b_b"]["level"] == "read_only"
        assert api.sqls(**one) == []

        # Custom: keeps SELECT, swaps the writes for OPTIMIZE.
        custom = {**one, "level": "custom", "privileges": ["SELECT", "OPTIMIZE"]}
        assert api.sqls(**custom) == [
            "REVOKE INSERT, ALTER UPDATE, ALTER DELETE ON `dc17b_a`.* FROM `dc17b_ro`",
            "GRANT OPTIMIZE ON `dc17b_a`.* TO `dc17b_ro`",
        ]
        api("access_preview", 400, **{**one, "privileges": ["SELECT"]})  # not custom
        api("access_preview", 400, **{**custom, "privileges": ["DROP DATABASE"]})

        # No access on one database.
        none = {"name": "dc17b_ro", "database": "dc17b_b", "level": "none"}
        plan = api.preview(**none)
        api("set_user_access", **none, fingerprint=plan["fingerprint"])
        assert _denied("dc17b_ro", pw, "SELECT count() FROM dc17b_b.items")

        # Hand-made grants: a table grant and the ALTER group are read correctly.
        c = _ch()
        c.command("CREATE USER dc17b_x IDENTIFIED WITH sha256_password BY 'x-test-only'")
        c.command("GRANT SELECT ON dc17b_b.items TO dc17b_x")
        c.command("GRANT ALTER ON dc17b_a.* TO dc17b_x")
        c.command("GRANT SELECT ON *.* TO dc17b_x")
        c.command("REVOKE SELECT ON dc17b_b.secrets FROM dc17b_x")
        c.close()
        x = api.overview()["by_name"]["dc17b_x"]["access"]
        assert x["dc17b_a"]["privileges"] == ["SELECT", "ALTER UPDATE", "ALTER DELETE"]
        assert "ALTER" in x["dc17b_a"]["other"] and x["dc17b_a"]["level"] == "custom"
        assert x["dc17b_b"]["partial"] == ["SELECT"]  # *.* minus one table
        # Read-only on dc17b_b: a GRANT on the database clears the table revoke.
        ro_b = {"name": "dc17b_x", "database": "dc17b_b", "level": "read_only"}
        plan = api.preview(**ro_b)
        assert [s["sql"] for s in plan["statements"]] == [
            "GRANT SELECT ON `dc17b_b`.* TO `dc17b_x`"
        ]
        api("set_user_access", **ro_b, fingerprint=plan["fingerprint"])
        assert api.overview()["by_name"]["dc17b_x"]["access"]["dc17b_b"]["level"] == "read_only"
        # Removing SELECT that comes from *.* revokes on this database only, and says so.
        none_b = {**ro_b, "level": "none"}
        plan = api.preview(**none_b)
        assert [s["sql"] for s in plan["statements"]] == [
            "REVOKE SELECT ON `dc17b_b`.* FROM `dc17b_x`"
        ]
        assert any("*.*" in n for n in plan["notes"])

        # Delete: typed confirmation, the exact statement, audit without the password.
        plan = api("drop_user_preview", name="dc17b_ro")
        assert [s["sql"] for s in plan["statements"]] == ["DROP USER `dc17b_ro`"]
        assert any("GRANT" in g for g in plan["current"]["grants"])
        r = api("drop_user", 400, name="dc17b_ro", confirm="nope", fingerprint=plan["fingerprint"])
        assert "confirm" in r["error"]["message"]
        api("drop_user", name="dc17b_ro", confirm="dc17b_ro", fingerprint=plan["fingerprint"])
        assert "dc17b_ro" not in api.overview()["by_name"]
        assert not _login_works("dc17b_ro", pw)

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
    actions = [e.action for e in events]
    assert "clickhouse.create_user_with_access" in actions
    assert "clickhouse.set_user_access" in actions
    assert "clickhouse.drop_user" in actions
    assert not any(a.endswith(("_preview", "users_overview")) for a in actions)
    dropped = next(
        e for e in events if e.action == "clickhouse.drop_user" and e.outcome == "success"
    )
    assert dropped.before and any("dc17b_a" in g for g in dropped.before["grants"])
    assert pw not in json.dumps([[e.before, e.detail] for e in events], default=str)


def test_protected_users_and_permissions(engine: Any, dbs: None, worker: None) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    _, reader = make(engine, perms=("connection.read", "clickhouse.read"))
    c = _ch()
    c.command("CREATE USER dc17b_boss IDENTIFIED WITH sha256_password BY 'x-test-only'")
    c.command("GRANT dc17b_admins TO dc17b_boss")
    c.close()
    with Browser() as b:
        signed_in(b, email)
        ep = _endpoint_with_login(b)
        api = Api(b, ep)
        o = api.overview()["by_name"]
        assert o["dc17b_boss"]["protected"] == "has administrative rights"
        for name in ("probe", "dc17b_boss"):
            r = api("access_preview", 400, name=name, database="dc17b_a", level="read_only")
            assert "doesn't change" in r["error"]["message"]
            api("drop_user_preview", 400, name=name)
        api("access_preview", 400, name="default", level="read_only", new=True)  # reserved
        api("access_preview", 400, name="dc17b_admins", level="read_only", new=True)  # a role
        api("access_preview", 400, name="Bad-Name", level="read_only", new=True)
        api(
            "create_user_with_access", 400, name="Bad-Name", level="read_only", fingerprint="0" * 64
        )
        api("access_preview", 400, name="dc17b_nobody", database="dc17b_a", level="read_only")
        api("access_preview", 400, name="dc17b_boss", database="system", level="read_only")

        # Production: changes need an approved request; previews don't.
        prod = Api(b, _endpoint_with_login(b, production=True))
        spec = {"name": "dc17b_p", "database": "dc17b_a", "level": "read_only"}
        fp = prod.preview(**spec, new=True)["fingerprint"]
        r = prod("create_user_with_access", 409, **spec, fingerprint=fp)
        assert r["error"]["code"] == "approval_required"

    with Browser() as b:
        signed_in(b, reader)
        api = Api(b, ep)
        assert "dc17b_boss" in api.overview()["by_name"]  # reading needs clickhouse.read only
        api("access_preview", 403, name="dc17b_boss", database="dc17b_a", level="read_only")
        api("drop_user_preview", 403, name="dc17b_boss")
