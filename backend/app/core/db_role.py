"""DataCore's limited database role (KI-012, D-095).

The API and workers connect as this role; only the migrate step connects as the owner.
The role can read and write DataCore's tables but can't create, alter or drop anything,
can only add audit records (no UPDATE, DELETE or TRUNCATE on `audit_event`), and can't
change the migration version. Run after `alembic upgrade head`, as the owner:

    python -m app.core.db_role

It reads DATACORE_APP_DB_PASSWORD (and optionally DATACORE_APP_DB_ROLE, default
datacore_app). The password is turned into a SCRAM verifier locally, so it never reaches
the server or its logs in plain text. Safe to run repeatedly: it resets the grants."""

from __future__ import annotations

import os
import re
import sys
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import sql

from app.core.config import get_settings

ROLE_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
PASSWORD_MIN = 24


class RoleError(Exception):
    pass


def ensure_app_role(conn: psycopg.Connection, role: str, password: str) -> None:
    if not ROLE_PATTERN.match(role):
        raise RoleError("The role name must be lowercase letters, digits and underscores.")
    if len(password) < PASSWORD_MIN:
        raise RoleError(f"The role password must be at least {PASSWORD_MIN} characters.")
    owner = conn.execute("SELECT current_user").fetchone()
    if owner and owner[0] == role:
        raise RoleError("The app role must differ from the owner that runs migrations.")
    found = conn.execute(
        "SELECT rolsuper OR rolcreaterole OR rolcreatedb FROM pg_roles WHERE rolname = %s",
        (role,),
    ).fetchone()
    verifier = conn.pgconn.encrypt_password(
        password.encode(), role.encode(), b"scram-sha-256"
    ).decode()
    ident = sql.Identifier(role)
    attrs = sql.SQL(
        "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
    ).format(sql.Literal(verifier))
    verb = "ALTER ROLE" if found else "CREATE ROLE"
    conn.execute(sql.SQL(verb + " {} ").format(ident) + attrs)
    db = sql.Identifier(conn.info.dbname)
    for stmt in (
        "GRANT CONNECT ON DATABASE {db} TO {r}",
        "REVOKE ALL ON SCHEMA public FROM {r}",
        "GRANT USAGE ON SCHEMA public TO {r}",
        "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {r}",
        "REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {r}",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {r}",
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {r}",
        "REVOKE UPDATE, DELETE, TRUNCATE ON audit_event FROM {r}",
        "REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM {r}",
    ):
        conn.execute(sql.SQL(stmt).format(db=db, r=ident))
    conn.commit()


def main() -> int:
    password = os.environ.get("DATACORE_APP_DB_PASSWORD", "")
    role = os.environ.get("DATACORE_APP_DB_ROLE", "datacore_app")
    app_url = os.environ.get("DATACORE_APP_DATABASE_URL", "")
    if app_url and not password:
        # Production (14a): the app's own URL is the one place its password is kept.
        parts = urlsplit(app_url)
        password, role = unquote(parts.password or ""), unquote(parts.username or role)
    if not password:
        print("app role: DATACORE_APP_DB_PASSWORD not set, skipped")
        return 0
    url = (
        get_settings()
        .database_url.get_secret_value()
        .replace("postgresql+psycopg://", "postgresql://", 1)
    )
    try:
        with psycopg.connect(url) as conn:
            ensure_app_role(conn, role, password)
    except (RoleError, psycopg.Error) as exc:
        print(f"app role: failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    print(f"app role: {role} ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
