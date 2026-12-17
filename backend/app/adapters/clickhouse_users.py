"""Simple database users for ClickHouse (Phase 17b, D-125): the same Users tab as PostgreSQL.

A user gets an access level (Read-only, Read-write or Custom) on one database or on every
database. Every change is planned first: the preview lists the exact statements, its
fingerprint goes with the change, and the worker plans again and refuses if anything moved.

ClickHouse specifics:
- Users and grants are server-wide, so one connection reads everything.
- Access is granted on `db.*`, which also covers tables created later. A GRANT or REVOKE
  on `db.*` replaces narrower table grants and partial revokes of the same privilege.
- "All databases" is every non-system database that exists now. DataCore never grants on
  `*.*` (Phase 5b), so a database created later needs the access saved again.
- Privileges form a tree (ALTER > ALTER TABLE > ALTER DELETE): what a user holds is
  worked out from `system.privileges`, so a grant of ALTER counts as ALTER DELETE.
- Only direct grants of the managed privileges are changed. Roles, other privileges and
  `*.*` grants stay as they are; the plan says so.
- Deleting a user is DROP USER. ClickHouse users own nothing, and the server removes
  the user from row policies, quotas and settings profiles itself.

Safety: identifiers via `quote_ident`, privileges from a fixed list. DataCore's own logins,
`default`, users from config files and users with administrative rights (directly or via a
role) are never changed. Passwords are generated, sent as a SHA-256 hash and shown once."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.clickhouse_admin import (
    ADMIN_GRANTS,
    NEW_NAME_PATTERN,
    Name,
    _Params,
    _sha256,
    quote_ident,
    quote_str,
)
from app.adapters.clickhouse_catalog import connect
from app.adapters.postgres_admin import generate_password

MANAGED = (
    "SELECT",
    "INSERT",
    "ALTER UPDATE",
    "ALTER DELETE",
    "CREATE TABLE",
    "DROP TABLE",
    "TRUNCATE",
    "OPTIMIZE",
)
Privilege = Literal[MANAGED]  # type: ignore[valid-type]
PRESETS: dict[str, tuple[str, ...]] = {
    "read_only": ("SELECT",),
    "read_write": ("SELECT", "INSERT", "ALTER UPDATE", "ALTER DELETE"),
    "none": (),
}
SYSTEM_DATABASES = ("system", "INFORMATION_SCHEMA", "information_schema")
RESERVED = frozenset({"default"})
MAX_DATABASES = 200
CREATE_USER_TEXT = "IDENTIFIED WITH sha256_hash BY '<generated, shown once>'"
ALL_DATABASES_NOTE = (
    "All databases means every database that exists now. A database created later isn't"
    " covered: save the user's access again after creating one. New tables in a covered"
    " database are covered automatically."
)
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


# ------------------------------------------------------------------ requests


class AccessSpec(_Params):
    name: Name
    database: Name | None = None  # None: every database
    level: Literal["read_only", "read_write", "custom", "none"]
    privileges: list[Privilege] | None = Field(default=None, max_length=len(MANAGED))

    @model_validator(mode="after")
    def _custom_only(self) -> AccessSpec:
        if (self.privileges is not None) != (self.level == "custom"):
            raise ValueError("privileges go with the custom level only")
        return self

    def wanted(self) -> frozenset[str]:
        if self.level == "custom":
            return frozenset(self.privileges or ())
        return frozenset(PRESETS[self.level])


class AccessPreview(AccessSpec):
    new: bool = False


class CreateAccessUser(AccessSpec):
    name: str = Field(pattern=NEW_NAME_PATTERN)
    fingerprint: Fingerprint


class SetUserAccess(AccessSpec):
    fingerprint: Fingerprint


class DropPreview(_Params):
    name: Name


class DropUser(_Params):
    name: Name
    confirm: str
    fingerprint: Fingerprint

    @field_validator("confirm")
    @classmethod
    def _typed(cls, v: str, info: Any) -> str:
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
    "users_overview": "clickhouse.read",
    **{op: "clickhouse.access.manage" for op in PARAMS if op != "users_overview"},
}
READS: frozenset[str] = frozenset({"users_overview", "access_preview", "drop_user_preview"})
NEEDS_MANAGE_LOGIN: frozenset[str] = frozenset(PARAMS) - {"users_overview"}


# ------------------------------------------------------------------ what the server holds


@dataclass(frozen=True)
class Grant:
    user: str | None
    role: str | None
    access: str
    database: str | None
    table: str | None
    column: str | None
    revoke: bool


@dataclass
class Facts:
    databases: list[str]
    users: dict[str, dict[str, Any]]  # name -> system.users row
    roles: set[str]
    grants: list[Grant]
    role_grants: list[tuple[str | None, str | None, str]]  # user, role, granted role
    ancestors: dict[str, set[str]]  # managed privilege -> every group above it

    def implies(self, access: str, leaf: str) -> bool:
        return access == leaf or access in self.ancestors.get(leaf, set())

    def direct(self, user: str) -> list[Grant]:
        return [g for g in self.grants if g.user == user]

    def roles_of(self, user: str) -> list[str]:
        return sorted({r for u, _, r in self.role_grants if u == user})

    def admin(self, user: str) -> bool:
        """Administrative rights, held directly or through roles (nested)."""
        seen: set[str] = set()
        todo = [("user", user)]
        while todo:
            kind, name = todo.pop()
            for g in self.grants:
                owner = g.user if kind == "user" else g.role
                if (
                    owner == name
                    and g.database is None
                    and not g.revoke
                    and g.access in ADMIN_GRANTS
                ):
                    return True
            for u, r, granted in self.role_grants:
                if (u if kind == "user" else r) == name and granted not in seen:
                    seen.add(granted)
                    todo.append(("role", granted))
        return False


def read_facts(client: Any) -> Facts:
    def rows(sql: str) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in client.query(sql).result_rows]

    parent = dict(rows("SELECT privilege, parent_group FROM system.privileges"))
    ancestors: dict[str, set[str]] = {}
    for leaf in MANAGED:
        up, p = set(), parent.get(leaf)
        while p and p not in up:
            up.add(p)
            p = parent.get(p)
        ancestors[leaf] = up
    names = ", ".join(quote_str(d) for d in SYSTEM_DATABASES)
    databases = [
        r[0]
        for r in rows(
            f"SELECT name FROM system.databases WHERE name NOT IN ({names}) ORDER BY name"  # noqa: S608
        )
    ]
    users = {
        r[0]: {
            "storage": r[1],
            "auth": list(r[2]),
            "hosts": [*r[3], *r[4], *r[5], *r[6]],
        }
        for r in rows(
            "SELECT name, storage, auth_type, host_ip, host_names, host_names_regexp,"
            " host_names_like FROM system.users ORDER BY name"
        )
    }
    roles = {r[0] for r in rows("SELECT name FROM system.roles")}
    grants = [
        Grant(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6]))
        for r in rows(
            "SELECT user_name, role_name, access_type, database, table, column,"
            " is_partial_revoke FROM system.grants"
        )
    ]
    role_grants = [
        (r[0], r[1], r[2])
        for r in rows("SELECT user_name, role_name, granted_role_name FROM system.role_grants")
    ]
    return Facts(databases, users, roles, grants, role_grants, ancestors)


def summarize(f: Facts, user: str, database: str) -> dict[str, Any]:
    """What `user` holds directly on `database`: full privileges, partial ones (only on some
    tables or columns), other privileges, and the level they add up to."""
    mine = f.direct(user)
    full: list[str] = []
    partial: list[str] = []
    for leaf in MANAGED:

        def has(*, db: bool, table: bool, revoke: bool, leaf: str = leaf) -> bool:
            return any(
                g.revoke == revoke
                and f.implies(g.access, leaf)
                and ((g.database == database) if db else g.database is None)
                and ((g.table is not None) == table)
                for g in mine
            )

        whole = (
            has(db=False, table=False, revoke=False) and not has(db=True, table=False, revoke=True)
        ) or has(db=True, table=False, revoke=False)
        if whole and has(db=True, table=True, revoke=True):
            partial.append(leaf)  # granted on the database, revoked on some tables
        elif whole:
            full.append(leaf)
        elif has(db=True, table=True, revoke=False):
            partial.append(leaf)
    other = sorted(
        {
            g.access
            for g in mine
            if not g.revoke
            and g.access not in MANAGED
            and g.access not in ADMIN_GRANTS
            and (g.database == database or g.database is None)
        }
    )
    held = frozenset(full)
    level = "custom"
    if not held and not partial:
        level = "none"
    elif not partial:
        level = next((k for k, v in PRESETS.items() if held == frozenset(v) and v), "custom")
    return {"level": level, "privileges": full, "partial": partial, "other": other}


# ------------------------------------------------------------------ plans


@dataclass(frozen=True)
class Step:
    database: str | None
    text: str


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    before: dict[str, Any] = field(default_factory=dict)
    blocked: str | None = None

    def fingerprint(self) -> str:
        body = json.dumps([[s.database, s.text] for s in self.steps], separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()

    def public(self) -> dict[str, Any]:
        return {
            "statements": [{"database": s.database, "sql": s.text} for s in self.steps],
            "fingerprint": self.fingerprint(),
            "notes": self.notes,
            "current": self.before,
            "skipped_databases": [],
            "blocked": self.blocked,
            "owned": [],
        }


def _reason(f: Facts, name: str, protected: set[str]) -> str | None:
    """Why DataCore won't change this user, or None."""
    if name in protected:
        return "DataCore's own login"
    if name in RESERVED:
        return "the built-in default user"
    info = f.users.get(name)
    if info and info["storage"] == "users_xml":
        return "defined in a config file"
    if f.admin(name):
        return "has administrative rights"
    return None


def _check_editable(f: Facts, name: str, protected: set[str]) -> None:
    if name not in f.users:
        raise ProbeError(f"User {name!r} doesn't exist.")
    reason = _reason(f, name, protected)
    if reason:
        raise ProbeError(f"DataCore doesn't change {name!r}: {reason}.")


def _scope(f: Facts, database: str | None) -> list[str]:
    if database is None:
        if len(f.databases) > MAX_DATABASES:
            raise ProbeError(
                f"There are more than {MAX_DATABASES} databases; pick one database instead."
            )
        return list(f.databases)
    if database not in f.databases:
        raise ProbeError(f"Database {database!r} doesn't exist (or is a system database).")
    return [database]


def _ordered(privileges: set[str] | frozenset[str]) -> str:
    return ", ".join(p for p in MANAGED if p in privileges)  # fixed list only


def plan_access(f: Facts, p: AccessSpec, protected: set[str], *, new: bool) -> Plan:
    plan = Plan()
    if new:
        if not re.fullmatch(NEW_NAME_PATTERN, p.name):
            raise ProbeError("A new user name is lowercase letters, digits and _ (up to 63).")
        if p.name in protected or p.name in RESERVED:
            raise ProbeError(f"{p.name!r} is reserved.")
        if p.name in f.users or p.name in f.roles:
            raise ProbeError(f"{p.name!r} already exists.")
        if p.level == "none":
            raise ProbeError("Pick an access level for the new user.")
        plan.steps.append(Step(None, f"CREATE USER {quote_ident(p.name)} {CREATE_USER_TEXT}"))
    else:
        _check_editable(f, p.name, protected)
    wanted = p.wanted()
    u = quote_ident(p.name)
    kept_global: set[str] = set()
    for db in _scope(f, p.database):
        now = summarize(f, p.name, db) if not new else {"privileges": [], "partial": []}
        plan.before[db] = now
        full, part = set(now["privileges"]), set(now["partial"])
        on = f"{quote_ident(db)}.*"
        revoke = (full | part) - wanted
        grant = (wanted - full) | (wanted & part)
        if revoke:
            plan.steps.append(Step(db, f"REVOKE {_ordered(revoke)} ON {on} FROM {u}"))
        if grant:
            plan.steps.append(Step(db, f"GRANT {_ordered(grant)} ON {on} TO {u}"))
        if not new:
            kept_global |= {
                leaf
                for leaf in revoke
                if any(
                    g.database is None and not g.revoke and f.implies(g.access, leaf)
                    for g in f.direct(p.name)
                )
            }
    if kept_global:
        plan.notes.append(
            f"{p.name} holds {_ordered(kept_global)} on every database (*.*): the REVOKE"
            " makes an exception for this database only."
        )
    if not new:
        roles = f.roles_of(p.name)
        if roles:
            plan.notes.append(
                f"{p.name} also gets access from roles ({', '.join(roles)}); those are"
                " unchanged. See Users & grants."
            )
        other = sorted({o for db in plan.before.values() for o in db.get("other", [])})
        if other:
            plan.notes.append(f"Other privileges stay as they are: {', '.join(other)}.")
    if p.database is None:
        plan.notes.append(ALL_DATABASES_NOTE)
    return plan


def plan_drop(f: Facts, p: DropPreview | DropUser, protected: set[str], client: Any) -> Plan:
    _check_editable(f, p.name, protected)
    plan = Plan(steps=[Step(None, f"DROP USER {quote_ident(p.name)}")])
    grants = [r[0] for r in client.query(f"SHOW GRANTS FOR {quote_ident(p.name)}").result_rows]
    plan.before = {"grants": grants, "roles": f.roles_of(p.name)}
    running = client.query(
        "SELECT count() FROM system.processes WHERE user = {u:String}",
        parameters={"u": p.name},
    ).result_rows[0][0]
    if running:
        plan.notes.append(
            f"{p.name} has {running} running quer{'y' if running == 1 else 'ies'}; they"
            " finish, new logins are refused."
        )
    plan.notes.append(
        "ClickHouse users own no tables: nothing else is dropped. The user is also removed"
        " from any row policy, quota or settings profile that names it."
    )
    return plan


def _stale() -> ProbeError:
    return ProbeError("The user's access changed since the preview. Preview again.")


def apply_access(client: Any, op: str, p: AccessSpec, protected: set[str]) -> dict[str, Any]:
    new = op == "create_user_with_access" or (isinstance(p, AccessPreview) and p.new)
    f = read_facts(client)
    plan = plan_access(f, p, protected, new=new)
    if op == "access_preview":
        return {"message": "Preview only; nothing changed.", **plan.public()}
    assert isinstance(p, (CreateAccessUser, SetUserAccess))
    if plan.fingerprint() != p.fingerprint:
        raise _stale()
    password: str | None = None
    applied: list[str] = []
    for step in plan.steps:
        try:
            if step.database is None and new:
                secret = generate_password()
                client.command(
                    f"CREATE USER {quote_ident(p.name)} IDENTIFIED WITH sha256_hash BY "
                    + quote_str(_sha256(secret))
                )
                password = secret  # only once the user exists
            else:
                client.command(step.text)
        except Exception as exc:
            done = f" Already applied: {len(applied)} statement(s)." if applied else ""
            if password is None:
                raise ProbeError(f"Stopped at {step.text!r}: {exc}.{done}") from None
            return {
                "message": f"User {p.name} was created, but not all access was granted:"
                f" stopped at {step.text!r}.{done} Edit its access to finish.",
                "password": password,
                "statements": applied,
                "before": plan.before,
            }
        applied.append(step.text)
    what = f"User {p.name} created." if new else f"Access of {p.name} updated."
    return {
        "message": what if applied else "Nothing to change.",
        **({"password": password} if password else {}),
        "statements": applied,
        "databases": sorted({s.database for s in plan.steps if s.database}),
        "before": plan.before,
    }


def apply_drop(
    client: Any, op: str, p: DropPreview | DropUser, protected: set[str]
) -> dict[str, Any]:
    f = read_facts(client)
    plan = plan_drop(f, p, protected, client)
    if op == "drop_user_preview":
        return {"message": "Preview only; nothing changed.", **plan.public()}
    assert isinstance(p, DropUser)
    if plan.fingerprint() != p.fingerprint:
        raise _stale()
    client.command(plan.steps[0].text)
    return {
        "message": f"User {p.name} deleted.",
        "statements": [plan.steps[0].text],
        "before": plan.before,
    }


def overview(client: Any, protected: set[str], management_login: str | None) -> dict[str, Any]:
    f = read_facts(client)
    users = []
    for name, info in f.users.items():
        users.append(
            {
                "name": name,
                "can_login": bool(info["hosts"]),
                "storage": info["storage"],
                "auth": info["auth"],
                "protected": _reason(f, name, protected),
                "admin": f.admin(name),
                "roles": f.roles_of(name),
                "access": {db: summarize(f, name, db) for db in f.databases},
            }
        )
    users.sort(key=lambda u: (u["protected"] is not None, u["name"]))
    return {
        "users": users,
        "databases": [{"name": d, "reachable": True} for d in f.databases],
        "management_login": management_login,
        "all_databases_note": ALL_DATABASES_NOTE,
        "presets": {k: list(v) for k, v in PRESETS.items()},
        "privileges": list(MANAGED),
    }


def apply(t: Target, op: str, p: _Params, protected: set[str]) -> dict[str, Any]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    with connect(t, readonly=False, send_receive_timeout=60) as client:
        try:
            if isinstance(p, UsersOverview):
                return overview(client, protected, t.username)
            if isinstance(p, AccessSpec):
                return apply_access(client, op, p, protected)
            if isinstance(p, (DropPreview, DropUser)):
                return apply_drop(client, op, p, protected)
        except (ClickHouseError, OSError) as exc:
            raise ProbeError(scrub(f"ClickHouse refused: {exc}", t.password)) from None
    raise ProbeError("Unknown change.")
