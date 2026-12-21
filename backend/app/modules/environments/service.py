"""Environment, cluster and endpoint management (Phase 3a).

Authorization: grants are loaded once per call and evaluated per object, so visibility
follows scope inheritance and deny-wins exactly as `authorize()` does. An object the
actor can't read is reported as not found (no existence leak, THREAT_MODEL T5)."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.access.authz import Actor, Grant, ScopeLevel, ScopePath, authorize, evaluate
from app.modules.access.service import ORG_ID, ORG_SCOPE, decode_scope, encode_scope, load_grants
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.environments.models import (
    ENDPOINT_ROLES,
    ENGINES,
    SASL_MECHANISMS,
    STATUSES,
    TLS_MODES,
    Cluster,
    Endpoint,
    Environment,
)


class EnvError(Exception):
    """`message` is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFound(EnvError):
    def __init__(self, what: str = "Not found.") -> None:
        super().__init__(what)


class Refused(EnvError):
    pass


# ---------------------------------------------------------------- scopes


def env_scope(env_id: UUID) -> ScopePath:
    return ScopePath(((ScopeLevel.ORGANIZATION, ORG_ID), (ScopeLevel.ENVIRONMENT, str(env_id))))


def cluster_scope(c: Cluster) -> ScopePath:
    return ScopePath((*env_scope(c.environment_id).parts, (ScopeLevel.CLUSTER, str(c.id))))


def endpoint_scope(c: Cluster, e: Endpoint) -> ScopePath:
    return ScopePath((*cluster_scope(c).parts, (ScopeLevel.CONNECTION, str(e.id))))


SCOPE_LEVELS = {
    "environment": ScopeLevel.ENVIRONMENT,
    "cluster": ScopeLevel.CLUSTER,
    "endpoint": ScopeLevel.CONNECTION,
}


async def resolve_scope(db: AsyncSession, level: str, ident: UUID) -> ScopePath:
    """Builds a scope path from IDs looked up server-side (never from client strings)."""
    if level == "environment":
        env = await db.get(Environment, ident)
        if env is None:
            raise NotFound("Environment not found.")
        return env_scope(env.id)
    if level == "cluster":
        c = await db.get(Cluster, ident)
        if c is None:
            raise NotFound("Cluster not found.")
        return cluster_scope(c)
    if level == "endpoint":
        e = await db.get(Endpoint, ident)
        c = await db.get(Cluster, e.cluster_id) if e else None
        if e is None or c is None:
            raise NotFound("Endpoint not found.")
        return endpoint_scope(c, e)
    raise Refused("Unknown scope level.")


async def scope_labels(db: AsyncSession, paths: Iterable[str]) -> dict[str, str]:
    """Human labels for stored scope paths, e.g. "Production / pg-main / primary"."""
    ids: dict[ScopeLevel, set[UUID]] = {lvl: set() for lvl in SCOPE_LEVELS.values()}
    decoded = {}
    for raw in set(paths):
        scope = decode_scope(raw)
        decoded[raw] = scope
        for lvl, ident in scope.parts[1:]:
            if lvl in ids:
                ids[lvl].add(UUID(ident))
    names: dict[tuple[ScopeLevel, str], str] = {}
    for model, lvl in (
        (Environment, ScopeLevel.ENVIRONMENT),
        (Cluster, ScopeLevel.CLUSTER),
        (Endpoint, ScopeLevel.CONNECTION),
    ):
        if ids[lvl]:
            rows = await db.execute(select(model.id, model.name).where(model.id.in_(ids[lvl])))
            names.update({(lvl, str(i)): n for i, n in rows.all()})
    out = {}
    for raw, scope in decoded.items():
        if scope == ORG_SCOPE:
            out[raw] = "Organization"
        else:
            out[raw] = " / ".join(names.get(p, "(deleted)") for p in scope.parts[1:])
    return out


# ---------------------------------------------------------------- validation

_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_REF_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_REF_ENV = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_REF_PATH = re.compile(r"^/(?:[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)?$")
_REF_KEY = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:63].strip("-")


def clean_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= 100:
        raise Refused("Name must be 1 to 100 characters.")
    if any(ord(ch) < 32 for ch in name):
        raise Refused("Name contains control characters.")
    return name


def clean_slug(slug: str) -> str:
    if not _SLUG.match(slug):
        raise Refused("Slug may use lowercase letters, digits and hyphens (1 to 63 characters).")
    return slug


def clean_host(host: str) -> str:
    """A bare hostname or IP address: no scheme, port, path or credentials."""
    host = host.strip().lower().rstrip(".")
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    if not host or len(host) > 253 or not all(_LABEL.match(p) for p in host.split(".")):
        raise Refused("Host must be a hostname or IP address, without scheme or port.")
    return host


def clean_secret_ref(ref: dict[str, Any] | None) -> dict[str, str] | None:
    if ref is None:
        return None
    if set(ref) != {"project", "environment", "path", "key"} or not all(
        isinstance(v, str) for v in ref.values()
    ):
        raise Refused("Secret reference needs project, environment, path and key.")
    if (
        not _REF_PROJECT.match(ref["project"])
        or not _REF_ENV.match(ref["environment"])
        or not _REF_PATH.match(ref["path"])
        or ".." in ref["path"]
        or not _REF_KEY.match(ref["key"])
    ):
        raise Refused("Secret reference contains invalid characters.")
    return {k: ref[k] for k in ("project", "environment", "path", "key")}


def clean_secret_scope(scope: dict[str, Any] | None) -> dict[str, str] | None:
    """An environment's secret location: an Infisical project, environment and folder."""
    if scope is None:
        return None
    if set(scope) != {"project", "environment", "path"} or not all(
        isinstance(v, str) for v in scope.values()
    ):
        raise Refused("Secret location needs project, environment and path.")
    path = scope["path"].rstrip("/") or "/"
    if (
        not _REF_PROJECT.match(scope["project"])
        or not _REF_ENV.match(scope["environment"])
        or not _REF_PATH.match(path)
        or ".." in path
    ):
        raise Refused("Secret location contains invalid characters.")
    return {"project": scope["project"], "environment": scope["environment"], "path": path}


def secret_ref_inside(scope: dict[str, Any] | None, ref: dict[str, Any] | None) -> bool:
    """Whether a secret reference sits inside an environment's secret location (KI-139).
    No reference is always fine; a reference with no location set is not."""
    if ref is None:
        return True
    if scope is None:
        return False
    folder = scope["path"].rstrip("/")
    path = str(ref.get("path", ""))
    return (
        ref.get("project") == scope["project"]
        and ref.get("environment") == scope["environment"]
        and (not folder or path == folder or path.startswith(folder + "/"))
    )


def _check_secret_scope(env: Environment, e: Endpoint) -> None:
    for ref in (e.secret_ref, e.manage_secret_ref):
        if secret_ref_inside(env.secret_scope, ref):
            continue
        if env.secret_scope is None:
            raise Refused(
                f"Set {env.name}'s secret location first (an organization admin does this"
                " under Environments, Edit); endpoint secrets must be inside it."
            )
        s = env.secret_scope
        raise Refused(
            f"Endpoint secrets in {env.name} must be in Infisical project {s['project']},"
            f" environment {s['environment']}, under {s['path']}."
        )


def _choice(value: str, allowed: tuple[str, ...], what: str) -> str:
    if value not in allowed:
        raise Refused(f"Unknown {what}.")
    return value


def _port(value: int | None, what: str = "Port") -> int | None:
    if value is not None and not 1 <= value <= 65535:
        raise Refused(f"{what} must be between 1 and 65535.")
    return value


def _opt(value: str | None, limit: int, what: str) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise Refused(f"{what} is invalid.")
    return value or None


# ---------------------------------------------------------------- views


def effective_status(*statuses: str) -> str:
    """An archived or disabled parent makes its children unusable."""
    if "archived" in statuses:
        return "archived"
    if "disabled" in statuses:
        return "disabled"
    return "active"


@dataclass
class EndpointView:
    endpoint: Endpoint
    effective_status: str
    can_manage: bool
    # Only for actors who may manage the endpoint.
    secret_ref: dict[str, Any] | None
    can_test: bool = False
    manage_secret_ref: dict[str, Any] | None = None


@dataclass
class ClusterView:
    cluster: Cluster
    effective_status: str
    can_manage: bool
    endpoints: list[EndpointView] = field(default_factory=list)


@dataclass
class EnvironmentView:
    environment: Environment
    can_manage: bool
    can_add_clusters: bool
    cluster_count: int
    endpoint_count: int
    clusters: list[ClusterView] = field(default_factory=list)
    can_see_secret_scope: bool = False
    can_set_secret_scope: bool = False


class _Access:
    def __init__(self, actor: Actor, grants: list[Grant]) -> None:
        self.actor, self.grants = actor, grants

    def can(self, permission: str, scope: ScopePath) -> bool:
        return evaluate(self.actor, permission, scope, self.grants).allowed

    def require(self, permission: str, scope: ScopePath) -> None:
        authorize(self.actor, permission, scope, self.grants)


async def _access(db: AsyncSession, actor: Actor) -> _Access:
    return _Access(actor, await load_grants(db, actor.id) if actor.id else [])


def _build(
    a: _Access,
    env: Environment,
    clusters: list[Cluster],
    endpoints: list[Endpoint],
    *,
    include_archived: bool,
) -> EnvironmentView | None:
    """Visible part of one environment, or None if the actor sees nothing in it."""
    es = env_scope(env.id)
    env_readable = a.can("environment.read", es)
    by_cluster: dict[UUID, list[Endpoint]] = {}
    for e in endpoints:
        by_cluster.setdefault(e.cluster_id, []).append(e)
    cviews = []
    for c in clusters:
        cs = cluster_scope(c)
        eviews = []
        for e in by_cluster.get(c.id, []):
            ps = endpoint_scope(c, e)
            if not a.can("connection.read", ps):
                continue
            if e.status == "archived" and not include_archived:
                continue
            manage = a.can("connection.manage", ps)
            eviews.append(
                EndpointView(
                    e,
                    effective_status(env.status, c.status, e.status),
                    manage,
                    e.secret_ref if manage else None,
                    a.can("connection.test", ps),
                    e.manage_secret_ref if manage else None,
                )
            )
        if not (a.can("environment.read", cs) or eviews):
            continue
        if c.status == "archived" and not include_archived:
            continue
        cviews.append(
            ClusterView(
                c,
                effective_status(env.status, c.status),
                a.can("connection.manage", cs),
                eviews,
            )
        )
    if not (env_readable or cviews):
        return None
    return EnvironmentView(
        env,
        can_manage=a.can("environment.manage", es),
        can_add_clusters=a.can("connection.manage", es),
        cluster_count=len(cviews),
        endpoint_count=sum(len(c.endpoints) for c in cviews),
        clusters=cviews,
        can_see_secret_scope=a.can("environment.manage", es)
        or a.can("connection.manage", es)
        or any(c.can_manage or any(e.can_manage for e in c.endpoints) for c in cviews),
        can_set_secret_scope=a.can("environment.manage", ORG_SCOPE),
    )


async def list_environments(
    db: AsyncSession, actor: Actor, *, include_archived: bool = False
) -> list[EnvironmentView]:
    a = await _access(db, actor)
    envs = (
        (await db.execute(select(Environment).order_by(Environment.sort_order, Environment.name)))
        .scalars()
        .all()
    )
    clusters = (await db.execute(select(Cluster).order_by(Cluster.name))).scalars().all()
    endpoints = (await db.execute(select(Endpoint).order_by(Endpoint.name))).scalars().all()
    out = []
    for env in envs:
        if env.status == "archived" and not include_archived:
            continue
        view = _build(
            a,
            env,
            [c for c in clusters if c.environment_id == env.id],
            list(endpoints),
            include_archived=include_archived,
        )
        if view:
            out.append(view)
    return out


async def get_environment(
    db: AsyncSession, actor: Actor, env_id: UUID, *, include_archived: bool = True
) -> EnvironmentView:
    a = await _access(db, actor)
    env = await db.get(Environment, env_id)
    if env is None:
        raise NotFound("Environment not found.")
    clusters = list(
        (
            await db.execute(
                select(Cluster).where(Cluster.environment_id == env.id).order_by(Cluster.name)
            )
        )
        .scalars()
        .all()
    )
    endpoints = list(
        (
            await db.execute(
                select(Endpoint)
                .where(Endpoint.cluster_id.in_([c.id for c in clusters]))
                .order_by(Endpoint.name)
            )
        )
        .scalars()
        .all()
    )
    view = _build(a, env, clusters, endpoints, include_archived=include_archived)
    if view is None:
        raise NotFound("Environment not found.")
    return view


# ---------------------------------------------------------------- mutations


def _snapshot(obj: Environment | Cluster | Endpoint, fields: Iterable[str]) -> dict[str, Any]:
    return {f: getattr(obj, f) for f in fields}


async def _audit(
    db: AsyncSession,
    actor: Actor,
    action: str,
    target: str,
    env_id: UUID,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action=action,
            outcome="success",
            target=target,
            environment_id=env_id,
            before=before,
            after=after,
        ),
    )


async def _commit(db: AsyncSession, conflict: str) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise Refused(conflict) from None


async def _load_env(db: AsyncSession, a: _Access, env_id: UUID) -> Environment:
    env = await db.get(Environment, env_id, with_for_update=True)
    if env is None or not a.can("environment.read", env_scope(env.id)):
        raise NotFound("Environment not found.")
    return env


async def _load_cluster(
    db: AsyncSession, a: _Access, cluster_id: UUID
) -> tuple[Cluster, Environment]:
    c = await db.get(Cluster, cluster_id, with_for_update=True)
    env = await db.get(Environment, c.environment_id) if c else None
    if c is None or env is None or not a.can("environment.read", cluster_scope(c)):
        raise NotFound("Cluster not found.")
    return c, env


async def _load_endpoint(
    db: AsyncSession, a: _Access, endpoint_id: UUID, *, lock: bool = True
) -> tuple[Endpoint, Cluster, Environment]:
    e = await db.get(Endpoint, endpoint_id, with_for_update=lock)
    c = await db.get(Cluster, e.cluster_id) if e else None
    env = await db.get(Environment, c.environment_id) if c else None
    if e is None or c is None or env is None or not a.can("connection.read", endpoint_scope(c, e)):
        raise NotFound("Endpoint not found.")
    return e, c, env


def _not_archived(*objs: Environment | Cluster | Endpoint) -> None:
    if any(o.status == "archived" for o in objs):
        raise Refused("Archived items are read-only. Restore it first.")


_ENV_FIELDS = (
    "name",
    "slug",
    "description",
    "is_production",
    "status",
    "sort_order",
    "secret_scope",
)


async def create_environment(
    db: AsyncSession,
    actor: Actor,
    *,
    name: str,
    slug: str | None,
    description: str,
    is_production: bool,
    sort_order: int = 100,
    secret_scope: dict[str, Any] | None = None,
) -> Environment:
    a = await _access(db, actor)
    a.require("environment.manage", ORG_SCOPE)
    name = clean_name(name)
    env = Environment(
        name=name,
        slug=clean_slug(slug or slugify(name)),
        description=description.strip(),
        is_production=is_production,
        sort_order=sort_order,
        secret_scope=clean_secret_scope(secret_scope),
        created_by=actor.id,
    )
    db.add(env)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise Refused("An environment with that name or slug already exists.") from None
    await _audit(
        db,
        actor,
        "environment.create",
        f"environment:{env.id}",
        env.id,
        after=_snapshot(env, _ENV_FIELDS),
    )
    await _commit(db, "An environment with that name or slug already exists.")
    return env


async def update_environment(
    db: AsyncSession, actor: Actor, env_id: UUID, changes: dict[str, Any]
) -> Environment:
    a = await _access(db, actor)
    env = await _load_env(db, a, env_id)
    a.require("environment.manage", env_scope(env.id))
    _not_archived(env)
    if "is_production" in changes and changes["is_production"] != env.is_production:
        # Changing production protection is an organization-level decision.
        a.require("environment.manage", ORG_SCOPE)
    if "secret_scope" in changes:
        # So is where its credentials may come from (KI-139).
        a.require("environment.manage", ORG_SCOPE)
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "name":
            clean[key] = clean_name(value)
        elif key == "slug":
            clean[key] = clean_slug(value)
        elif key == "description":
            clean[key] = value.strip()
        elif key in ("is_production", "sort_order"):
            clean[key] = value
        elif key == "secret_scope":
            clean[key] = clean_secret_scope(value)
    if "secret_scope" in clean:
        outside = await _endpoints_outside(db, env.id, clean["secret_scope"])
        if outside:
            raise Refused(
                f"{len(outside)} endpoint(s) use secrets outside that location"
                f" ({', '.join(outside[:5])}). Change their secret references first."
            )
    before = _snapshot(env, clean)
    for key, value in clean.items():
        setattr(env, key, value)
    if before != _snapshot(env, clean):
        await _audit(
            db,
            actor,
            "environment.update",
            f"environment:{env.id}",
            env.id,
            before=before,
            after=_snapshot(env, clean),
        )
    await _commit(db, "An environment with that name or slug already exists.")
    return env


async def _endpoints_outside(
    db: AsyncSession, env_id: UUID, scope: dict[str, Any] | None
) -> list[str]:
    rows = (
        await db.execute(
            select(Endpoint, Cluster.name)
            .join(Cluster, Cluster.id == Endpoint.cluster_id)
            .where(Cluster.environment_id == env_id)
            .order_by(Cluster.name, Endpoint.name)
        )
    ).all()
    return [
        f"{cname} / {e.name}"
        for e, cname in rows
        if not (
            secret_ref_inside(scope, e.secret_ref) and secret_ref_inside(scope, e.manage_secret_ref)
        )
    ]


async def set_environment_status(
    db: AsyncSession, actor: Actor, env_id: UUID, new_status: str
) -> Environment:
    a = await _access(db, actor)
    env = await _load_env(db, a, env_id)
    a.require("environment.manage", env_scope(env.id))
    _choice(new_status, STATUSES, "status")
    if env.status != new_status:
        before = env.status
        env.status = new_status
        await _audit(
            db,
            actor,
            "environment.status",
            f"environment:{env.id}",
            env.id,
            before={"status": before},
            after={"status": new_status},
        )
    await _commit(db, "Couldn't change the status.")
    return env


_CLUSTER_FIELDS = ("name", "engine", "description", "status")


async def create_cluster(
    db: AsyncSession, actor: Actor, env_id: UUID, *, name: str, engine: str, description: str
) -> Cluster:
    a = await _access(db, actor)
    env = await _load_env(db, a, env_id)
    a.require("connection.manage", env_scope(env.id))
    _not_archived(env)
    c = Cluster(
        environment_id=env.id,
        name=clean_name(name),
        engine=_choice(engine, ENGINES, "engine"),
        description=description.strip(),
        created_by=actor.id,
    )
    db.add(c)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise Refused("A cluster with that name already exists in this environment.") from None
    await _audit(
        db,
        actor,
        "cluster.create",
        f"cluster:{c.id}",
        env.id,
        after=_snapshot(c, _CLUSTER_FIELDS),
    )
    await _commit(db, "A cluster with that name already exists in this environment.")
    return c


KAFKA_FAMILY = ("kafka", "redpanda")


async def _switch_engine(db: AsyncSession, c: Cluster, engine: str) -> str:
    """Kafka and Redpanda speak the same protocol, so a cluster registered as the wrong one
    can switch; endpoints, logins and history stay. Every other engine is fixed. Switching
    to Kafka drops each endpoint's Admin API port (Redpanda only); stored versions reset
    until the next check."""
    if c.engine not in KAFKA_FAMILY or engine not in KAFKA_FAMILY:
        raise Refused("A cluster's engine can only switch between Kafka and Redpanda.")
    eps = (await db.execute(select(Endpoint).where(Endpoint.cluster_id == c.id))).scalars()
    for ep in eps:
        if engine == "kafka":
            ep.admin_port = None
        ep.engine_version = None
    return engine


async def update_cluster(
    db: AsyncSession, actor: Actor, cluster_id: UUID, changes: dict[str, Any]
) -> Cluster:
    a = await _access(db, actor)
    c, env = await _load_cluster(db, a, cluster_id)
    a.require("connection.manage", cluster_scope(c))
    _not_archived(env, c)
    clean: dict[str, Any] = {}
    if "name" in changes:
        clean["name"] = clean_name(changes["name"])
    if "description" in changes:
        clean["description"] = changes["description"].strip()
    if changes.get("engine") not in (None, c.engine):
        clean["engine"] = await _switch_engine(db, c, changes["engine"])
    before = _snapshot(c, clean)
    for key, value in clean.items():
        setattr(c, key, value)
    if before != _snapshot(c, clean):
        await _audit(
            db,
            actor,
            "cluster.update",
            f"cluster:{c.id}",
            env.id,
            before=before,
            after=_snapshot(c, clean),
        )
    await _commit(db, "A cluster with that name already exists in this environment.")
    return c


async def set_cluster_status(
    db: AsyncSession, actor: Actor, cluster_id: UUID, new_status: str
) -> Cluster:
    a = await _access(db, actor)
    c, env = await _load_cluster(db, a, cluster_id)
    a.require("connection.manage", cluster_scope(c))
    _choice(new_status, STATUSES, "status")
    if new_status != "archived":
        _not_archived(env)
    if c.status != new_status:
        before = c.status
        c.status = new_status
        await _audit(
            db,
            actor,
            "cluster.status",
            f"cluster:{c.id}",
            env.id,
            before={"status": before},
            after={"status": new_status},
        )
    await _commit(db, "Couldn't change the status.")
    return c


_ENDPOINT_FIELDS = (
    "name",
    "host",
    "port",
    "role",
    "tls_mode",
    "database",
    "username",
    "secret_ref",
    "manage_username",
    "manage_secret_ref",
    "admin_port",
    "superusers",
    "sasl_mechanism",
    "changes_allowed",
    "status",
)


MANAGE_LOGIN_ENGINES = ("postgresql", "clickhouse", "redis", "kafka", "redpanda")


SUPERUSER_NAME = re.compile(r"^[A-Za-z0-9._@=-]{1,128}$")


def _superusers(value: Any) -> list[str] | None:
    """Names only (no `User:` prefix), deduplicated and sorted; [] means "none"."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 100:
        raise Refused("Superusers must be a list of at most 100 user names.")
    names = set()
    for v in value:
        name = str(v).strip().removeprefix("User:") if isinstance(v, str) else ""
        if not SUPERUSER_NAME.fullmatch(name):
            raise Refused("Superuser names may use letters, digits and . _ @ = - only.")
        names.add(name)
    return sorted(names)


def _clean_endpoint(engine: str, changes: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "name":
            clean[key] = clean_name(value)
        elif key == "host":
            clean[key] = clean_host(value)
        elif key == "port":
            clean[key] = _port(value)
        elif key == "role":
            clean[key] = _choice(value, ENDPOINT_ROLES, "endpoint role")
        elif key == "tls_mode":
            clean[key] = _choice(value, TLS_MODES, "TLS mode")
        elif key == "database":
            clean[key] = _opt(value, 128, "Database")
        elif key == "username":
            clean[key] = _opt(value, 128, "Username")
        elif key == "secret_ref":
            clean[key] = clean_secret_ref(value)
        elif key in ("manage_username", "manage_secret_ref"):
            if value is not None and engine not in MANAGE_LOGIN_ENGINES:
                raise Refused("A management login doesn't apply to this engine.")
            clean[key] = (
                _opt(value, 128, "Management username")
                if key == "manage_username"
                else clean_secret_ref(value)
            )
        elif key == "admin_port":
            if value is not None and engine != "redpanda":
                raise Refused("An Admin API port applies to Redpanda only.")
            clean[key] = _port(value, "Admin API port")
        elif key == "superusers":
            if value is not None and engine not in ("kafka", "redpanda"):
                raise Refused("A superusers list applies to Kafka and Redpanda only.")
            clean[key] = _superusers(value)
        elif key == "changes_allowed":
            if not isinstance(value, bool):
                raise Refused("changes_allowed must be true or false.")
            if value and engine not in ("kafka", "redpanda"):
                raise Refused(
                    "Allowing changes without a login applies to Kafka and Redpanda only."
                )
            clean[key] = value
        elif key == "sasl_mechanism":
            if value is not None and engine not in ("kafka", "redpanda"):
                raise Refused("A SASL mechanism applies to Kafka and Redpanda only.")
            clean[key] = (
                None if value is None else _choice(value, SASL_MECHANISMS, "SASL mechanism")
            )
    if engine in ("redis", "kafka", "redpanda") and clean.get("database"):
        raise Refused("A default database applies to PostgreSQL and ClickHouse only.")
    return clean


def _check_manage_login(e: Endpoint) -> None:
    if (e.manage_username is None) != (e.manage_secret_ref is None):
        raise Refused("A management login needs both a username and a password reference.")
    if e.changes_allowed and e.username:
        raise Refused(
            "This cluster uses logins: give it a management login instead of allowing changes."
        )


async def create_endpoint(
    db: AsyncSession, actor: Actor, cluster_id: UUID, data: dict[str, Any]
) -> Endpoint:
    a = await _access(db, actor)
    c, env = await _load_cluster(db, a, cluster_id)
    a.require("connection.manage", cluster_scope(c))
    _not_archived(env, c)
    for required in ("name", "host", "port"):
        if data.get(required) in (None, ""):
            raise Refused("Name, host and port are required.")
    e = Endpoint(cluster_id=c.id, created_by=actor.id, **_clean_endpoint(c.engine, data))
    _check_manage_login(e)
    _check_secret_scope(env, e)
    db.add(e)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise Refused("An endpoint with that name already exists in this cluster.") from None
    await _audit(
        db,
        actor,
        "endpoint.create",
        f"endpoint:{e.id}",
        env.id,
        after=_snapshot(e, _ENDPOINT_FIELDS),
    )
    await _commit(db, "An endpoint with that name already exists in this cluster.")
    return e


async def update_endpoint(
    db: AsyncSession, actor: Actor, endpoint_id: UUID, changes: dict[str, Any]
) -> Endpoint:
    a = await _access(db, actor)
    e, c, env = await _load_endpoint(db, a, endpoint_id)
    a.require("connection.manage", endpoint_scope(c, e))
    _not_archived(env, c, e)
    clean = _clean_endpoint(c.engine, changes)
    if ("name" in clean and not clean["name"]) or ("host" in clean and not clean["host"]):
        raise Refused("Name and host are required.")
    if "port" in clean and clean["port"] is None:
        raise Refused("Port is required.")
    before = _snapshot(e, clean)
    for key, value in clean.items():
        setattr(e, key, value)
    _check_manage_login(e)
    if {"secret_ref", "manage_secret_ref"} & clean.keys():
        _check_secret_scope(env, e)
    if before != _snapshot(e, clean):
        if {"host", "port", "tls_mode", "secret_ref", "username", "sasl_mechanism"} & clean.keys():
            # Connection identity changed: earlier health results no longer apply.
            e.health_status, e.health_detail, e.engine_version = "unknown", None, None
        await _audit(
            db,
            actor,
            "endpoint.update",
            f"endpoint:{e.id}",
            env.id,
            before=before,
            after=_snapshot(e, clean),
        )
    await _commit(db, "An endpoint with that name already exists in this cluster.")
    return e


async def set_endpoint_status(
    db: AsyncSession, actor: Actor, endpoint_id: UUID, new_status: str
) -> Endpoint:
    a = await _access(db, actor)
    e, c, env = await _load_endpoint(db, a, endpoint_id)
    a.require("connection.manage", endpoint_scope(c, e))
    _choice(new_status, STATUSES, "status")
    if new_status != "archived":
        _not_archived(env, c)
    if e.status != new_status:
        before = e.status
        e.status = new_status
        await _audit(
            db,
            actor,
            "endpoint.status",
            f"endpoint:{e.id}",
            env.id,
            before={"status": before},
            after={"status": new_status},
        )
    await _commit(db, "Couldn't change the status.")
    return e


__all__ = [
    "SCOPE_LEVELS",
    "EnvError",
    "NotFound",
    "Refused",
    "create_cluster",
    "create_endpoint",
    "create_environment",
    "encode_scope",
    "get_environment",
    "list_environments",
    "resolve_scope",
    "scope_labels",
    "set_cluster_status",
    "set_endpoint_status",
    "set_environment_status",
    "update_cluster",
    "update_endpoint",
    "update_environment",
]


# ---------------------------------------------------------------- connection tests (3b)


async def request_test(
    db: AsyncSession, actor: Actor, endpoint_id: UUID, request_id: str | None
) -> UUID:
    """Records a queued job for a manual connection test and returns its id. The worker
    re-checks permission and endpoint state before connecting (SEC §8)."""
    from app.workers.models import Job

    a = await _access(db, actor)
    e, c, env = await _load_endpoint(db, a, endpoint_id)
    a.require("connection.test", endpoint_scope(c, e))
    if effective_status(env.status, c.status, e.status) != "active":
        raise Refused("Enable the endpoint (and its cluster and environment) before testing it.")
    job = Job(
        type="endpoint.test",
        actor_id=actor.id,
        actor_kind=actor.kind,
        request_id=request_id,
        payload={"endpoint_id": str(e.id)},
    )
    db.add(job)
    await db.commit()
    return job.id


@dataclass(frozen=True)
class UsableEndpoint:
    """Plain values: the ORM rows expire when endpoint_for ends its transaction."""

    id: UUID
    environment_id: UUID
    is_production: bool
    has_manage_login: bool
    changes_allowed: bool = False
    environment_name: str = ""
    label: str = ""


async def endpoint_for(
    db: AsyncSession,
    actor: Actor,
    endpoint_id: UUID,
    *,
    engine: str | tuple[str, ...],
    permission: str,
) -> UsableEndpoint:
    """An endpoint the actor may use for `permission`, of the given engine and usable now.
    Unreadable endpoints are not found; the transaction is ended before returning so no row
    lock is held while a worker does the work."""
    a = await _access(db, actor)
    e, c, env = await _load_endpoint(db, a, endpoint_id, lock=False)
    a.require(permission, endpoint_scope(c, e))
    if c.engine not in ((engine,) if isinstance(engine, str) else engine):
        raise Refused("This endpoint is a different engine.")
    if effective_status(env.status, c.status, e.status) != "active":
        raise Refused("This endpoint (or its cluster or environment) is disabled or archived.")
    usable = UsableEndpoint(
        e.id,
        env.id,
        env.is_production,
        e.manage_username is not None,
        e.changes_allowed,
        env.name,
        f"{env.name} / {c.name} / {e.name}",
    )
    await db.rollback()
    return usable


@dataclass
class EndpointListing:
    endpoint: Endpoint
    cluster: Cluster
    environment: Environment
    effective_status: str
    permissions: list[str]


async def list_endpoints(
    db: AsyncSession,
    actor: Actor,
    *,
    engine: str | tuple[str, ...],
    permissions: tuple[str, ...] = (),
) -> list[EndpointListing]:
    """Visible endpoints of one engine, with which of `permissions` the actor holds on each."""
    a = await _access(db, actor)
    out = []
    for view in await list_environments(db, actor):
        for cv in view.clusters:
            if cv.cluster.engine not in ((engine,) if isinstance(engine, str) else engine):
                continue
            for ev in cv.endpoints:
                ps = endpoint_scope(cv.cluster, ev.endpoint)
                out.append(
                    EndpointListing(
                        ev.endpoint,
                        cv.cluster,
                        view.environment,
                        ev.effective_status,
                        [p for p in permissions if a.can(p, ps)],
                    )
                )
    return out
