"""Migration runs (Phase 10b, D-084).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "migration_run",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("migration_id", uuid, sa.ForeignKey("migration.id"), nullable=False),
        sa.Column("stage_id", uuid, sa.ForeignKey("migration_stage.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("transactional", sa.Boolean(), nullable=False),
        sa.Column("changed", sa.String(16)),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("actor_id", uuid),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("kind IN ('apply', 'recovery')", name=op.f("ck_migration_run_kind")),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted')",
            name=op.f("ck_migration_run_state"),
        ),
        sa.CheckConstraint(
            "changed IS NULL OR changed IN ('none', 'partial', 'all', 'unknown')",
            name=op.f("ck_migration_run_changed"),
        ),
    )
    op.create_index(op.f("ix_migration_run_stage_id"), "migration_run", ["stage_id"])
    op.create_index(
        "ix_migration_run_migration_stage", "migration_run", ["migration_id", "stage_id"]
    )
    op.create_index(
        "uq_migration_run_active_stage",
        "migration_run",
        ["stage_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_table("migration_run")
