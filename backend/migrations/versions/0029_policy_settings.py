"""Policies editable in the UI and organization-wide approvals (Phase 16c, D-121).

Revision ID: 0029
Revises: 0028
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {"settings.manage": ("admin",)}


def upgrade() -> None:
    op.create_table(
        "policy_setting",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    # Organization-wide approval requests (the two-factor switch) have no environment.
    op.alter_column("approval_request", "environment_id", nullable=True)
    conn = op.get_bind()
    for perm, roles in _GRANTS.items():
        for key in roles:
            conn.execute(
                sa.text(
                    "INSERT INTO role_permission (role_id, permission) "
                    "SELECT id, :perm FROM role WHERE key = :key ON CONFLICT DO NOTHING"
                ),
                {"perm": perm, "key": key},
            )


def downgrade() -> None:
    for perm in _GRANTS:
        op.execute(sa.text("DELETE FROM role_permission WHERE permission = :p").bindparams(p=perm))
        op.execute(sa.text("DELETE FROM access_grant WHERE permission = :p").bindparams(p=perm))
    # Requests without an environment can't survive the NOT NULL; they are org policy ones.
    op.execute(
        "DELETE FROM approval_decision WHERE request_id IN "
        "(SELECT id FROM approval_request WHERE environment_id IS NULL)"
    )
    op.execute("DELETE FROM approval_request WHERE environment_id IS NULL")
    op.alter_column("approval_request", "environment_id", nullable=False)
    op.drop_table("policy_setting")
