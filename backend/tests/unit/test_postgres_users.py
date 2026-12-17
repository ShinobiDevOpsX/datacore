"""Plan and diff builder for simple PostgreSQL users (Phase 17a), without a database."""

from typing import Any

import pytest

from app.adapters import postgres_admin as admin
from app.adapters import postgres_users as users
from app.adapters.base import ProbeError
from app.modules.approvals.plans import engine_kind

FP = "a" * 64


def facts(**kw: Any) -> users.DbFacts:
    base: dict[str, Any] = {
        "name": "app",
        "me": "dc_manage",
        "owner": "dc_manage",
        "db_acl": {},
        "schemas": {"public": "dc_manage", "sales": "owner_role"},
        "schema_acl": {},
        "counts": {
            ("public", "table"): {"dc_manage": 3},
            ("public", "sequence"): {"dc_manage": 1},
            ("sales", "table"): {"owner_role": 2},
        },
        "held": {},
        "defaults": {},
        "creators": {"dc_manage": True, "owner_role": True},
    }
    base.update(kw)
    return users.DbFacts(**base)


def texts(f: users.DbFacts, user: str, level: str, **privs: list[str]) -> list[str]:
    spec = users.AccessSpec(name=user, level=level, privileges=privs)  # type: ignore[arg-type]
    stmts, _ = users.access_steps(f, user, spec.wanted())
    return [s.as_string(None) for s in stmts]


def test_read_only_from_nothing() -> None:
    out = texts(facts(), "ana", "read_only")
    assert out == [
        'GRANT CONNECT ON DATABASE "app" TO "ana"',
        'GRANT USAGE ON SCHEMA "public" TO "ana"',
        'GRANT USAGE ON SCHEMA "sales" TO "ana"',
        'GRANT SELECT ON ALL SEQUENCES IN SCHEMA "public" TO "ana"',
        'GRANT SELECT ON ALL TABLES IN SCHEMA "public" TO "ana"',
        'GRANT SELECT ON ALL TABLES IN SCHEMA "sales" TO "ana"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "dc_manage" GRANT USAGE ON SCHEMAS TO "ana"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "dc_manage" GRANT SELECT ON TABLES TO "ana"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "dc_manage" GRANT SELECT ON SEQUENCES TO "ana"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "owner_role" GRANT USAGE ON SCHEMAS TO "ana"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "owner_role" GRANT SELECT ON TABLES TO "ana"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "owner_role" GRANT SELECT ON SEQUENCES TO "ana"',
    ]


def _read_only_facts() -> users.DbFacts:
    dflt = {
        "schema": {"ana": {"USAGE"}},
        "table": {"ana": {"SELECT"}},
        "sequence": {"ana": {"SELECT"}},
    }
    return facts(
        db_acl={"ana": {"CONNECT"}},
        schema_acl={"public": {"ana": {"USAGE"}}, "sales": {"ana": {"USAGE"}}},
        held={
            ("public", "table"): {"ana": {"SELECT": 3}},
            ("public", "sequence"): {"ana": {"SELECT": 1}},
            ("sales", "table"): {"ana": {"SELECT": 2}},
        },
        defaults={"dc_manage": dflt, "owner_role": dflt},
    )


def test_nothing_to_do_when_state_matches_and_summary_says_read_only() -> None:
    f = _read_only_facts()
    assert texts(f, "ana", "read_only") == []
    s = users.summarize(f, "ana")
    assert s["level"] == "read_only" and not s["partial"]
    assert s["privileges"]["table"] == ["SELECT"]


def test_upgrade_to_read_write_only_adds() -> None:
    out = texts(_read_only_facts(), "ana", "read_write")
    assert 'GRANT DELETE, INSERT, UPDATE ON ALL TABLES IN SCHEMA "sales" TO "ana"' in out
    assert 'GRANT UPDATE, USAGE ON ALL SEQUENCES IN SCHEMA "public" TO "ana"' in out
    assert not any(t.startswith("REVOKE") or " REVOKE " in t for t in out)


def test_downgrade_to_none_revokes_everything() -> None:
    out = texts(_read_only_facts(), "ana", "none")
    assert 'REVOKE CONNECT ON DATABASE "app" FROM "ana"' in out
    assert 'REVOKE SELECT ON ALL TABLES IN SCHEMA "sales" FROM "ana"' in out
    assert (
        'ALTER DEFAULT PRIVILEGES FOR ROLE "owner_role" REVOKE SELECT ON TABLES FROM "ana"' in out
    )
    assert not any(t.startswith("GRANT") for t in out)


def test_partial_table_grants_are_completed_and_summarised_as_custom() -> None:
    f = _read_only_facts()
    f.held[("sales", "table")] = {"ana": {"SELECT": 1}}  # one of the two tables
    assert texts(f, "ana", "read_only") == ['GRANT SELECT ON ALL TABLES IN SCHEMA "sales" TO "ana"']
    s = users.summarize(f, "ana")
    assert s["level"] == "custom" and s["partial"]


def test_custom_privileges_and_owner_rights_are_kept() -> None:
    f = _read_only_facts()
    f.counts[("sales", "table")] = {"owner_role": 2, "ana": 1}
    out = texts(f, "ana", "custom", database=["CONNECT"], schema=["USAGE"])
    # It owns a table in sales: REVOKE ... ON ALL would take its owner rights too.
    assert 'REVOKE SELECT ON ALL TABLES IN SCHEMA "public" FROM "ana"' in out
    assert not any('"sales" FROM' in t for t in out)
    _, notes = users.access_steps(f, "ana", users.AccessSpec(name="ana", level="none").wanted())
    assert any("owns some tables in schema sales" in n for n in notes)


def test_unsettable_creator_is_a_note_not_a_statement() -> None:
    f = facts(creators={"dc_manage": True, "owner_role": False})
    out = texts(f, "ana", "read_only")
    assert not any('"owner_role"' in t for t in out)
    _, notes = users.access_steps(f, "ana", users.PRESETS["read_only"])
    assert any("owner_role creates" in n for n in notes)


def test_user_owned_objects_and_databases_are_skipped() -> None:
    f = facts(owner="ana", schemas={"mine": "ana"}, counts={("mine", "table"): {"ana": 4}})
    out = texts(f, "ana", "read_only")
    assert all("DATABASE" not in t and '"mine"' not in t for t in out)


def test_hostile_names_are_quoted() -> None:
    f = facts(schemas={'x"; DROP TABLE t; --': "dc_manage"}, counts={})
    out = texts(f, "ana", "read_only")
    assert 'GRANT USAGE ON SCHEMA "x""; DROP TABLE t; --" TO "ana"' in out


@pytest.mark.parametrize(
    "params",
    [
        {"name": "a", "level": "admin"},
        {"name": "a", "level": "read_only", "privileges": {"table": ["SELECT"]}},
        {"name": "a", "level": "custom", "privileges": {"table": ["CONNECT"]}},
        {"name": "a", "level": "custom", "privileges": {"role": ["SUPERUSER"]}},
        {"name": "a", "level": "custom", "extra": 1},
    ],
)
def test_bad_access_specs_are_refused(params: dict[str, Any]) -> None:
    with pytest.raises(ProbeError):
        admin.validate("access_preview", params)


def test_create_and_drop_requests() -> None:
    with pytest.raises(ProbeError):  # names are new-role names
        admin.validate(
            "create_user_with_access", {"name": "Bad", "level": "read_only", "fingerprint": FP}
        )
    with pytest.raises(ProbeError):  # a fingerprint is required
        admin.validate("set_user_access", {"name": "ana", "level": "read_only"})
    with pytest.raises(ProbeError):  # confirmation must repeat the name
        admin.validate("drop_user", {"name": "ana", "confirm": "an", "fingerprint": FP})
    admin.validate(
        "drop_user", {"name": "ana", "confirm": "ana", "fingerprint": FP, "reassign_to": "bob"}
    )


def test_plan_fingerprint_binds_the_statements() -> None:
    a = users.Plan(steps=[users.Step("app", "GRANT x", None)])
    b = users.Plan(steps=[users.Step("app", "GRANT y", None)])
    c = users.Plan(steps=[users.Step("other", "GRANT x", None)])
    assert len({a.fingerprint(), b.fingerprint(), c.fingerprint()}) == 3
    assert a.public()["fingerprint"] == a.fingerprint()


def test_registration_permissions_and_approval_kinds() -> None:
    assert admin.PERMISSION["drop_user"] == "postgres.role.manage"
    assert admin.ALSO_NEEDS["drop_user"] == ("postgres.privilege.manage",)
    assert admin.ALSO_NEEDS["create_user_with_access"] == ("postgres.privilege.manage",)
    # Previews and the overview change nothing: allowed on production, not audited.
    for op in ("users_overview", "access_preview", "drop_user_preview"):
        assert op in admin.ALLOWED_ON_PRODUCTION and op in admin.UNAUDITED
    for op in ("create_user_with_access", "set_user_access", "drop_user"):
        assert op not in admin.ALLOWED_ON_PRODUCTION and op not in admin.UNAUDITED
        assert op in admin.NEEDS_MANAGE_LOGIN
        assert engine_kind("postgres", op, {}) == "access_change"
    assert "users_overview" not in admin.NEEDS_MANAGE_LOGIN
    detail = admin.audit_detail("drop_user", {"name": "ana", "confirm": "ana", "fingerprint": FP})
    assert detail["name"] == "ana" and "password" not in detail
