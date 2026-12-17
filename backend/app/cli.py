"""Operator CLI. Run inside the api container:

    docker compose -f deployment/compose.yaml exec api python -m app.cli create-employee \\
        --email admin@example.com --name "First Admin"

The password is read from an interactive prompt (or stdin when piped), never from argv,
so it doesn't land in shell history or `ps` output.

`grant-role` is the break-glass path: it needs shell access to the server, bypasses the
in-app escalation rules, and is audited as `access.grant.break_glass`.
"""

import argparse
import getpass
import sys

from sqlalchemy import select

from app.auth.passwords import PasswordPolicyError
from app.core.db import sync_sessions
from app.modules.access.authz import Actor
from app.modules.access.models import AccessGrant, Role
from app.modules.access.service import ORG_SCOPE, encode_scope
from app.modules.audit.service import AuditInput, record_event
from app.modules.employees.models import Employee
from app.modules.employees.service import EmployeeExists, create_employee_sync


def _read_password() -> str:
    if sys.stdin.isatty():
        first = getpass.getpass("Password: ")
        if first != getpass.getpass("Repeat password: "):
            raise SystemExit("Passwords do not match.")
        return first
    return sys.stdin.readline().rstrip("\n")


def _grant_role(session, emp: Employee, role_key: str) -> bool:  # type: ignore[no-untyped-def]
    role = session.execute(select(Role).where(Role.key == role_key)).scalar_one_or_none()
    if role is None:
        print(f"Rejected: unknown role {role_key!r}.", file=sys.stderr)
        return False
    scope = encode_scope(ORG_SCOPE)
    exists = session.execute(
        select(AccessGrant.id).where(
            AccessGrant.employee_id == emp.id,
            AccessGrant.role_id == role.id,
            AccessGrant.effect == "allow",
            AccessGrant.scope_path == scope,
        )
    ).first()
    if not exists:
        session.add(
            AccessGrant(employee_id=emp.id, role_id=role.id, effect="allow", scope_path=scope)
        )
    record_event(
        session,
        AuditInput(
            actor=Actor(id=None, kind="system"),
            action="access.grant.break_glass",
            outcome="success",
            target=f"employee:{emp.id}",
            after={"role": role_key, "scope": scope, "via": "cli", "already_had": bool(exists)},
        ),
    )
    return True


def grant_role(email: str, role_key: str) -> int:
    with sync_sessions()() as session:
        emp = session.execute(
            select(Employee).where(Employee.email == email.strip().lower())
        ).scalar_one_or_none()
        if emp is None:
            print("Rejected: no employee with that email.", file=sys.stderr)
            return 2
        if not _grant_role(session, emp, role_key):
            return 2
        session.commit()
        print(f"Granted {role_key} to {emp.email} (organization-wide).")
    return 0


def create_employee(email: str, name: str, role: str | None = None) -> int:
    password = _read_password()
    with sync_sessions()() as session:
        try:
            emp = create_employee_sync(session, email=email, display_name=name, password=password)
        except PasswordPolicyError as exc:
            print(f"Rejected: {exc}", file=sys.stderr)
            return 2
        except EmployeeExists:
            print("Rejected: an employee with that email already exists.", file=sys.stderr)
            return 2
        except ValueError:
            print("Rejected: invalid email address.", file=sys.stderr)
            return 2
        record_event(
            session,
            AuditInput(
                actor=Actor(id=None, kind="system"),
                action="employee.create",
                outcome="success",
                target=f"employee:{emp.id}",
                after={"email": emp.email, "display_name": emp.display_name, "via": "cli"},
            ),
        )
        if role and not _grant_role(session, emp, role):
            session.rollback()
            return 2
        session.commit()
        print(f"Created employee {emp.id} ({emp.email}){f' with role {role}' if role else ''}.")
    return 0


def setup_code() -> int:
    """Prints a one-time code for the web setup page (D-113); only while no employee exists."""
    from app.auth.setup import SetupClosed, issue_code

    with sync_sessions()() as session:
        try:
            code, expires = issue_code(session)
        except SetupClosed:
            print("Setup is already complete: an employee exists.", file=sys.stderr)
            return 2
        session.commit()
    print(f"Setup code: {code}")
    print(f"Valid until {expires:%Y-%m-%d %H:%M} UTC, for one use. Enter it on the setup page.")
    return 0


def check_endpoints() -> int:
    """Network and connection check of every active endpoint (14b). Run in a worker, which
    has the engine network and reads endpoint passwords; results are audited as manual
    tests. Prints no secret."""
    from app.core.config import get_settings
    from app.modules.environments.connectivity import reachability_report

    with sync_sessions()() as session:
        rows = reachability_report(session, get_settings(), Actor(id=None, kind="system"))
    if not rows:
        print("No active endpoints.")
        return 0
    for r in rows:
        print(
            f"{r.environment} / {r.cluster} / {r.endpoint} ({r.engine}, {r.target}, "
            f"TLS {r.tls_mode}): network {r.network}, {r.health}. {r.detail}"
        )
    bad = [r for r in rows if r.health != "healthy"]
    print(f"{len(rows) - len(bad)} of {len(rows)} endpoint(s) healthy.")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    ce = sub.add_parser("create-employee", help="Create an active employee with a password")
    ce.add_argument("--email", required=True)
    ce.add_argument("--name", required=True)
    ce.add_argument("--role", help="Built-in role key to grant org-wide, e.g. admin")
    gr = sub.add_parser("grant-role", help="Break-glass: grant a role org-wide (audited)")
    gr.add_argument("--email", required=True)
    gr.add_argument("--role", required=True)
    sub.add_parser("setup-code", help="One-time code for the first-admin setup page")
    sub.add_parser("check-endpoints", help="Network and connection check of every endpoint")
    args = parser.parse_args(argv)
    if args.command == "create-employee":
        return create_employee(args.email, args.name, args.role)
    if args.command == "grant-role":
        return grant_role(args.email, args.role)
    if args.command == "setup-code":
        return setup_code()
    if args.command == "check-endpoints":
        return check_endpoints()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
