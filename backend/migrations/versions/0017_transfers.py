"""Data transfers (Phase 9a): transfer table and permissions.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {
    "transfer.read": ("editor", "admin"),
    "transfer.create": ("admin",),
}


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "transfer",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("actor_id", uuid, nullable=False),
        sa.Column("engine", sa.String(16), nullable=False),
        sa.Column("source_endpoint_id", uuid, nullable=False),
        sa.Column("target_endpoint_id", uuid, nullable=False),
        sa.Column("source_environment_id", uuid, nullable=False),
        sa.Column("target_environment_id", uuid, nullable=False),
        sa.Column("source_database", sa.String(128)),
        sa.Column("target_database", sa.String(128)),
        sa.Column("content", sa.String(8), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        sa.Column("plan_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("run_id", uuid),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("tables_total", sa.Integer(), nullable=False),
        sa.Column("tables_done", sa.Integer(), nullable=False),
        sa.Column("rows_copied", sa.BigInteger(), nullable=False),
        sa.Column("current_table", sa.String(300)),
        sa.Column("checkpoint", postgresql.JSONB(), nullable=False),
        sa.Column("report", postgresql.JSONB()),
        sa.Column("validation", sa.String(16)),
        sa.Column("error", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name=op.f("ck_transfer_state"),
        ),
        sa.CheckConstraint(
            "content IN ('schema', 'data', 'both')", name=op.f("ck_transfer_content")
        ),
    )
    op.create_index("ix_transfer_created", "transfer", ["created_at"])
    for col in ("actor_id", "source_endpoint_id", "target_endpoint_id", "state"):
        op.create_index(op.f(f"ix_transfer_{col}"), "transfer", [col])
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
    op.drop_table("transfer")
    for perm in _GRANTS:
        op.execute(sa.text("DELETE FROM role_permission WHERE permission = :p").bindparams(p=perm))
        op.execute(sa.text("DELETE FROM access_grant WHERE permission = :p").bindparams(p=perm))
