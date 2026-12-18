"""ClickHouse changes (Phase 5b): users, roles, grants, query cancellation, table TTL.

Safety rules, enforced here regardless of who asks:
- DDL can't bind identifiers, so names are quoted with `quote_ident` (backticks, escaped);
  new names must match a strict pattern. Privileges and TTL units come from fixed lists;
  a TTL is built from a checked Date/DateTime column, a number and a unit, never from text.
- DataCore never grants global (`*.*`) privileges or WITH GRANT OPTION, never changes,
  grants to or hands out a privileged user/role (direct global admin grants), and never
  touches its own logins or users defined in config files.
- Passwords are generated here and sent as a SHA-256 hash (`IDENTIFIED WITH sha256_hash`),
  so the plain text never reaches the server's query log; returned once, never stored.
- Shortening or adding a TTL deletes data: it needs `confirm_data_loss` (D-061).

The simple Users tab (Phase 17b) lives in `clickhouse_users`; its ops are registered here."""

from __future__ import annotations

import hashlib
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.clickhouse_catalog import NAME_MAX, connect, table_ttl
from app.adapters.postgres_admin import generate_password

NEW_NAME_PATTERN = r"^[a-z_][a-z0-9_]{0,62}$"
QUERY_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,128}$"
Name = Annotated[str, Field(min_length=1, max_length=NAME_MAX)]

PRIVILEGES = (
    "SELECT",
    "INSERT",
    "ALTER",
    "CREATE TABLE",
    "DROP TABLE",
    "TRUNCATE",
    "OPTIMIZE",
    "SHOW",
)
TTL_UNITS = ("HOUR", "DAY", "WEEK", "MONTH", "YEAR")
_UNIT_DAYS = {"HOUR": 1 / 24, "DAY": 1, "WEEK": 7, "MONTH": 30, "YEAR": 365}
# Global grants that make a user or role an administrator.
ADMIN_GRANTS = (
    "ALL",
    "ACCESS MANAGEMENT",
    "CREATE USER",
    "ALTER USER",
    "DROP USER",
    "CREATE ROLE",
    "ALTER ROLE",
    "DROP ROLE",
    "ROLE ADMIN",
    "SYSTEM",
)


def quote_ident(name: str) -> str:
    """ClickHouse identifier quoting: backticks, with backslash and backtick escaped."""
    return "`" + name.replace("\\", "\\\\").replace("`", "\\`") + "`"


def quote_str(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def _no_nul(cls, v: Any) -> Any:
        if isinstance(v, str) and "\x00" in v:
            raise ValueError("invalid character")
        return v


class CreateUser(_Params):
    name: str = Field(pattern=NEW_NAME_PATTERN)
    roles: list[Name] = Field(default_factory=list, max_length=20)
    default_database: Name | None = None


class CreateRole(_Params):
    name: str = Field(pattern=NEW_NAME_PATTERN)


class UserName(_Params):
    name: Name


class SetLogin(_Params):
    name: Name
    enabled: bool


class Membership(_Params):
    role: Name
    member: Name  # a user or a role


class PrivilegeChange(_Params):
    grantee: Name
    database: Name
    table: Name | None = None  # None: every table in the database
    privileges: list[Literal[PRIVILEGES]] = Field(min_length=1, max_length=len(PRIVILEGES))  # type: ignore[valid-type]


class Cancel(_Params):
    query_id: str = Field(pattern=QUERY_ID_PATTERN)


class TtlChange(_Params):
    database: Name
    table: Name
    remove: bool = False
    column: Name | None = None
    amount: int | None = Field(default=None, ge=1, le=100000)
    unit: Literal["HOUR", "DAY", "WEEK", "MONTH", "YEAR"] | None = None
    confirm_data_loss: bool = False


PARAMS: dict[str, type[_Params]] = {
    "create_user": CreateUser,
    "create_role": CreateRole,
    "set_login": SetLogin,
    "rotate_password": UserName,
    "grant_role": Membership,
    "revoke_role": Membership,
    "grant": PrivilegeChange,
    "revoke": PrivilegeChange,
    "cancel_query": Cancel,
    "ttl_preview": TtlChange,
    "set_ttl": TtlChange,
}
PERMISSION = {
    "create_user": "clickhouse.access.manage",
    "create_role": "clickhouse.access.manage",
    "set_login": "clickhouse.access.manage",
    "rotate_password": "clickhouse.access.manage",
    "grant_role": "clickhouse.access.manage",
    "revoke_role": "clickhouse.access.manage",
    "grant": "clickhouse.access.manage",
    "revoke": "clickhouse.access.manage",
    "cancel_query": "clickhouse.query.cancel",
    "ttl_preview": "clickhouse.ttl.manage",
    "set_ttl": "clickhouse.ttl.manage",
}
ALLOWED_ON_PRODUCTION = frozenset({"cancel_query", "ttl_preview"})
NEEDS_MANAGE_LOGIN = frozenset(PERMISSION) - {"cancel_query", "ttl_preview"}
UNAUDITED = frozenset({"ttl_preview"})


def validate(op: str, params: dict[str, Any]) -> _Params:
    model = PARAMS.get(op)
    if model is None:
        raise ProbeError("Unknown change.")
    try:
        p = model.model_validate(params)
    except ValidationError as exc:
        fields = sorted({".".join(str(x) for x in e["loc"]) or "request" for e in exc.errors()})
        raise ProbeError(f"Invalid {', '.join(fields)}.") from None
    if (
        isinstance(p, TtlChange)
        and not p.remove
        and (p.column is None or p.amount is None or p.unit is None)
    ):
        raise ProbeError("A TTL needs a date column, an amount and a unit.")
    return p


def _sha256(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


class _Guard:
    def __init__(self, client: Any, protected: set[str]) -> None:
        self.client = client
        self.protected = {p for p in protected if p}

    def _one(self, sql: str, **params: Any) -> Any:
        rows = self.client.query(sql, parameters=params).result_rows
        return rows[0] if rows else None

    def _kind(self, name: str) -> tuple[str, str] | None:
        """('user'|'role', storage) or None."""
        row = self._one(
            "SELECT 'user', storage FROM system.users WHERE name = {n:String}"
            " UNION ALL SELECT 'role', storage FROM system.roles WHERE name = {n:String}",
            n=name,
        )
        return (row[0], row[1]) if row else None

    def _privileged(self, name: str) -> bool:
        """Administrative rights held directly or through roles, nested (KI-141)."""
        holders, frontier = {name}, [name]
        while frontier and len(holders) < 1000:
            rows = self.client.query(
                "SELECT granted_role_name FROM system.role_grants"
                " WHERE user_name IN {f:Array(String)} OR role_name IN {f:Array(String)}",
                parameters={"f": frontier},
            ).result_rows
            frontier = [r[0] for r in rows if r[0] not in holders]
            holders.update(frontier)
        row = self._one(
            "SELECT count() FROM system.grants WHERE (user_name IN {h:Array(String)}"
            " OR role_name IN {h:Array(String)}) AND database IS NULL"
            " AND access_type IN {a:Array(String)} AND NOT is_partial_revoke",
            h=sorted(holders),
            a=list(ADMIN_GRANTS),
        )
        return bool(row and row[0])

    def changeable(self, name: str, want: str | None = None) -> str:
        """A user or role DataCore may modify or grant to; returns its kind."""
        if name in self.protected:
            raise ProbeError("DataCore doesn't change the logins it connects with.")
        kind = self._kind(name)
        if kind is None:
            raise ProbeError(f"{name!r} doesn't exist.")
        if want and kind[0] != want:
            raise ProbeError(f"{name!r} is a {kind[0]}, not a {want}.")
        if kind[1] == "users_xml":
            raise ProbeError(f"{name!r} is defined in a config file; change it there.")
        if self._privileged(name):
            raise ProbeError(f"{name!r} has administrative rights; change it outside DataCore.")
        return kind[0]

    def grantable_role(self, name: str) -> None:
        kind = self._kind(name)
        if kind is None or kind[0] != "role":
            raise ProbeError(f"Role {name!r} doesn't exist.")
        if self._privileged(name):
            raise ProbeError(f"Role {name!r} would grant administrative rights.")


def apply(t: Target, op: str, raw: dict[str, Any], protected: set[str]) -> dict[str, Any]:
    from clickhouse_connect.driver.exceptions import ClickHouseError

    p = validate(op, raw)
    if op in users.PARAMS:
        return users.apply(t, op, p, protected)
    with connect(t, readonly=False) as client:
        try:
            return _apply(client, _Guard(client, protected), op, p)
        except (ClickHouseError, OSError) as exc:
            raise ProbeError(scrub(f"ClickHouse refused: {exc}", t.password)) from None


def _apply(client: Any, guard: _Guard, op: str, p: _Params) -> dict[str, Any]:
    if isinstance(p, CreateUser):
        if p.name in guard.protected:
            raise ProbeError("DataCore doesn't change the logins it connects with.")
        for role in p.roles:
            guard.grantable_role(role)
        password = generate_password()
        client.command(
            f"CREATE USER {quote_ident(p.name)} IDENTIFIED WITH sha256_hash BY "
            + quote_str(_sha256(password))
            + _default_db(p)
        )
        if p.roles:
            roles = ", ".join(quote_ident(r) for r in p.roles)
            client.command(f"GRANT {roles} TO {quote_ident(p.name)}")
            client.command(f"ALTER USER {quote_ident(p.name)} DEFAULT ROLE {roles}")
        return {"message": f"User {p.name} created.", "password": password}

    if isinstance(p, CreateRole):
        if guard._kind(p.name):
            raise ProbeError(f"{p.name!r} already exists.")
        client.command(f"CREATE ROLE {quote_ident(p.name)}")
        return {"message": f"Role {p.name} created."}

    if isinstance(p, SetLogin):
        guard.changeable(p.name, "user")
        before = guard._one(
            "SELECT host_ip, host_names FROM system.users WHERE name = {n:String}", n=p.name
        )
        host = "ANY" if p.enabled else "NONE"
        client.command(f"ALTER USER {quote_ident(p.name)} HOST {host}")
        note = (
            " It can now connect from any host."
            if p.enabled
            else " Running queries continue until they finish."
        )
        return {
            "message": f"Login {'allowed' if p.enabled else 'blocked'} for {p.name}.{note}",
            "before": {"host_ip": list(before[0]), "host_names": list(before[1])}
            if before
            else None,
        }

    if isinstance(p, UserName):  # rotate_password
        guard.changeable(p.name, "user")
        password = generate_password()
        client.command(
            f"ALTER USER {quote_ident(p.name)} IDENTIFIED WITH sha256_hash BY "
            + quote_str(_sha256(password))
        )
        return {"message": f"Password changed for {p.name}.", "password": password}

    if isinstance(p, Membership):
        guard.changeable(p.member)
        if op == "grant_role":
            guard.grantable_role(p.role)
            client.command(f"GRANT {quote_ident(p.role)} TO {quote_ident(p.member)}")
            return {"message": f"{p.member} added to {p.role}."}
        client.command(f"REVOKE {quote_ident(p.role)} FROM {quote_ident(p.member)}")
        return {"message": f"{p.member} removed from {p.role}."}

    if isinstance(p, PrivilegeChange):
        guard.changeable(p.grantee)
        on = quote_ident(p.database) + "." + (quote_ident(p.table) if p.table else "*")
        privs = ", ".join(sorted(set(p.privileges)))  # from the fixed list
        if op == "grant":
            client.command(f"GRANT {privs} ON {on} TO {quote_ident(p.grantee)}")
            return {"message": f"Granted {privs} on {p.database}.{p.table or '*'}."}
        client.command(f"REVOKE {privs} ON {on} FROM {quote_ident(p.grantee)}")
        return {"message": f"Revoked {privs} on {p.database}.{p.table or '*'}."}

    if isinstance(p, Cancel):
        row = guard._one(
            "SELECT user FROM system.processes WHERE query_id = {q:String}", q=p.query_id
        )
        if row is None:
            raise ProbeError("That query has already finished.")
        if row[0] in guard.protected:
            raise ProbeError("DataCore doesn't cancel its own queries.")
        client.command(f"KILL QUERY WHERE query_id = {quote_str(p.query_id)} ASYNC")
        return {"message": f"Cancel sent for query {p.query_id}.", "target_user": row[0]}

    if isinstance(p, TtlChange):
        return _ttl(client, op, p)

    raise ProbeError("Unknown change.")


def _default_db(p: CreateUser) -> str:
    return f" DEFAULT DATABASE {quote_ident(p.default_database)}" if p.default_database else ""


_SIMPLE_TTL = re.compile(
    r"^`?(?P<col>[A-Za-z_][A-Za-z0-9_]*)`?\s*\+\s*(?:toInterval(?P<u1>Hour|Day|Week|Month|Year)"
    r"\((?P<n1>\d+)\)|INTERVAL\s+(?P<n2>\d+)\s+(?P<u2>HOUR|DAY|WEEK|MONTH|YEAR))$",
    re.IGNORECASE,
)


def ttl_days(expr: str | None) -> float | None:
    """Days of a simple `col + interval` TTL; None if there is none or it isn't simple."""
    if not expr:
        return None
    m = _SIMPLE_TTL.match(expr.strip())
    if not m:
        return None
    unit = (m.group("u1") or m.group("u2")).upper()
    return int(m.group("n1") or m.group("n2")) * _UNIT_DAYS[unit]


def _ttl(client: Any, op: str, p: TtlChange) -> dict[str, Any]:
    row = client.query(
        "SELECT engine, create_table_query FROM system.tables"
        " WHERE database = {d:String} AND name = {t:String}",
        parameters={"d": p.database, "t": p.table},
    ).result_rows
    if not row:
        raise ProbeError("Table not found.")
    if "MergeTree" not in row[0][0]:
        raise ProbeError("TTL applies to MergeTree tables only.")
    current = table_ttl(row[0][1])
    table = f"{quote_ident(p.database)}.{quote_ident(p.table)}"

    if p.remove:
        proposed = None
        stmt = f"ALTER TABLE {table} REMOVE TTL"
        loses_data = False
        expiring = 0
    else:
        assert p.column and p.amount and p.unit
        col = client.query(
            "SELECT type FROM system.columns"
            " WHERE database = {d:String} AND table = {t:String} AND name = {c:String}",
            parameters={"d": p.database, "t": p.table, "c": p.column},
        ).result_rows
        base_type = re.sub(r"^(Nullable|LowCardinality)\((.*)\)$", r"\2", col[0][0]) if col else ""
        if not re.match(r"^(Date|Date32|DateTime|DateTime64)\b", base_type):
            raise ProbeError("The TTL column must be a Date or DateTime column of this table.")
        proposed = f"{quote_ident(p.column)} + INTERVAL {p.amount} {p.unit}"
        stmt = f"ALTER TABLE {table} MODIFY TTL {proposed}"
        new_days = p.amount * _UNIT_DAYS[p.unit]
        old_days = ttl_days(current)
        # No TTL yet, a shorter one, or one we can't compare: data may be deleted.
        loses_data = current is None or old_days is None or new_days < old_days
        # Only quoted identifiers, a validated int and a fixed unit are interpolated.
        count_sql = f"SELECT count() FROM {table} WHERE {proposed} < now()"  # noqa: S608
        expiring = client.query(count_sql).result_rows[0][0]

    plan = {
        "current": current,
        "proposed": proposed,
        "deletes_data": loses_data,
        "rows_expiring_now": int(expiring),
        "statement": stmt,
    }
    if op == "ttl_preview":
        return {"message": "Preview only; nothing changed.", **plan}
    if loses_data and not p.confirm_data_loss:
        raise ProbeError(
            f"This TTL can delete data ({int(expiring)} rows are already past it). Confirm"
            " that data loss is intended."
        )
    client.command(stmt)
    return {
        "message": f"TTL {'removed' if p.remove else 'set'} on {p.database}.{p.table}.",
        "before": {"ttl": current},
        **plan,
    }


def audit_detail(op: str, raw: dict[str, Any]) -> dict[str, Any]:
    """The validated request for the audit log; never a password."""
    try:
        p = validate(op, raw)
    except ProbeError:
        return {"op": op}
    return {"op": op, **p.model_dump()}


from app.adapters import clickhouse_users as users  # noqa: E402  (it imports the names above)

PARAMS.update(users.PARAMS)
PERMISSION.update(users.PERMISSION)
# Reads and previews change nothing: allowed everywhere, not audited.
ALLOWED_ON_PRODUCTION = ALLOWED_ON_PRODUCTION | users.READS
UNAUDITED = UNAUDITED | users.READS
NEEDS_MANAGE_LOGIN = NEEDS_MANAGE_LOGIN | users.NEEDS_MANAGE_LOGIN
# These may touch every database: the API waits longer for them.
SLOW_OPS = frozenset(users.PARAMS)
