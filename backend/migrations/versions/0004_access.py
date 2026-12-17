"""Roles, permissions, access grants, invitation/reset tokens (Phase 2c).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)

# Frozen copy of the built-in roles at this revision (later revisions add permissions).
_ADMIN = [
    "employee.read",
    "employee.invite",
    "employee.update",
    "employee.disable",
    "employee.unlock",
    "employee.password_reset",
    "employee.mfa_reset",
    "employee.session.revoke",
    "access.grant",
    "audit.read",
]
_ROLES = [
    (
        "viewer",
        "Viewer",
        "View assigned environments and resources. Gains permissions as modules ship.",
        False,
        [],
    ),
    ("editor", "Editor", "Perform permitted operational changes within assigned scope.", False, []),
    (
        "admin",
        "Admin",
        "Manage employees, roles and access. Not a database superuser.",
        True,
        _ADMIN,
    ),
]


def _created() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    role = op.create_table(
        "role",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("built_in", sa.Boolean(), nullable=False),
        sa.Column("mfa_required", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_role")),
        sa.UniqueConstraint("key", name=op.f("uq_role_key")),
    )
    role_permission = op.create_table(
        "role_permission",
        sa.Column("role_id", _UUID, nullable=False),
        sa.Column("permission", sa.String(128), nullable=False),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["role.id"],
            name=op.f("fk_role_permission_role_id_role"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("role_id", "permission", name=op.f("pk_role_permission")),
    )
    op.create_table(
        "access_grant",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("employee_id", _UUID, nullable=False),
        sa.Column("role_id", _UUID, nullable=True),
        sa.Column("permission", sa.String(128), nullable=True),
        sa.Column("effect", sa.String(8), nullable=False),
        sa.Column("scope_path", sa.String(512), nullable=False),
        sa.Column("created_by", _UUID, nullable=True),
        _created(),
        sa.CheckConstraint(
            "(role_id IS NULL) <> (permission IS NULL)",
            name=op.f("ck_access_grant_role_xor_permission"),
        ),
        sa.CheckConstraint("effect IN ('allow', 'deny')", name=op.f("ck_access_grant_effect")),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employee.id"],
            name=op.f("fk_access_grant_employee_id_employee"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["role_id"], ["role.id"], name=op.f("fk_access_grant_role_id_role"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_access_grant")),
    )
    op.create_index(op.f("ix_access_grant_employee_id"), "access_grant", ["employee_id"])
    op.create_table(
        "employee_token",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("employee_id", _UUID, nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", _UUID, nullable=True),
        _created(),
        sa.CheckConstraint(
            "purpose IN ('invite', 'reset')", name=op.f("ck_employee_token_purpose")
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employee.id"],
            name=op.f("fk_employee_token_employee_id_employee"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_employee_token")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_employee_token_token_hash")),
    )
    op.create_index(op.f("ix_employee_token_employee_id"), "employee_token", ["employee_id"])

    for key, name, desc, mfa, perms in _ROLES:
        rid = uuid.uuid4()
        op.bulk_insert(
            role,
            [
                {
                    "id": rid,
                    "key": key,
                    "name": name,
                    "description": desc,
                    "built_in": True,
                    "mfa_required": mfa,
                }
            ],
        )
        if perms:
            op.bulk_insert(role_permission, [{"role_id": rid, "permission": p} for p in perms])


def downgrade() -> None:
    op.drop_table("employee_token")
    op.drop_table("access_grant")
    op.drop_table("role_permission")
    op.drop_table("role")
