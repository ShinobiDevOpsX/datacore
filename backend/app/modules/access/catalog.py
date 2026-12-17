"""Permission catalog and built-in roles (SEC §3).

Only permissions for features that exist are listed ("do not expose unsupported
operations"). Later phases add their permissions here and to the built-in roles with a
migration. Dashboard permissions never confer native database privileges.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PermissionDef:
    key: str
    description: str
    # Organization-only permissions can't be granted for a single environment.
    org_only: bool = True


PERMISSIONS: dict[str, PermissionDef] = {
    p.key: p
    for p in [
        PermissionDef("employee.read", "View employees, their roles, sessions and status."),
        PermissionDef("employee.invite", "Invite new employees."),
        PermissionDef("employee.update", "Edit employee details."),
        PermissionDef("employee.disable", "Deactivate and reactivate employees."),
        PermissionDef("employee.unlock", "Clear a sign-in lockout."),
        PermissionDef("employee.password_reset", "Issue password reset links for employees."),
        PermissionDef("employee.mfa_reset", "Remove an employee's MFA factors (lost device)."),
        PermissionDef("employee.session.revoke", "Sign employees out of their sessions."),
        PermissionDef("access.grant", "Assign and revoke roles and permissions."),
        PermissionDef("audit.read", "View the audit trail and every approval request."),
        PermissionDef(
            "approval.decide",
            "Approve or reject operation requests in scope (never your own).",
            org_only=False,
        ),
        PermissionDef(
            "approval.policy.manage", "Choose which operations need single or dual approval."
        ),
        PermissionDef("environment.read", "View environments and their clusters.", org_only=False),
        PermissionDef(
            "environment.manage",
            "Create, edit, disable and archive environments (creating needs organization scope).",
            org_only=False,
        ),
        PermissionDef(
            "connection.read",
            "View endpoint connection details (host, port, engine, health).",
            org_only=False,
        ),
        PermissionDef(
            "connection.manage",
            "Add, edit, disable and archive clusters and endpoints, including secret references.",
            org_only=False,
        ),
        PermissionDef(
            "connection.test",
            "Run connection tests (connects with the endpoint's own credentials, read-only).",
            org_only=False,
        ),
        PermissionDef(
            "postgres.read",
            "Browse PostgreSQL databases, schemas, tables, roles, privileges and statistics.",
            org_only=False,
        ),
        PermissionDef(
            "postgres.monitor",
            "View PostgreSQL sessions, running queries and locks (query text may hold data).",
            org_only=False,
        ),
        PermissionDef(
            "clickhouse.read",
            "Browse ClickHouse databases, tables, users, grants, storage, parts and merges.",
            org_only=False,
        ),
        PermissionDef(
            "clickhouse.monitor",
            "View ClickHouse running queries and query history (query text may hold data).",
            org_only=False,
        ),
        PermissionDef(
            "clickhouse.query.cancel",
            "Cancel a running ClickHouse query.",
            org_only=False,
        ),
        PermissionDef(
            "clickhouse.access.manage",
            "Create ClickHouse users and roles, block logins, rotate passwords, grant/revoke.",
            org_only=False,
        ),
        PermissionDef(
            "clickhouse.ttl.manage",
            "Preview and change ClickHouse table TTL (shortening it deletes data).",
            org_only=False,
        ),
        PermissionDef(
            "redis.read",
            "Browse Redis key names, types and TTLs, server, memory, replication and ACL users.",
            org_only=False,
        ),
        PermissionDef(
            "redis.monitor",
            "View Redis client connections and the slow log (commands may hold data).",
            org_only=False,
        ),
        PermissionDef(
            "redis.data.read",
            "View the contents of Redis keys (often cache or session data).",
            org_only=False,
        ),
        PermissionDef(
            "redis.client.kill",
            "Disconnect a Redis client connection.",
            org_only=False,
        ),
        PermissionDef(
            "redis.data.write",
            "Create, edit, rename and delete single Redis keys and set their TTL.",
            org_only=False,
        ),
        PermissionDef(
            "redis.acl.manage",
            "Create Redis ACL users, set their rules, enable/disable them, rotate passwords.",
            org_only=False,
        ),
        PermissionDef(
            "sql.query",
            "Run read-only SQL queries in the SQL workspace (PostgreSQL, ClickHouse)."
            " Queries are audited with their text.",
            org_only=False,
        ),
        PermissionDef(
            "sql.write",
            "Run write statements (INSERT, UPDATE, DELETE, DDL) in the SQL workspace on"
            " non-production endpoints with a management login, after a preview and typed"
            " confirmation.",
            org_only=False,
        ),
        PermissionDef(
            "sql.query.production",
            "Also run SQL workspace queries on production endpoints (needs sql.query too).",
            org_only=False,
        ),
        PermissionDef(
            "transfer.read",
            "See data transfers (plans, progress, reports) between endpoints in scope: both"
            " the source and the destination must be in scope.",
            org_only=False,
        ),
        PermissionDef(
            "transfer.create",
            "Plan, start, cancel and resume data transfers between non-production endpoints"
            " in scope (source and destination). Writes use the destination's management login.",
            org_only=False,
        ),
        PermissionDef(
            "migration.read",
            "See migration tracks, migrations, dry-run results and schema comparisons for"
            " endpoints in scope (every stage of a track).",
            org_only=False,
        ),
        PermissionDef(
            "migration.write",
            "Write and edit draft migrations on tracks in scope, and check their SQL.",
            org_only=False,
        ),
        PermissionDef(
            "migration.run",
            "Dry-run migrations on stages in scope (always rolled back) and, from Phase 10b,"
            " run them on non-production stages with the management login.",
            org_only=False,
        ),
        PermissionDef(
            "migration.manage",
            "Create, change and archive migration tracks and their stages.",
            org_only=False,
        ),
        PermissionDef(
            "retention.read",
            "See retention settings and partition lifecycle (PostgreSQL partitions, ClickHouse"
            " partitions) on endpoints in scope.",
            org_only=False,
        ),
        PermissionDef(
            "retention.manage",
            "Archive (detach), drop and create partitions on non-production endpoints in scope,"
            " with the management login.",
            org_only=False,
        ),
        PermissionDef(
            "monitoring.read",
            "See the monitoring dashboard (health and counts) for endpoints in scope, background"
            " job status and the service map. Details stay behind each engine's own permissions.",
            org_only=False,
        ),
        PermissionDef(
            "monitoring.manage",
            "Record services and which databases, topics and consumer groups they use.",
            org_only=False,
        ),
        PermissionDef(
            "kafka.read",
            "Browse Kafka/Redpanda brokers, topics, partitions, offsets, settings, consumer"
            " groups, lag and ACLs (never message contents).",
            org_only=False,
        ),
        PermissionDef(
            "kafka.topic.manage",
            "Create Kafka/Redpanda topics, change their settings and retention, add"
            " partitions, delete topics (with safeguards).",
            org_only=False,
        ),
        PermissionDef(
            "kafka.group.manage",
            "Reset a Kafka/Redpanda consumer group's offsets (empty groups only).",
            org_only=False,
        ),
        PermissionDef(
            "kafka.acl.manage",
            "Create and delete Kafka/Redpanda ACLs for topics and consumer groups.",
            org_only=False,
        ),
        PermissionDef(
            "postgres.query.cancel",
            "Cancel a running PostgreSQL query (the session stays connected).",
            org_only=False,
        ),
        PermissionDef(
            "postgres.role.manage",
            "Create PostgreSQL users, enable/disable login, rotate passwords, manage membership.",
            org_only=False,
        ),
        PermissionDef(
            "postgres.privilege.manage",
            "Grant/revoke PostgreSQL database, schema, table, sequence and function privileges.",
            org_only=False,
        ),
        PermissionDef(
            "role.manage",
            "Create, edit, archive and delete custom roles, using only permissions you hold"
            " yourself.",
        ),
        PermissionDef(
            "settings.read",
            "See the Settings page: integration status and tests, effective policies and the"
            " audit log size (never secret values).",
        ),
        PermissionDef(
            "settings.manage",
            "Change the policies on the Settings page (sessions, lockout, invitation and reset"
            " links, SQL defaults). The two-factor switch also needs another admin's approval.",
        ),
    ]
}

ADMIN_PERMISSIONS = frozenset(PERMISSIONS)
_READ = frozenset(
    {
        "environment.read",
        "connection.read",
        "postgres.read",
        "clickhouse.read",
        "redis.read",
        "kafka.read",
        "retention.read",
        "monitoring.read",
    }
)

# key -> (name, description, permissions, mfa_required)
BUILTIN_ROLES: dict[str, tuple[str, str, frozenset[str], bool]] = {
    "viewer": (
        "Viewer",
        "View assigned environments and resources. Gains permissions as modules ship.",
        _READ,
        False,
    ),
    "editor": (
        "Editor",
        "Perform permitted operational changes within assigned scope.",
        _READ
        | {
            "connection.test",
            "postgres.monitor",
            "postgres.query.cancel",
            "clickhouse.monitor",
            "clickhouse.query.cancel",
            "redis.monitor",
            "redis.data.read",
            "redis.client.kill",
            "sql.query",
            "transfer.read",
            "migration.read",
            "migration.write",
        },
        False,
    ),
    "admin": (
        "Admin",
        "Manage employees, roles and access. Not a database superuser.",
        ADMIN_PERMISSIONS,
        True,
    ),
}
