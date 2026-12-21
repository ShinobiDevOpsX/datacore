"""Environments, clusters, endpoints and environment-scoped access (Phase 3a)."""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.access.catalog import BUILTIN_ROLES
from app.modules.access.models import Role, RolePermission
from app.modules.audit.models import AuditEvent
from app.modules.environments.models import Environment
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration


def _uniq(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex[:6]}"


def _ok(r: Any, code: int = 200) -> Any:
    assert r.status_code == code, r.text
    return r.json()


# Where test endpoint secrets live (KI-139): every test environment allows the dev folder.
DEV_SCOPE = {"project": "datacore", "environment": "dev", "path": "/"}


def _env(b: Browser, **extra: Any) -> dict[str, Any]:
    body = {"name": _uniq("Env"), "secret_scope": DEV_SCOPE, **extra}
    return _ok(b.post("/api/environments", body), 201)


def _cluster(b: Browser, env_id: str, engine_: str = "postgresql") -> dict[str, Any]:
    name = _uniq("c")
    env = _ok(
        b.post(f"/api/environments/{env_id}/clusters", {"name": name, "engine": engine_}), 201
    )
    return next(c for c in env["clusters"] if c["name"] == name)


def _endpoint(b: Browser, cluster_id: str, **extra: Any) -> dict[str, Any]:
    body = {
        "name": _uniq("ep"),
        "host": "db.internal.example",
        "port": 5432,
        "username": "datacore_ro",
        "secret_ref": {"project": "datacore", "environment": "dev", "path": "/pg", "key": "PW"},
        **extra,
    }
    env = _ok(b.post(f"/api/clusters/{cluster_id}/endpoints", body), 201)
    cluster = next(c for c in env["clusters"] if c["id"] == cluster_id)
    return next(e for e in cluster["endpoints"] if e["name"] == body["name"])


def test_no_seeded_environments_and_roles_match_catalog(engine: Any) -> None:  # noqa: F811
    with Session(engine) as s:
        # New installs seed no environments (D-135); tests create their own.
        assert not s.execute(
            select(Environment.slug).where(
                Environment.slug.in_(("staging", "uat", "production", "data-production"))
            )
        ).first()
        for key, (_, _, perms, _) in BUILTIN_ROLES.items():
            db_perms = set(
                s.execute(
                    select(RolePermission.permission)
                    .join(Role, Role.id == RolePermission.role_id)
                    .where(Role.key == key)
                ).scalars()
            )
            assert db_perms == set(perms), key


def test_default_deny(engine: Any) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    _, email = make(engine)
    with Browser() as admin, Browser() as b:
        signed_in(admin, admin_email)
        env = _env(admin)
        signed_in(b, email)
        assert _ok(b.get("/api/environments")) == []
        assert b.get(f"/api/environments/{env['id']}").status_code == 404
        assert b.post("/api/environments", {"name": _uniq("Nope")}).status_code == 403
        r = b.patch(f"/api/environments/{env['id']}", {"name": "x"})
        assert r.status_code == 404  # no existence leak


def test_admin_manages_hierarchy_with_validation_and_audit(engine: Any) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        env = _env(b, description="test env")
        assert env["slug"].startswith("env-") and env["can_manage"]
        dup = b.post("/api/environments", {"name": env["name"].upper()})
        assert dup.status_code == 400  # names are unique case-insensitively
        bad = b.post("/api/environments", {"name": "Ok", "slug": "Bad Slug"})
        assert bad.status_code == 400

        pg = _cluster(b, env["id"])
        ep = _endpoint(b, pg["id"])
        assert ep["secret_ref"]["path"] == "/pg" and ep["has_secret"]
        assert ep["health_status"] == "unknown" and ep["effective_status"] == "active"

        for host in ("http://db", "db:5432", "a b", "user@db", "-bad.example"):
            r = b.post(
                f"/api/clusters/{pg['id']}/endpoints",
                {"name": _uniq("x"), "host": host, "port": 5432},
            )
            assert r.status_code == 400, host
        r = b.post(
            f"/api/clusters/{pg['id']}/endpoints",
            {"name": _uniq("x"), "host": "db", "port": 5432, "admin_port": 9644},
        )
        assert r.status_code == 400  # Admin API is Redpanda-only
        rp = _cluster(b, env["id"], "redpanda")
        assert _endpoint(b, rp["id"], port=9092, admin_port=9644, secret_ref=None)["admin_port"]
        redis = _cluster(b, env["id"], "redis")
        r = b.post(
            f"/api/clusters/{redis['id']}/endpoints",
            {"name": _uniq("x"), "host": "10.0.0.5", "port": 6379, "database": "app"},
        )
        assert r.status_code == 400
        bad_ref = {"project": "p", "environment": "dev", "path": "/../etc", "key": "K"}
        r = b.post(
            f"/api/clusters/{pg['id']}/endpoints",
            {"name": _uniq("x"), "host": "db", "port": 5432, "secret_ref": bad_ref},
        )
        assert r.status_code == 400

        # Changing connection identity resets health; explicit null clears a field.
        upd = _ok(b.patch(f"/api/endpoints/{ep['id']}", {"host": "db2.example", "username": None}))
        ep2 = next(e for c in upd["clusters"] for e in c["endpoints"] if e["id"] == ep["id"])
        assert ep2["host"] == "db2.example" and ep2["username"] is None

    with Session(engine) as s:
        actions = set(
            s.execute(
                select(AuditEvent.action).where(AuditEvent.environment_id == uuid.UUID(env["id"]))
            ).scalars()
        )
        assert {"environment.create", "cluster.create", "endpoint.create", "endpoint.update"} <= (
            actions
        )


def test_environment_scoped_grants(engine: Any) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        env_a, env_b = _env(admin), _env(admin)
        c1, c2 = _cluster(admin, env_a["id"]), _cluster(admin, env_a["id"])
        ep1 = _endpoint(admin, c1["id"])
        ep_hidden = _endpoint(admin, c1["id"])
        _endpoint(admin, c2["id"])
        _cluster(admin, env_b["id"])

        grant = _ok(
            admin.post(
                f"/api/employees/{user_id}/grants",
                {"role": "viewer", "scope": {"level": "environment", "id": env_a["id"]}},
            ),
            201,
        )
        assert grant["scope_label"] == env_a["name"]
        _ok(
            admin.post(
                f"/api/employees/{user_id}/grants",
                {
                    "permission": "connection.manage",
                    "scope": {"level": "cluster", "id": c1["id"]},
                },
            ),
            201,
        )
        _ok(
            admin.post(
                f"/api/employees/{user_id}/grants",
                {
                    "permission": "connection.read",
                    "effect": "deny",
                    "scope": {"level": "endpoint", "id": ep_hidden["id"]},
                },
            ),
            201,
        )

        signed_in(user, user_email)
        listed = {e["id"] for e in _ok(user.get("/api/environments"))}
        assert env_a["id"] in listed and env_b["id"] not in listed
        assert user.get(f"/api/environments/{env_b['id']}").status_code == 404

        detail = _ok(user.get(f"/api/environments/{env_a['id']}"))
        assert not detail["can_manage"] and not detail["can_add_clusters"]
        by_id = {c["id"]: c for c in detail["clusters"]}
        ids_c1 = {e["id"] for e in by_id[c1["id"]]["endpoints"]}
        assert ep1["id"] in ids_c1 and ep_hidden["id"] not in ids_c1  # deny wins
        assert by_id[c1["id"]]["can_manage"] and not by_id[c2["id"]]["can_manage"]
        mine = next(e for e in by_id[c1["id"]]["endpoints"] if e["id"] == ep1["id"])
        assert mine["secret_ref"] is not None  # may manage c1
        other = by_id[c2["id"]]["endpoints"][0]
        assert other["secret_ref"] is None and other["has_secret"]  # read-only: no reference

        assert user.patch(f"/api/environments/{env_a['id']}", {"name": "x"}).status_code == 403
        _endpoint(user, c1["id"])  # allowed in c1
        r = user.post(
            f"/api/clusters/{c2['id']}/endpoints", {"name": "x", "host": "db", "port": 5432}
        )
        assert r.status_code == 403
        assert user.patch(f"/api/endpoints/{ep_hidden['id']}", {"port": 1}).status_code == 404


def test_scope_grant_rules(engine: Any) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    user_id, _ = make(engine)
    with Browser() as admin:
        signed_in(admin, admin_email)
        env = _env(admin)
        scope = {"level": "environment", "id": env["id"]}
        url = f"/api/employees/{user_id}/grants"
        r = admin.post(url, {"permission": "employee.read", "scope": scope})
        assert r.status_code == 400 and "organization-wide" in r.json()["error"]["message"]
        assert admin.post(url, {"role": "admin", "scope": scope}).status_code == 400
        missing = {"level": "environment", "id": str(uuid.uuid4())}
        assert admin.post(url, {"role": "viewer", "scope": missing}).status_code == 400
        assert admin.post(url, {"role": "viewer", "scope": scope}).status_code == 201


def test_production_flag_needs_org_scope(engine: Any) -> None:  # noqa: F811
    _, admin_email = make(engine, "admin")
    user_id, user_email = make(engine)
    with Browser() as admin, Browser() as user:
        signed_in(admin, admin_email)
        env = _env(admin, is_production=True)
        scope = {"level": "environment", "id": env["id"]}
        for perm in ("environment.read", "environment.manage"):
            admin.post(f"/api/employees/{user_id}/grants", {"permission": perm, "scope": scope})
        signed_in(user, user_email)
        new_name = _uniq("Renamed")
        assert _ok(user.patch(f"/api/environments/{env['id']}", {"name": new_name}))["name"] == (
            new_name
        )
        r = user.patch(f"/api/environments/{env['id']}", {"is_production": False})
        assert r.status_code == 403
        assert user.post("/api/environments", {"name": _uniq("New")}).status_code == 403


def test_archive_and_restore(engine: Any) -> None:  # noqa: F811
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        env = _env(b)
        c = _cluster(b, env["id"])
        ep = _endpoint(b, c["id"])
        _ok(b.post(f"/api/environments/{env['id']}/status", {"status": "disabled"}))
        d = _ok(b.get(f"/api/environments/{env['id']}"))
        assert d["clusters"][0]["endpoints"][0]["effective_status"] == "disabled"

        _ok(b.post(f"/api/environments/{env['id']}/status", {"status": "archived"}))
        assert env["id"] not in {e["id"] for e in _ok(b.get("/api/environments"))}
        archived = _ok(b.get("/api/environments?include_archived=true"))
        assert env["id"] in {e["id"] for e in archived}
        assert b.patch(f"/api/environments/{env['id']}", {"name": "x"}).status_code == 400
        r = b.post(f"/api/environments/{env['id']}/clusters", {"name": "n", "engine": "redis"})
        assert r.status_code == 400
        assert b.patch(f"/api/endpoints/{ep['id']}", {"port": 6543}).status_code == 400

        _ok(b.post(f"/api/environments/{env['id']}/status", {"status": "active"}))
        assert _ok(b.patch(f"/api/endpoints/{ep['id']}", {"port": 6543}))


def test_kafka_redpanda_engine_switch(engine: Any) -> None:  # noqa: F811
    """A cluster registered as the wrong one of Kafka / Redpanda can switch; others can't."""
    _, email = make(engine, "admin")
    with Browser() as b:
        signed_in(b, email)
        env = _env(b)
        rp = _cluster(b, env["id"], "redpanda")
        ep = _endpoint(b, rp["id"], port=9092, admin_port=9644, superusers=["admin"])

        def switch(cluster_id: str, to: str, code: int = 200) -> Any:
            r = b.patch(f"/api/clusters/{cluster_id}", {"engine": to})
            assert r.status_code == code, r.text
            return r.json()

        detail = switch(rp["id"], "kafka")
        c = next(x for x in detail["clusters"] if x["id"] == rp["id"])
        e = next(x for x in c["endpoints"] if x["id"] == ep["id"])
        assert c["engine"] == "kafka"
        assert e["admin_port"] is None and e["superusers"] == ["admin"]  # Redpanda-only field
        assert e["host"] == ep["host"] and e["username"] == ep["username"]  # login kept

        detail = switch(rp["id"], "redpanda")
        assert next(x for x in detail["clusters"] if x["id"] == rp["id"])["engine"] == "redpanda"
        _ok(b.patch(f"/api/endpoints/{ep['id']}", {"admin_port": 9644}))

        pg = _cluster(b, env["id"])
        r = b.patch(f"/api/clusters/{pg['id']}", {"engine": "kafka"})
        assert r.status_code == 400 and "Kafka and Redpanda" in r.text
        assert b.patch(f"/api/clusters/{rp['id']}", {"engine": "redis"}).status_code in (400, 422)

    with Session(engine) as s:
        events = (
            s.execute(
                select(AuditEvent)
                .where(AuditEvent.action == "cluster.update")
                .where(AuditEvent.target == f"cluster:{rp['id']}")
                .order_by(AuditEvent.occurred_at)
            )
            .scalars()
            .all()
        )
    assert [(e.before["engine"], e.after["engine"]) for e in events] == [
        ("redpanda", "kafka"),
        ("kafka", "redpanda"),
    ]
