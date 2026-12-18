"""Simple database users for PostgreSQL (Phase 17a, D-123).

A user's access is set as a state, not as single grants: an access level (read-only,
read-write, custom privileges or none) for one database or for every database DataCore can
connect to. DataCore reads what the user holds now, works out the GRANTs and REVOKEs that
make it match (including ALTER DEFAULT PRIVILEGES for the roles that create objects, so
future tables are covered), shows that plan, and applies exactly that plan: the plan's
fingerprint travels with the request (and so with any approval) and the worker refuses if
the plan it rebuilds differs.

Deleting a user reassigns what it owns to a chosen role (REASSIGN OWNED), then removes its
privileges (DROP OWNED, which after the reassignment has nothing left to drop but grants)
in every database where it has any, then drops the role. Nothing is ever dropped without
being reassigned first.

The safety rules of postgres_admin apply: names only through `sql.Identifier`, privilege
keywords only from fixed lists, never a privileged role, never DataCore's own logins."""

# S608: SQL below only interpolates module constants; every value is a bound parameter.
# ruff: noqa: S608

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import psycopg
from psycopg import sql
from pydantic import Field, ValidationInfo, field_validator, model_validator

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.postgres_admin import (
    INHERITS_ADMIN,
    NEW_ROLE_PATTERN,
    PRIVILEGES,
    Name,
    _Guard,
    _Params,
    _verifier,
    generate_password,
)
from app.adapters.postgres_catalog import connect

KINDS = ("database", "schema", "table", "sequence", "function")
Kind = Literal["database", "schema", "table", "sequence", "function"]
Level = Literal["read_only", "read_write", "custom", "none"]

PRESETS: dict[str, dict[str, frozenset[str]]] = {
    "read_only": {
        "database": frozenset({"CONNECT"}),
        "schema": frozenset({"USAGE"}),
        "table": frozenset({"SELECT"}),
        "sequence": frozenset({"SELECT"}),
        "function": frozenset(),
    },
    "read_write": {
        "database": frozenset({"CONNECT"}),
        "schema": frozenset({"USAGE"}),
        "table": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
        "sequence": frozenset({"SELECT", "USAGE", "UPDATE"}),
        "function": frozenset(),
    },
    "none": {k: frozenset() for k in KINDS},
}
MAX_DATABASES = 100
# Databases read at the same time: each needs its own connection, so keep it small.
PARALLEL_READS = 4
OWNED_SHOWN = 20
CREATE_ROLE_TEXT = (
    "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
    " INHERIT CONNECTION LIMIT {} PASSWORD '<generated, shown once>'"
)
# Kinds of object that ALTER DEFAULT PRIVILEGES covers, with its keyword and pg_default_acl code.
DEFAULT_KINDS = (
    ("schema", "SCHEMAS", "n"),
    ("table", "TABLES", "r"),
    ("sequence", "SEQUENCES", "S"),
    ("function", "FUNCTIONS", "f"),
)
_OBJTYPE_KIND = {code: kind for kind, _, code in DEFAULT_KINDS}
_PLURAL = {"table": "TABLES", "sequence": "SEQUENCES", "function": "FUNCTIONS"}
ALL_DATABASES_NOTE = (
    "Covers every database that exists now. Databases created later get nothing until the"
    " access is saved again."
)


# ------------------------------------------------------------------ requests


class AccessSpec(_Params):
    name: Name
    # None: every non-template database DataCore's management login can connect to.
    database: Name | None = None
    level: Level
    privileges: dict[Kind, list[str]] = Field(default_factory=dict)

    @field_validator("privileges")
    @classmethod
    def _known(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        for kind, privs in v.items():
            if len(privs) > 7 or any(p.upper() not in PRIVILEGES[kind] for p in privs):
                raise ValueError(f"{kind} privileges are {', '.join(PRIVILEGES[kind])}")
        return v

    @model_validator(mode="after")
    def _custom_only(self) -> AccessSpec:
        if self.level != "custom" and self.privileges:
            raise ValueError("privileges go with the custom level")
        return self

    def wanted(self) -> dict[str, frozenset[str]]:
        if self.level == "custom":
            given: dict[str, list[str]] = {str(k): v for k, v in self.privileges.items()}
            return {k: frozenset(p.upper() for p in given.get(k, [])) for k in KINDS}
        return PRESETS[self.level]


Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class AccessPreview(AccessSpec):
    new: bool = False  # planning a user that doesn't exist yet
    connection_limit: int = Field(default=-1, ge=-1, le=10000)  # part of a new user's plan


class CreateAccessUser(AccessSpec):
    name: str = Field(pattern=NEW_ROLE_PATTERN)
    connection_limit: int = Field(default=-1, ge=-1, le=10000)
    fingerprint: Fingerprint


class SetUserAccess(AccessSpec):
    fingerprint: Fingerprint


class DropPreview(_Params):
    name: Name
    reassign_to: Name | None = None


class DropUser(DropPreview):
    confirm: str = Field(max_length=63)  # the user's name, typed again
    fingerprint: Fingerprint

    @field_validator("confirm")
    @classmethod
    def _confirmed(cls, v: str, info: ValidationInfo) -> str:
        if v != info.data.get("name"):
            raise ValueError("type the user's name to confirm")
        return v


class UsersOverview(_Params):
    pass


PARAMS: dict[str, type[_Params]] = {
    "users_overview": UsersOverview,
    "access_preview": AccessPreview,
    "create_user_with_access": CreateAccessUser,
    "set_user_access": SetUserAccess,
    "drop_user_preview": DropPreview,
    "drop_user": DropUser,
}
PERMISSION: dict[str, str] = {
    "users_overview": "postgres.read",
    "access_preview": "postgres.privilege.manage",
    "create_user_with_access": "postgres.role.manage",
    "set_user_access": "postgres.privilege.manage",
    "drop_user_preview": "postgres.role.manage",
    "drop_user": "postgres.role.manage",
}
# Checked as well, by the API and again by the worker.
ALSO_NEEDS: dict[str, tuple[str, ...]] = {
    "create_user_with_access": ("postgres.privilege.manage",),
    "drop_user": ("postgres.privilege.manage",),
}
READS: frozenset[str] = frozenset({"users_overview", "access_preview", "drop_user_preview"})
NEEDS_MANAGE_LOGIN: frozenset[str] = frozenset(PARAMS) - {"users_overview"}


# ------------------------------------------------------------------ what a database holds

_NON_SYSTEM = (
    "n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_(toast|temp_)'"
)
_OBJECTS = """
WITH o AS (
  SELECT c.relnamespace AS nsp, CASE c.relkind WHEN 'S' THEN 'sequence' ELSE 'table' END AS kind,
         c.relowner AS owner, c.relacl AS acl
  FROM pg_class c WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
  UNION ALL
  SELECT p.pronamespace, 'function', p.proowner, p.proacl FROM pg_proc p
  WHERE p.prokind IN ('f', 'a', 'w')
)"""
Q_COUNTS = f"""{_OBJECTS}
SELECT n.nspname AS schema, o.kind, pg_get_userbyid(o.owner) AS owner, count(*)::int AS n
FROM o JOIN pg_namespace n ON n.oid = o.nsp WHERE {_NON_SYSTEM} GROUP BY 1, 2, 3"""
Q_HELD = f"""{_OBJECTS}
SELECT n.nspname AS schema, o.kind, pg_get_userbyid(a.grantee) AS grantee,
       a.privilege_type AS privilege, count(*)::int AS n
FROM o JOIN pg_namespace n ON n.oid = o.nsp, aclexplode(o.acl) a
WHERE {_NON_SYSTEM} AND a.grantee <> 0 AND a.grantee <> o.owner GROUP BY 1, 2, 3, 4"""
Q_SCHEMAS = f"""
SELECT n.nspname AS schema, pg_get_userbyid(n.nspowner) AS owner,
       ARRAY(SELECT pg_get_userbyid(a.grantee) || ':' || a.privilege_type
             FROM aclexplode(n.nspacl) a
             WHERE a.grantee <> 0 AND a.grantee <> n.nspowner) AS acl
FROM pg_namespace n WHERE {_NON_SYSTEM}"""
Q_DATABASE = """
SELECT current_database() AS name, current_user AS me, pg_get_userbyid(d.datdba) AS owner,
       ARRAY(SELECT pg_get_userbyid(a.grantee) || ':' || a.privilege_type
             FROM aclexplode(d.datacl) a
             WHERE a.grantee <> 0 AND a.grantee <> d.datdba) AS acl
FROM pg_database d WHERE d.datname = current_database()"""
Q_DEFAULTS = """
SELECT pg_get_userbyid(d.defaclrole) AS creator, d.defaclobjtype AS objtype,
       pg_get_userbyid(a.grantee) AS grantee, a.privilege_type AS privilege
FROM pg_default_acl d, aclexplode(d.defaclacl) a
WHERE d.defaclnamespace = 0 AND a.grantee <> 0 AND a.grantee <> d.defaclrole"""
Q_SETTABLE = """
SELECT r.rolname AS name, pg_has_role(current_user, r.oid, 'MEMBER') AS settable
FROM pg_roles r WHERE r.rolname = ANY(%s)"""


def _acl_pairs(items: Iterable[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for item in items:
        grantee, _, priv = item.rpartition(":")
        out[grantee].add(priv)
    return out


@dataclass
class DbFacts:
    """Who holds what in one database, read once and used for every role."""

    name: str
    me: str  # the management login
    owner: str
    db_acl: dict[str, set[str]]
    schemas: dict[str, str]  # schema -> owner
    schema_acl: dict[str, dict[str, set[str]]]
    counts: dict[tuple[str, str], dict[str, int]]  # (schema, kind) -> owner -> objects
    held: dict[tuple[str, str], dict[str, dict[str, int]]]  # -> grantee -> privilege -> objects
    defaults: dict[str, dict[str, dict[str, set[str]]]]  # creator -> kind -> grantee -> privs
    creators: dict[str, bool]  # roles that create objects here -> can DataCore set defaults

    def creators_for(self, user: str) -> dict[str, bool]:
        return {c: s for c, s in self.creators.items() if c != user}


def _read_each[R](
    t: Target, databases: list[str], fn: Callable[[psycopg.Connection[Any]], R]
) -> dict[str, R]:
    """Run a read-only ``fn`` in every database, a few at a time; results keep input order."""

    def one(db: str) -> R:
        with connect(t, db) as conn:
            return fn(conn)

    if len(databases) <= 1:
        return {db: one(db) for db in databases}
    with ThreadPoolExecutor(max_workers=min(PARALLEL_READS, len(databases))) as pool:
        return dict(zip(databases, pool.map(one, databases), strict=True))


def read_facts(conn: psycopg.Connection[Any]) -> DbFacts:
    db = conn.execute(Q_DATABASE).fetchone()
    assert db is not None
    schemas: dict[str, str] = {}
    schema_acl: dict[str, dict[str, set[str]]] = {}
    for r in conn.execute(Q_SCHEMAS).fetchall():
        schemas[r["schema"]] = r["owner"]
        schema_acl[r["schema"]] = _acl_pairs(r["acl"])
    counts: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for r in conn.execute(Q_COUNTS).fetchall():
        counts[(r["schema"], r["kind"])][r["owner"]] = r["n"]
    held: dict[tuple[str, str], dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
    for r in conn.execute(Q_HELD).fetchall():
        held[(r["schema"], r["kind"])][r["grantee"]][r["privilege"]] = r["n"]
    defaults: dict[str, dict[str, dict[str, set[str]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(set))
    )
    for r in conn.execute(Q_DEFAULTS).fetchall():
        kind = _OBJTYPE_KIND.get(r["objtype"])
        if kind:
            defaults[r["creator"]][kind][r["grantee"]].add(r["privilege"])
    candidates = (
        set(schemas.values())
        | {o for owners in counts.values() for o in owners}
        | set(defaults)
        | {db["me"]}
    )
    candidates = {c for c in candidates if not c.startswith("pg_")}
    creators = {
        r["name"]: bool(r["settable"])
        for r in conn.execute(Q_SETTABLE, (sorted(candidates),)).fetchall()
    }
    return DbFacts(
        name=db["name"],
        me=db["me"],
        owner=db["owner"],
        db_acl=_acl_pairs(db["acl"]),
        schemas=schemas,
        schema_acl=schema_acl,
        counts=dict(counts),
        held={k: {g: dict(p) for g, p in v.items()} for k, v in held.items()},
        defaults={c: {k: dict(g) for k, g in v.items()} for c, v in defaults.items()},
        creators=creators,
    )


# ------------------------------------------------------------------ summary of a user's access


def summarize(f: DbFacts, user: str) -> dict[str, Any]:
    """The privileges a user holds everywhere in this database (`privileges`: on every
    object of a kind, and in the defaults of every creator DataCore can set them for), and
    the access level that matches. `partial` means it also holds some privileges only on
    some objects."""
    full: dict[str, set[str]] = {}
    some: dict[str, set[str]] = {}
    have = set(PRIVILEGES["database"]) if f.owner == user else f.db_acl.get(user, set())
    full["database"], some["database"] = set(have), set(have)

    schemas = [s for s, o in f.schemas.items() if o != user]
    per = [f.schema_acl.get(s, {}).get(user, set()) for s in schemas]
    obj_full = {"schema": set.intersection(*per) if per else None}
    obj_some = {"schema": set().union(*per)}
    for kind in ("table", "sequence", "function"):
        total = 0
        held: dict[str, int] = defaultdict(int)
        for (_, k), owners in f.counts.items():
            if k != kind:
                continue
            total += sum(n for o, n in owners.items() if o != user)
        for (_, k), grantees in f.held.items():
            if k == kind:
                for p, n in grantees.get(user, {}).items():
                    held[p] += n
        obj_full[kind] = {p for p, n in held.items() if n >= total} if total else None
        obj_some[kind] = {p for p, n in held.items() if n}

    creators = [c for c, ok in f.creators_for(user).items() if ok]
    for kind, _, _ in DEFAULT_KINDS:
        dflt = [f.defaults.get(c, {}).get(kind, {}).get(user, set()) for c in creators]
        d_full = set.intersection(*dflt) if dflt else None
        o_full = obj_full[kind]
        if o_full is not None and d_full is not None:
            full[kind] = o_full & d_full
        else:
            full[kind] = o_full if o_full is not None else (d_full or set())
        some[kind] = obj_some[kind].union(*dflt)

    level = "custom"
    if not any(some.values()):
        level = "none"
    elif all(some[k] <= full[k] for k in KINDS):
        for name in ("read_only", "read_write"):
            if all(full[k] == PRESETS[name][k] for k in KINDS):
                level = name
    return {
        "level": level,
        "privileges": {k: sorted(full[k]) for k in KINDS},
        "partial": any(not some[k] <= full[k] for k in KINDS),
    }


# ------------------------------------------------------------------ plans


@dataclass(frozen=True)
class Step:
    database: str | None  # None: the maintenance connection (cluster-wide statements)
    text: str
    stmt: sql.Composed | None  # None only for CREATE ROLE, built when applied


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # databases DataCore can't connect to
    blocked: str | None = None
    owned: list[dict[str, Any]] = field(default_factory=list)  # drop plans only
    before: dict[str, Any] = field(default_factory=dict)

    def fingerprint(self) -> str:
        body = json.dumps([[s.database, s.text] for s in self.steps], separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()

    def public(self) -> dict[str, Any]:
        return {
            "statements": [{"database": s.database, "sql": s.text} for s in self.steps],
            "fingerprint": self.fingerprint(),
            "notes": self.notes,
            "skipped_databases": self.skipped,
            "blocked": self.blocked,
            "owned": self.owned,
            "current": self.before,  # not "before": the worker keeps that key for the audit log
        }

    def databases(self) -> list[str]:
        seen: list[str] = []
        for s in self.steps:
            if s.database is not None and s.database not in seen:
                seen.append(s.database)
        return seen


def _privs(names: Iterable[str]) -> sql.Composed:
    # Keywords from PRIVILEGES only (checked by the callers), never user text.
    return sql.SQL(", ").join(sql.SQL(p) for p in sorted(names))


def access_steps(
    f: DbFacts, user: str, wanted: dict[str, frozenset[str]]
) -> tuple[list[sql.Composed], list[str]]:
    """Statements that make `user`'s access in this database exactly `wanted`, and notes."""
    u = sql.Identifier(user)
    out: list[sql.Composed] = []
    notes: list[str] = []

    def pair(kind: str, target: sql.Composable, have: set[str]) -> None:
        if add := wanted[kind] - have:
            out.append(sql.SQL("GRANT {} ON {} TO {}").format(_privs(add), target, u))
        if remove := (have & set(PRIVILEGES[kind])) - wanted[kind]:
            out.append(sql.SQL("REVOKE {} ON {} FROM {}").format(_privs(remove), target, u))

    if f.owner != user:
        target = sql.SQL("DATABASE {}").format(sql.Identifier(f.name))
        pair("database", target, f.db_acl.get(user, set()))
    for schema, owner in sorted(f.schemas.items()):
        if owner != user:
            target = sql.SQL("SCHEMA {}").format(sql.Identifier(schema))
            pair("schema", target, f.schema_acl.get(schema, {}).get(user, set()))
    for (schema, kind), owners in sorted(f.counts.items()):
        total = sum(n for o, n in owners.items() if o != user)
        if not total:
            continue
        held = f.held.get((schema, kind), {}).get(user, {})
        target = sql.SQL("ALL {} IN SCHEMA {}").format(
            sql.SQL(_PLURAL[kind]), sql.Identifier(schema)
        )
        if add := {p for p in wanted[kind] if held.get(p, 0) < total}:
            out.append(sql.SQL("GRANT {} ON {} TO {}").format(_privs(add), target, u))
        remove = {p for p, n in held.items() if n and p in PRIVILEGES[kind]} - wanted[kind]
        if remove and owners.get(user):
            # REVOKE ... ON ALL would also take away the rights it has as an owner.
            notes.append(
                f"{f.name}: {user} owns some {kind}s in schema {schema}; DataCore leaves"
                f" {', '.join(sorted(remove))} there as it is."
            )
        elif remove:
            out.append(sql.SQL("REVOKE {} ON {} FROM {}").format(_privs(remove), target, u))

    for creator, settable in sorted(f.creators_for(user).items()):
        head = sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {}").format(sql.Identifier(creator))
        for kind, keyword, _ in DEFAULT_KINDS:
            have = f.defaults.get(creator, {}).get(kind, {}).get(user, set())
            grant = set(wanted[kind] - have)
            revoke = (have & set(PRIVILEGES[kind])) - wanted[kind]
            if not settable:
                if grant or revoke:
                    notes.append(
                        f"{f.name}: DataCore can't set default privileges for objects that"
                        f" {creator} creates; those won't be covered automatically."
                    )
                    break
                continue
            if grant:
                out.append(
                    sql.SQL("{} GRANT {} ON {} TO {}").format(
                        head, _privs(grant), sql.SQL(keyword), u
                    )
                )
            if revoke:
                out.append(
                    sql.SQL("{} REVOKE {} ON {} FROM {}").format(
                        head, _privs(revoke), sql.SQL(keyword), u
                    )
                )
    return out, notes


def _protected_reason(r: dict[str, Any], protected: set[str]) -> str | None:
    name = r["rolname"]
    if name in protected:
        return "DataCore connects with this login"
    if name == "postgres":
        return "the postgres role"
    if name.startswith("pg_"):
        return "built-in role"
    if r["rolsuper"]:
        return "superuser"
    if r["rolcreaterole"] or r["rolreplication"] or r["rolbypassrls"]:
        return "administrative role"
    if r.get("inherits_admin"):
        return "member of an administrative role"
    if r["rolcreatedb"]:
        return CREATEDB_ONLY
    return None


# A role whose only extra right is CREATEDB: DataCore may delete it (with a warning) but
# never edits its access, since that would hand privileges to a role that can create
# databases.
CREATEDB_ONLY = "can create databases: delete only"
CREATEDB_WARNING = (
    "Warning: {name} can create databases. Anything it owns, databases included, must be"
    " handed to another role first; deleting it removes that right with the user."
)


def _check_editable(guard: _Guard, name: str) -> dict[str, Any]:
    if name == "postgres":
        raise ProbeError("DataCore doesn't change the postgres role.")
    return guard.changeable(name)


def _check_deletable(guard: _Guard, name: str) -> dict[str, Any]:
    """Like `_check_editable`, but also allows a role whose only extra right is CREATEDB."""
    if name == "postgres":
        raise ProbeError("DataCore doesn't change the postgres role.")
    if name in guard.protected:
        raise ProbeError("DataCore doesn't change the logins it connects with.")
    r = guard.role(name)
    if r["rolcreatedb"] and not (
        r["rolsuper"]
        or r["rolcreaterole"]
        or r["rolreplication"]
        or r["rolbypassrls"]
        or r["inherits_admin"]
    ):
        if name.startswith("pg_"):
            raise ProbeError(f"{name!r} is a privileged role; change it outside DataCore.")
        return r
    return guard.changeable(name)


Q_DATABASES = """
SELECT d.datname AS name, d.datistemplate AS template,
       d.datallowconn AND has_database_privilege(current_user, d.oid, 'CONNECT') AS reachable
FROM pg_database d ORDER BY d.datname"""


def _databases(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(Q_DATABASES).fetchall()]


def _scope(conn: psycopg.Connection[Any], database: str | None) -> tuple[list[str], list[str]]:
    """Databases a spec covers and the ones it skips because DataCore can't connect."""
    dbs = [d for d in _databases(conn) if not d["template"]]
    if database is not None:
        match = next((d for d in dbs if d["name"] == database), None)
        if match is None:
            raise ProbeError(f"Database {database!r} doesn't exist.")
        if not match["reachable"]:
            raise ProbeError(f"DataCore's management login can't connect to {database!r}.")
        return [database], []
    names = [d["name"] for d in dbs if d["reachable"]]
    if len(names) > MAX_DATABASES:
        raise ProbeError(f"More than {MAX_DATABASES} databases: pick one database instead.")
    return names, [d["name"] for d in dbs if not d["reachable"]]


def plan_access(t: Target, p: AccessSpec, protected: set[str], *, new: bool) -> Plan:
    plan = Plan()
    with connect(t, None) as conn:
        guard = _Guard(conn, protected)
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (p.name,)).fetchone()
        if new:
            if p.name in guard.protected or p.name == "postgres" or p.name.startswith("pg_"):
                raise ProbeError("Pick another name: that one is reserved.")
            if exists:
                raise ProbeError(f"A role named {p.name!r} already exists.")
            limit = getattr(p, "connection_limit", -1)
            stmt = sql.SQL(CREATE_ROLE_TEXT).format(sql.Identifier(p.name), sql.Literal(limit))
            plan.steps.append(Step(None, stmt.as_string(conn), None))
        else:
            _check_editable(guard, p.name)  # also refuses a role that doesn't exist
        databases, plan.skipped = _scope(conn, p.database)
    if p.database is None:
        plan.notes.append(ALL_DATABASES_NOTE)
    wanted = p.wanted()

    def read(conn: psycopg.Connection[Any]) -> tuple[dict[str, Any], list[Any], list[str]]:
        facts = read_facts(conn)
        stmts, notes = access_steps(facts, p.name, wanted)
        return summarize(facts, p.name), [(s.as_string(conn), s) for s in stmts], notes

    for db, (before, texts, notes) in _read_each(t, databases, read).items():
        plan.before[db] = before
        plan.steps.extend(Step(db, text, s) for text, s in texts)
        plan.notes.extend(notes)
    if plan.skipped:
        plan.notes.append(
            "Not covered (DataCore's management login can't connect): " + ", ".join(plan.skipped)
        )
    return plan


def _stale() -> ProbeError:
    return ProbeError(
        "This user's access or the databases changed since the preview. Preview again."
    )


def _err(t: Target, exc: Exception) -> str:
    if isinstance(exc, ProbeError):
        return exc.message
    return scrub(f"PostgreSQL refused: {exc}", t.password)


def apply_access(
    t: Target, p: CreateAccessUser | SetUserAccess, protected: set[str]
) -> dict[str, Any]:
    new = isinstance(p, CreateAccessUser)
    plan = plan_access(t, p, protected, new=new)
    if plan.fingerprint() != p.fingerprint:
        raise _stale()
    password: str | None = None
    if new:
        assert isinstance(p, CreateAccessUser)
        with connect(t, None, read_only=False) as conn:
            password = generate_password()
            try:
                conn.execute(
                    sql.SQL(CREATE_ROLE_TEXT.replace("'<generated, shown once>'", "{}")).format(
                        sql.Identifier(p.name),
                        sql.Literal(p.connection_limit),
                        sql.Literal(_verifier(conn, password, p.name)),
                    )
                )
                conn.commit()
            except psycopg.Error as exc:
                raise ProbeError(_err(t, exc)) from None
    wanted = p.wanted()
    done: list[str] = []
    for db in plan.databases():
        expected = [s.text for s in plan.steps if s.database == db]
        try:
            with connect(t, db, read_only=False) as conn:
                stmts, _ = access_steps(read_facts(conn), p.name, wanted)
                if [s.as_string(conn) for s in stmts] != expected:
                    raise _stale()
                for s in stmts:
                    conn.execute(s)
                conn.commit()
        except (ProbeError, psycopg.Error) as exc:
            error = f"Stopped at database {db}: {_err(t, exc)}"
            if password is None:
                applied = ", ".join(done) or "none"
                raise ProbeError(
                    f"{error} Applied before it: {applied}. Preview again to see what is left."
                ) from None
            return {  # the role exists: its password must still reach the caller
                "message": f"User {p.name} created, but not all access was granted. {error}"
                " Edit its access to finish.",
                "password": password,
                "applied_databases": done,
                "error": error,
                "before": plan.before,
            }
        done.append(db)
    level = p.level.replace("_", "-")
    where = f"database {p.database}" if p.database else "all databases"
    verb = "created with" if new else "now has"
    result: dict[str, Any] = {
        "message": f"User {p.name} {verb} {level} access to {where}"
        f" ({len(plan.steps)} statement{'s' if len(plan.steps) != 1 else ''}).",
        "statements": [s.text for s in plan.steps][:500],
        "applied_databases": done,
        "before": plan.before,
    }
    if password is not None:
        result["password"] = password
    return result


# ------------------------------------------------------------------ delete

# Default-privilege entries "owned" by the user (often set by DataCore itself for the objects it
# creates) are no data: DROP OWNED removes them, so they don't count as owned objects.
Q_DEPS = """
SELECT s.dbid, d.datname AS database,
       CASE WHEN s.deptype = 'o' AND s.classid = 'pg_default_acl'::regclass THEN 'd'
            ELSE s.deptype::text END AS deptype,
       count(*)::int AS n
FROM pg_shdepend s LEFT JOIN pg_database d ON d.oid = s.dbid
WHERE s.refclassid = 'pg_authid'::regclass AND s.refobjid = %s
GROUP BY 1, 2, 3"""
Q_OWNED = """
SELECT pg_describe_object(s.classid, s.objid, s.objsubid) AS object
FROM pg_shdepend s
WHERE s.refclassid = 'pg_authid'::regclass AND s.refobjid = %s AND s.deptype = 'o'
  AND s.classid <> 'pg_default_acl'::regclass AND s.dbid = %s
ORDER BY 1 LIMIT %s"""


def plan_drop(t: Target, p: DropPreview, protected: set[str]) -> Plan:
    plan = Plan()
    u = sql.Identifier(p.name)
    with connect(t, None) as conn:
        guard = _Guard(conn, protected)
        role = _check_deletable(guard, p.name)
        if role["rolcreatedb"]:
            plan.notes.append(CREATEDB_WARNING.format(name=p.name))
        oid = conn.execute("SELECT oid FROM pg_roles WHERE rolname = %s", (p.name,)).fetchone()
        assert oid is not None
        main = conn.execute("SELECT current_database() AS db, current_user AS me").fetchone()
        assert main is not None
        if p.reassign_to is not None:
            if p.reassign_to == p.name or p.reassign_to.startswith("pg_"):
                raise ProbeError("Pick another role to take over what this user owns.")
            guard.role(p.reassign_to)
        reachable = {d["name"] for d in _databases(conn) if d["reachable"]}
        deps: dict[str | None, dict[str, int]] = defaultdict(dict)
        for r in conn.execute(Q_DEPS, (oid["oid"],)).fetchall():
            deps[r["database"] if r["dbid"] else None][r["deptype"]] = r["n"]
        if None in deps and deps[None].get("o"):
            shared = [
                r["object"] for r in conn.execute(Q_OWNED, (oid["oid"], 0, OWNED_SHOWN)).fetchall()
            ]
            plan.owned.append({"database": None, "count": deps[None]["o"], "objects": shared})
        before = conn.execute(
            "SELECT rolcanlogin AS can_login, ARRAY(SELECT b.rolname FROM pg_auth_members m"
            " JOIN pg_roles b ON b.oid = m.roleid WHERE m.member = r.oid) AS member_of"
            " FROM pg_roles r WHERE r.oid = %s",
            (oid["oid"],),
        ).fetchone()
        plan.before = dict(before or {})

    databases = sorted(d for d in deps if d is not None)
    unreachable = [d for d in databases if d not in reachable]
    for db in databases:
        if db in unreachable or not deps[db].get("o"):
            continue
        with connect(t, db) as conn:
            dbid = conn.execute(
                "SELECT oid FROM pg_database WHERE datname = current_database()"
            ).fetchone()
            assert dbid is not None
            objs = [
                r["object"]
                for r in conn.execute(Q_OWNED, (oid["oid"], dbid["oid"], OWNED_SHOWN)).fetchall()
            ]
        plan.owned.append({"database": db, "count": deps[db]["o"], "objects": objs})

    if unreachable:
        plan.blocked = (
            f"{p.name} has objects or privileges in databases DataCore can't connect to: "
            + ", ".join(unreachable)
            + ". Remove them there first."
        )
    elif plan.owned and p.reassign_to is None:
        plan.blocked = (
            f"{p.name} owns objects. Pick a role to take them over; DataCore never drops them."
        )
    target = p.reassign_to or main["me"]
    # REASSIGN/DROP OWNED in any database also cover shared objects (databases it owns,
    # database privileges); with only those, the maintenance database does.
    work = [db for db in databases if db in reachable]
    if not work and None in deps:
        work = [main["db"]]
    with connect(t, None) as conn:
        for db in work:
            for stmt in (
                sql.SQL("REASSIGN OWNED BY {} TO {}").format(u, sql.Identifier(target)),
                sql.SQL("DROP OWNED BY {}").format(u),
            ):
                plan.steps.append(Step(db, stmt.as_string(conn), stmt))
        stmt = sql.SQL("DROP ROLE {}").format(u)
        plan.steps.append(Step(None, stmt.as_string(conn), stmt))
    if plan.owned:
        plan.notes.append(f"What {p.name} owns goes to {target}; nothing is dropped.")
    elif work:
        plan.notes.append(
            f"{p.name} owns nothing; its privileges are removed. Anything it creates before the"
            f" delete runs goes to {target} rather than being dropped."
        )
    return plan


def apply_drop(t: Target, p: DropUser, protected: set[str]) -> dict[str, Any]:
    plan = plan_drop(t, p, protected)
    if plan.blocked:
        raise ProbeError(plan.blocked)
    if plan.fingerprint() != p.fingerprint:
        raise _stale()
    done: list[str] = []
    for db in plan.databases():
        try:
            with connect(t, db, read_only=False) as conn:
                for s in plan.steps:
                    if s.database == db and s.stmt is not None:
                        conn.execute(s.stmt)
                conn.commit()
        except psycopg.Error as exc:
            applied = ", ".join(done) or "none"
            raise ProbeError(
                f"Stopped at database {db}: {_err(t, exc)} Done before it: {applied}."
                f" {p.name} still exists."
            ) from None
        done.append(db)
    with connect(t, None, read_only=False) as conn:
        guard = _Guard(conn, protected)
        try:
            _check_deletable(guard, p.name)  # once more, right before the drop
            final = plan.steps[-1]
            assert final.database is None and final.stmt is not None
            conn.execute(final.stmt)
            conn.commit()
        except psycopg.Error as exc:
            raise ProbeError(_err(t, exc)) from None
    moved = f" Ownership went to {p.reassign_to}." if plan.owned else ""
    return {
        "message": f"User {p.name} deleted.{moved}",
        "statements": [s.text for s in plan.steps][:500],
        "owned": plan.owned,
        "before": plan.before,
    }


# ------------------------------------------------------------------ overview


Q_ROLES = f"""
SELECT r.rolname, r.rolcanlogin, r.rolsuper, r.rolcreaterole, r.rolcreatedb,
       r.rolreplication, r.rolbypassrls, r.rolconnlimit, {INHERITS_ADMIN} AS inherits_admin,
       ARRAY(SELECT b.rolname FROM pg_auth_members m JOIN pg_roles b ON b.oid = m.roleid
             WHERE m.member = r.oid ORDER BY b.rolname) AS member_of
FROM pg_roles r WHERE r.rolname !~ '^pg_' ORDER BY NOT r.rolcanlogin, r.rolname LIMIT 1000"""


def overview(t: Target, protected: set[str]) -> dict[str, Any]:
    with connect(t, None) as conn:
        roles = [dict(r) for r in conn.execute(Q_ROLES).fetchall()]
        dbs = [d for d in _databases(conn) if not d["template"]]
    reachable = [d["name"] for d in dbs if d["reachable"]][:MAX_DATABASES]
    facts = _read_each(t, reachable, read_facts)
    users = []
    for r in roles:
        reason = _protected_reason(r, {x for x in protected if x})
        users.append(
            {
                "name": r["rolname"],
                "can_login": r["rolcanlogin"],
                "connection_limit": r["rolconnlimit"],
                "member_of": r["member_of"],
                "protected": None if reason == CREATEDB_ONLY else reason,
                "delete_only": reason == CREATEDB_ONLY,
                "superuser": r["rolsuper"],
                "access": {db: summarize(f, r["rolname"]) for db, f in facts.items()},
            }
        )
    return {
        "databases": [{"name": d["name"], "reachable": d["name"] in facts} for d in dbs],
        "users": users,
        "management_login": next(iter(facts.values())).me if facts else None,
        "all_databases_note": ALL_DATABASES_NOTE,
        "presets": {k: {kind: sorted(v[kind]) for kind in KINDS} for k, v in PRESETS.items()},
    }


# ------------------------------------------------------------------ entry point


def apply(t: Target, op: str, p: _Params, protected: set[str]) -> dict[str, Any]:
    try:
        if isinstance(p, UsersOverview):
            return overview(t, protected)
        if isinstance(p, AccessPreview):
            return plan_access(t, p, protected, new=p.new).public()
        if isinstance(p, CreateAccessUser | SetUserAccess):
            return apply_access(t, p, protected)
        if isinstance(p, DropUser):
            return apply_drop(t, p, protected)
        if isinstance(p, DropPreview):
            return plan_drop(t, p, protected).public()
    except psycopg.Error as exc:
        raise ProbeError(_err(t, exc)) from None
    raise ProbeError("Unknown change.")
