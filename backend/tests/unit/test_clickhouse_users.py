"""Summary and plan builder for simple ClickHouse users (Phase 17b), without a server."""

from typing import Any

import pytest

from app.adapters import clickhouse_admin as admin
from app.adapters import clickhouse_users as users
from app.adapters.base import ProbeError
from app.modules.approvals.plans import engine_kind

FP = "a" * 64
PARENTS = {
    "SELECT": "ALL",
    "INSERT": "ALL",
    "ALTER UPDATE": "ALTER TABLE",
    "ALTER DELETE": "ALTER TABLE",
    "ALTER TABLE": "ALTER",
    "ALTER": "ALL",
    "CREATE TABLE": "CREATE",
    "DROP TABLE": "DROP",
    "TRUNCATE": "ALL",
    "OPTIMIZE": "ALL",
}


def G(
    user: str,
    access: str,
    db: str | None = None,
    table: str | None = None,
    *,
    revoke: bool = False,
    role: str | None = None,
) -> users.Grant:
    return users.Grant(None if role else user, role, access, db, table, None, revoke)


def facts(grants: list[users.Grant] = (), role_grants: list[Any] = (), **kw: Any) -> users.Facts:  # type: ignore[assignment]
    ancestors = {}
    for leaf in users.MANAGED:
        up, p = set(), PARENTS.get(leaf)
        while p:
            up.add(p)
            p = PARENTS.get(p)
        ancestors[leaf] = up
    base: dict[str, Any] = {
        "databases": ["a", "b"],
        "users": {
            "u": {"storage": "local_directory", "auth": ["sha256_password"], "hosts": ["::/0"]},
            "probe": {"storage": "users_xml", "auth": [], "hosts": ["::/0"]},
            "boss": {"storage": "local_directory", "auth": [], "hosts": ["::/0"]},
        },
        "roles": {"admins", "readers"},
        "grants": list(grants),
        "role_grants": list(role_grants),
        "ancestors": ancestors,
    }
    base.update(kw)
    return users.Facts(**base)


def sqls(f: users.Facts, *, new: bool = False, **spec: Any) -> list[str]:
    p = users.AccessSpec(**{"name": "u", **spec})
    return [s.text for s in users.plan_access(f, p, {"probe"}, new=new).steps]


def test_registered_with_admin() -> None:
    for op in users.PARAMS:
        assert op in admin.PARAMS and admin.PERMISSION[op]
    assert admin.PERMISSION["users_overview"] == "clickhouse.read"
    assert admin.PERMISSION["drop_user"] == "clickhouse.access.manage"
    assert users.READS <= admin.ALLOWED_ON_PRODUCTION and users.READS <= admin.UNAUDITED
    assert (
        "drop_user" in admin.NEEDS_MANAGE_LOGIN and "users_overview" not in admin.NEEDS_MANAGE_LOGIN
    )
    assert set(users.PARAMS) <= admin.SLOW_OPS
    for op in ("create_user_with_access", "set_user_access", "drop_user"):
        assert engine_kind("clickhouse", op, {}) == "access_change"


def test_validation() -> None:
    v = admin.validate
    v("access_preview", {"name": "u", "level": "read_only"})
    v("access_preview", {"name": "u", "level": "custom", "privileges": ["SELECT"]})
    for bad in (
        {"name": "u", "level": "custom"},  # custom needs a list
        {"name": "u", "level": "read_only", "privileges": ["SELECT"]},
        {"name": "u", "level": "custom", "privileges": ["DROP DATABASE"]},
        {"name": "u", "level": "admin"},
        {"name": "u", "level": "read_only", "extra": 1},
    ):
        with pytest.raises(ProbeError):
            v("access_preview", bad)
    with pytest.raises(ProbeError, match="name"):
        v("create_user_with_access", {"name": "Bad-Name", "level": "read_only", "fingerprint": FP})
    with pytest.raises(ProbeError, match="fingerprint"):
        v("set_user_access", {"name": "u", "level": "read_only", "fingerprint": "x"})
    with pytest.raises(ProbeError, match="confirm"):
        v("drop_user", {"name": "u", "confirm": "v", "fingerprint": FP})
    v("drop_user", {"name": "u", "confirm": "u", "fingerprint": FP})


def test_summary_levels() -> None:
    f = facts([G("u", "SELECT", "a"), G("u", "SELECT", "b"), G("u", "INSERT", "b"),
               G("u", "ALTER", "b")])  # fmt: skip
    a = users.summarize(f, "u", "a")
    assert a == {"level": "read_only", "privileges": ["SELECT"], "partial": [], "other": []}
    b = users.summarize(f, "u", "b")
    assert b["privileges"] == ["SELECT", "INSERT", "ALTER UPDATE", "ALTER DELETE"]
    assert b["other"] == ["ALTER"] and b["level"] == "read_write"
    assert users.summarize(facts(), "u", "a")["level"] == "none"


def test_summary_partial_and_global() -> None:
    f = facts([G("u", "SELECT"), G("u", "SELECT", "b", "secret", revoke=True),
               G("u", "INSERT", "a", "t")])  # fmt: skip
    a = users.summarize(f, "u", "a")
    assert a["privileges"] == ["SELECT"] and a["partial"] == ["INSERT"] and a["level"] == "custom"
    b = users.summarize(f, "u", "b")
    assert b["privileges"] == [] and b["partial"] == ["SELECT"]
    # *.* revoked for a whole database
    f = facts([G("u", "SELECT"), G("u", "SELECT", "b", revoke=True)])
    assert users.summarize(f, "u", "b")["level"] == "none"
    assert users.summarize(f, "u", "a")["level"] == "read_only"


def test_plan_create_all_databases() -> None:
    texts = sqls(facts(), new=True, name="new_user", level="read_write")
    assert texts == [
        "CREATE USER `new_user` IDENTIFIED WITH sha256_hash BY '<generated, shown once>'",
        "GRANT SELECT, INSERT, ALTER UPDATE, ALTER DELETE ON `a`.* TO `new_user`",
        "GRANT SELECT, INSERT, ALTER UPDATE, ALTER DELETE ON `b`.* TO `new_user`",
    ]
    for name in ("u", "probe", "default", "readers"):
        with pytest.raises(ProbeError):
            sqls(facts(), new=True, name=name, level="read_only")
    with pytest.raises(ProbeError, match="access level"):
        sqls(facts(), new=True, name="x", level="none")


def test_plan_diff_only() -> None:
    f = facts([G("u", "SELECT", "a"), G("u", "INSERT", "a", "t")])
    assert sqls(f, database="a", level="read_only") == ["REVOKE INSERT ON `a`.* FROM `u`"]
    assert sqls(f, database="a", level="custom", privileges=["SELECT", "INSERT"]) == [
        "GRANT INSERT ON `a`.* TO `u`"  # makes the table grant database-wide
    ]
    assert sqls(f, database="b", level="none") == []
    with pytest.raises(ProbeError, match="system database"):
        sqls(f, database="system", level="read_only")


def test_plan_notes_and_hostile_names() -> None:
    f = facts([G("u", "SELECT"), G("u", "CREATE VIEW", "a")],
              role_grants=[("u", None, "readers")])  # fmt: skip
    plan = users.plan_access(
        f, users.AccessSpec(name="u", database="a", level="none"), {"probe"}, new=False
    )
    assert [s.text for s in plan.steps] == ["REVOKE SELECT ON `a`.* FROM `u`"]
    joined = " ".join(plan.notes)
    assert "*.*" in joined and "readers" in joined and "CREATE VIEW" in joined
    f = facts(databases=["we`ird"])
    assert (
        sqls(f, new=True, name="x", level="read_only")[1] == "GRANT SELECT ON `we\\`ird`.* TO `x`"
    )


def test_protected() -> None:
    f = facts([G("x", "ACCESS MANAGEMENT", role="admins")], role_grants=[("boss", None, "admins")])
    assert users._reason(f, "boss", {"probe"}) == "has administrative rights"
    assert users._reason(f, "probe", {"probe"}) == "DataCore's own login"
    assert users._reason(f, "u", {"probe"}) is None
    for name in ("boss", "probe", "nobody"):
        with pytest.raises(ProbeError):
            sqls(f, name=name, database="a", level="read_only")


def test_fingerprint_follows_statements() -> None:
    a = users.Plan(steps=[users.Step("a", "GRANT SELECT ON `a`.* TO `u`")])
    b = users.Plan(steps=[users.Step("a", "GRANT SELECT ON `a`.* TO `u`")])
    c = users.Plan(steps=[users.Step("b", "GRANT SELECT ON `a`.* TO `u`")])
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()
    assert a.public()["statements"] == [{"database": "a", "sql": "GRANT SELECT ON `a`.* TO `u`"}]
