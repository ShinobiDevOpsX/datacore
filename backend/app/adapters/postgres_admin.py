"""PostgreSQL changes (Phase 4b): users, passwords, role membership, privileges, cancel.

Safety rules, enforced here regardless of who asks:
- Object and role names are only ever quoted with `psycopg.sql.Identifier`; privilege
  keywords come from fixed lists. Nothing the user typed is formatted into SQL text.
- DataCore never creates or alters a role into superuser, CREATEROLE, CREATEDB,
  REPLICATION or BYPASSRLS, and never changes, grants to, or grants membership in a
  privileged role (those attributes, or a built-in pg_ role outside a short safe list).
- It never touches the endpoint's own logins.
- Passwords are generated here, sent as a SCRAM verifier (the plain text never reaches the
  server's statement log) and returned once to the caller. They are never stored or logged.
- No CASCADE: a REVOKE that other grants depend on fails instead of spreading.

Simple user management (Phase 17a: access levels, all databases, edit, delete) lives in
postgres_users and is registered at the end of this module."""

from __future__ import annotations

import secrets
import string
from typing import Annotated, Any, Literal

import psycopg
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.postgres_catalog import NAME_MAX, connect

NEW_ROLE_PATTERN = r"^[a-z_][a-z0-9_]{0,62}$"
Name = Annotated[str, Field(min_length=1, max_length=NAME_MAX)]

# Built-in roles that can be granted: they read or monitor, nothing administrative.
SAFE_BUILTIN_ROLES = frozenset(
    {
        "pg_read_all_data",
        "pg_write_all_data",
        "pg_monitor",
        "pg_read_all_stats",
        "pg_read_all_settings",
        "pg_stat_scan_tables",
    }
)

PRIVILEGES: dict[str, tuple[str, ...]] = {
    "database": ("CONNECT", "CREATE", "TEMPORARY"),
    "schema": ("USAGE", "CREATE"),
    "table": ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"),
    "sequence": ("USAGE", "SELECT", "UPDATE"),
    "function": ("EXECUTE",),
}


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def _no_nul(cls, v: Any) -> Any:
        if isinstance(v, str) and "\x00" in v:
            raise ValueError("invalid character")
        return v


class CreateUser(_Params):
    name: str = Field(pattern=NEW_ROLE_PATTERN)
    connection_limit: int = Field(default=-1, ge=-1, le=10000)
    member_of: list[Name] = Field(default_factory=list, max_length=20)


class RoleName(_Params):
    name: Name


class SetLogin(_Params):
    name: Name
    enabled: bool
    end_sessions: bool = False  # when disabling: also end its open sessions (KI-037)

    @model_validator(mode="after")
    def _only_when_disabling(self) -> SetLogin:
        if self.enabled and self.end_sessions:
            raise ValueError("sessions are only ended when a login is disabled")
        return self


class Membership(_Params):
    role: Name  # the group role being granted
    member: Name


class PrivilegeChange(_Params):
    grantee: Name
    object_type: Literal["database", "schema", "table", "sequence", "function"]
    database: Name
    schema_name: Name | None = Field(default=None, alias="schema")
    objects: list[Name] = Field(default_factory=list, max_length=100)
    all_in_schema: bool = False
    privileges: list[str] = Field(min_length=1, max_length=7)


class Cancel(_Params):
    pid: int = Field(gt=0, lt=2**31)


PARAMS: dict[str, type[_Params]] = {
    "create_user": CreateUser,
    "set_login": SetLogin,
    "rotate_password": RoleName,
    "grant_membership": Membership,
    "revoke_membership": Membership,
    "grant": PrivilegeChange,
    "revoke": PrivilegeChange,
    "cancel_query": Cancel,
}

# Permission per change; ALLOWED_ON_PRODUCTION lists those that never need approval (Phase 13b).
PERMISSION = {
    "create_user": "postgres.role.manage",
    "set_login": "postgres.role.manage",
    "rotate_password": "postgres.role.manage",
    "grant_membership": "postgres.role.manage",
    "revoke_membership": "postgres.role.manage",
    "grant": "postgres.privilege.manage",
    "revoke": "postgres.privilege.manage",
    "cancel_query": "postgres.query.cancel",
}
ALLOWED_ON_PRODUCTION = frozenset({"cancel_query"})
# Cancel uses the management login when there is one, else the read-only login.
NEEDS_MANAGE_LOGIN = frozenset(PERMISSION) - {"cancel_query"}
UNAUDITED: frozenset[str] = frozenset()


def validate(op: str, params: dict[str, Any]) -> _Params:
    model = PARAMS.get(op)
    if model is None:
        raise ProbeError("Unknown change.")
    try:
        return model.model_validate(params)
    except ValidationError as exc:
        whole = [e["msg"].removeprefix("Value error, ") for e in exc.errors() if not e["loc"]]
        if whole:
            raise ProbeError(whole[0][:1].upper() + whole[0][1:] + ".") from None
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        raise ProbeError(f"Invalid {', '.join(fields)}.") from None


def _end_sessions(conn: psycopg.Connection[Any], name: str) -> str:
    """Terminates the role's sessions on this server (not DataCore's own connection). Needs
    superuser or pg_signal_backend: checked first, because PostgreSQL raises (and would undo
    the disable) instead of skipping sessions it may not end. Targets are never superusers
    (`changeable`)."""
    may = conn.execute(
        "SELECT rolsuper OR pg_has_role(current_user, 'pg_signal_backend', 'MEMBER') AS may"
        " FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    if not (may and may["may"]):
        row = conn.execute(
            "SELECT count(*) AS n FROM pg_stat_activity WHERE usename = %s", (name,)
        ).fetchone()
        n = int(row["n"]) if row else 0
        return (
            f" Its {n} open session(s) were not ended: the management login needs"
            " pg_signal_backend for that."
        )
    row = conn.execute(
        "SELECT count(*) FILTER (WHERE pg_terminate_backend(pid)) AS ended"
        " FROM pg_stat_activity WHERE usename = %s AND pid <> pg_backend_pid()",
        (name,),
    ).fetchone()
    return f" {int(row['ended']) if row else 0} open session(s) ended."


def generate_password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(32))


def _verifier(conn: psycopg.Connection[Any], password: str, role: str) -> str:
    """SCRAM-SHA-256 verifier computed client-side by libpq."""
    return conn.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256").decode()


# True when role `r` is a member, directly or through other roles, of a role with an
# administrative attribute or of a built-in pg_* role outside SAFE_BUILTIN_ROLES. A member
# can SET ROLE to it, so changing or handing out such a role would hand out those rights
# (KI-140). Built from constants only.
INHERITS_ADMIN = (
    "EXISTS (SELECT 1 FROM pg_roles p WHERE p.oid <> r.oid"  # noqa: S608 (constants only)
    " AND (p.rolsuper OR p.rolcreaterole OR p.rolcreatedb OR p.rolreplication"
    " OR p.rolbypassrls OR (p.rolname ~ '^pg_' AND p.rolname <> ALL (ARRAY["
    + ", ".join(f"'{n}'" for n in sorted(SAFE_BUILTIN_ROLES))
    + "]::name[]))) AND pg_has_role(r.oid, p.oid, 'MEMBER'))"
)


class _Guard:
    def __init__(self, conn: psycopg.Connection[Any], protected: set[str]) -> None:
        self.conn = conn
        self.protected = {p for p in protected if p}

    def role(self, name: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT r.rolname, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication,"  # noqa: S608 (constants only)
            f" r.rolbypassrls, r.rolcanlogin, {INHERITS_ADMIN} AS inherits_admin"
            " FROM pg_roles r WHERE r.rolname = %s",
            (name,),
        ).fetchone()
        if row is None:
            raise ProbeError(f"Role {name!r} doesn't exist.")
        return dict(row)

    def changeable(self, name: str) -> dict[str, Any]:
        """A role DataCore may modify, grant to or add to a group."""
        if name.lower() == "public":
            raise ProbeError("DataCore doesn't grant to PUBLIC.")
        if name in self.protected:
            raise ProbeError("DataCore doesn't change the logins it connects with.")
        r = self.role(name)
        if name.startswith("pg_") or self._privileged(r):
            raise ProbeError(f"{name!r} is a privileged role; change it outside DataCore.")
        return r

    def grantable_group(self, name: str) -> None:
        """A role whose membership DataCore may hand out."""
        if name in SAFE_BUILTIN_ROLES:
            self.role(name)
            return
        if name in self.protected:
            raise ProbeError("DataCore doesn't hand out membership in its own logins.")
        r = self.role(name)
        if name.startswith("pg_") or self._privileged(r):
            raise ProbeError(f"Membership in {name!r} would grant administrative rights.")

    @staticmethod
    def _privileged(r: dict[str, Any]) -> bool:
        return bool(
            r.get("inherits_admin")
            or r["rolsuper"]
            or r["rolcreaterole"]
            or r["rolcreatedb"]
            or r["rolreplication"]
            or r["rolbypassrls"]
        )


def _privilege_sql(p: PrivilegeChange, op: str) -> sql.Composed:
    allowed = PRIVILEGES[p.object_type]
    wanted = sorted({x.upper() for x in p.privileges})
    if any(x not in allowed for x in wanted):
        raise ProbeError(f"{p.object_type.title()} privileges are: {', '.join(allowed)}.")
    privs = sql.SQL(", ").join(sql.SQL(x) for x in wanted)  # from the fixed list above

    if p.object_type == "database":
        if p.objects or p.all_in_schema:
            raise ProbeError("Database privileges apply to the selected database.")
        target = sql.SQL("DATABASE {}").format(sql.Identifier(p.database))
    elif p.object_type == "schema":
        if not p.schema_name or p.objects or p.all_in_schema:
            raise ProbeError("Pick one schema.")
        target = sql.SQL("SCHEMA {}").format(sql.Identifier(p.schema_name))
    else:
        if not p.schema_name:
            raise ProbeError("Pick a schema.")
        plural = {"table": "TABLES", "sequence": "SEQUENCES", "function": "FUNCTIONS"}
        if p.all_in_schema:
            if p.objects:
                raise ProbeError("Pick objects or 'all in schema', not both.")
            target = sql.SQL("ALL {} IN SCHEMA {}").format(
                sql.SQL(plural[p.object_type]), sql.Identifier(p.schema_name)
            )
        elif p.object_type == "function":
            raise ProbeError("Function privileges are granted for all functions in a schema.")
        elif not p.objects:
            raise ProbeError("Pick at least one object.")
        else:
            target = sql.SQL("{} {}").format(
                sql.SQL(p.object_type.upper()),
                sql.SQL(", ").join(sql.Identifier(p.schema_name, o) for o in p.objects),
            )
    verb, prep = ("GRANT", "TO") if op == "grant" else ("REVOKE", "FROM")
    return sql.SQL("{} {} ON {} {} {}").format(
        sql.SQL(verb), privs, target, sql.SQL(prep), sql.Identifier(p.grantee)
    )


def apply(t: Target, op: str, raw: dict[str, Any], protected: set[str]) -> dict[str, Any]:
    """Runs one change in a single transaction. Returns a result for the caller; a
    `password` key, when present, must be shown once and never stored."""
    p = validate(op, raw)
    if op in users.PARAMS:  # Phase 17a: plans across databases, own connections
        return users.apply(t, op, p, protected)
    database = p.database if isinstance(p, PrivilegeChange) else None
    with connect(t, database, read_only=False) as conn:
        guard = _Guard(conn, protected)
        try:
            result = _apply(conn, guard, op, p)
            conn.commit()
        except ProbeError:
            conn.rollback()
            raise
        except psycopg.Error as exc:
            conn.rollback()
            # Statements carry SCRAM verifiers, never plain passwords; scrub the login's own.
            raise ProbeError(scrub(f"PostgreSQL refused: {exc}", t.password)) from None
    return result


def _apply(conn: psycopg.Connection[Any], guard: _Guard, op: str, p: _Params) -> dict[str, Any]:
    if isinstance(p, CreateUser):
        if p.name in guard.protected:
            raise ProbeError("DataCore doesn't change the logins it connects with.")
        for group in p.member_of:
            guard.grantable_group(group)
        password = generate_password()
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION"
                " NOBYPASSRLS INHERIT CONNECTION LIMIT {} PASSWORD {}"
            ).format(
                sql.Identifier(p.name),
                sql.Literal(p.connection_limit),
                sql.Literal(_verifier(conn, password, p.name)),
            )
        )
        for group in p.member_of:
            conn.execute(
                sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), sql.Identifier(p.name))
            )
        return {"message": f"User {p.name} created.", "password": password}

    if isinstance(p, SetLogin):
        before = guard.changeable(p.name)["rolcanlogin"]
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH {}").format(
                sql.Identifier(p.name), sql.SQL("LOGIN" if p.enabled else "NOLOGIN")
            )
        )
        state = "enabled" if p.enabled else "disabled"
        note = "" if p.enabled else " Existing sessions stay connected until they end."
        if p.end_sessions:
            note = _end_sessions(conn, p.name)
        return {"message": f"Login {state} for {p.name}.{note}", "before": {"can_login": before}}

    if isinstance(p, RoleName):  # rotate_password
        guard.changeable(p.name)
        password = generate_password()
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(
                sql.Identifier(p.name), sql.Literal(_verifier(conn, password, p.name))
            )
        )
        return {"message": f"Password changed for {p.name}.", "password": password}

    if isinstance(p, Membership):
        guard.changeable(p.member)
        if op == "grant_membership":
            guard.grantable_group(p.role)
            stmt = "GRANT {} TO {}"
        else:
            guard.role(p.role)
            stmt = "REVOKE {} FROM {}"
        conn.execute(sql.SQL(stmt).format(sql.Identifier(p.role), sql.Identifier(p.member)))
        verb = "added to" if op == "grant_membership" else "removed from"
        return {"message": f"{p.member} {verb} {p.role}."}

    if isinstance(p, PrivilegeChange):
        guard.changeable(p.grantee)
        conn.execute(_privilege_sql(p, op))
        verb = "Granted" if op == "grant" else "Revoked"
        return {"message": f"{verb} {', '.join(sorted({x.upper() for x in p.privileges}))}."}

    if isinstance(p, Cancel):
        row = conn.execute(
            "SELECT a.usename, r.rolsuper FROM pg_stat_activity a"
            " LEFT JOIN pg_roles r ON r.oid = a.usesysid WHERE a.pid = %s",
            (p.pid,),
        ).fetchone()
        if row is None:
            raise ProbeError("That session has already ended.")
        if row["usename"] in guard.protected:
            raise ProbeError("DataCore doesn't cancel its own queries.")
        ok = conn.execute("SELECT pg_cancel_backend(%s) AS ok", (p.pid,)).fetchone()
        if not (ok and ok["ok"]):
            raise ProbeError("PostgreSQL didn't cancel the query (it may have just finished).")
        return {"message": f"Cancel sent to session {p.pid}.", "target_user": row["usename"]}

    raise ProbeError("Unknown change.")


def audit_detail(op: str, raw: dict[str, Any]) -> dict[str, Any]:
    """What the audit log records about a change: the validated request, never a password."""
    try:
        p = validate(op, raw)
    except ProbeError:
        return {"op": op}
    return {"op": op, **p.model_dump(by_alias=True)}


# ---------------------------------------------------------------- Phase 17a simple users
from app.adapters import postgres_users as users  # noqa: E402  (it imports the names above)

PARAMS.update(users.PARAMS)
PERMISSION.update(users.PERMISSION)
# Extra permissions an op needs besides PERMISSION, checked by the API and the worker.
ALSO_NEEDS: dict[str, tuple[str, ...]] = dict(users.ALSO_NEEDS)
# Reads and previews change nothing: allowed everywhere, not audited.
ALLOWED_ON_PRODUCTION = ALLOWED_ON_PRODUCTION | users.READS
UNAUDITED = UNAUDITED | users.READS
NEEDS_MANAGE_LOGIN = NEEDS_MANAGE_LOGIN | users.NEEDS_MANAGE_LOGIN
# These connect to every database in scope: the API waits longer for them.
SLOW_OPS = frozenset(users.PARAMS)
