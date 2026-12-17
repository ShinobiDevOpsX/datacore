"""Retention policies and runs (Phase 11b, D-088).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    now = sa.func.now()
    op.create_table(
        "retention_policy",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("endpoint_id", uuid, sa.ForeignKey("endpoint.id"), nullable=False),
        sa.Column("engine", sa.String(16), nullable=False),
        sa.Column("database", sa.String(128), nullable=False),
        sa.Column("schema_name", sa.String(128)),
        sa.Column("table_name", sa.String(256), nullable=False),
        sa.Column("keep_days", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("max_partitions", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("paused_reason", sa.Text()),
        sa.Column("owner_id", uuid, sa.ForeignKey("employee.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "engine IN ('postgresql', 'clickhouse')", name=op.f("ck_retention_policy_engine")
        ),
        sa.CheckConstraint(
            "action IN ('archive', 'drop')", name=op.f("ck_retention_policy_action")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'archived')", name=op.f("ck_retention_policy_status")
        ),
        sa.CheckConstraint(
            "keep_days BETWEEN 1 AND 36500", name=op.f("ck_retention_policy_keep_days")
        ),
        sa.CheckConstraint(
            "max_partitions BETWEEN 1 AND 50", name=op.f("ck_retention_policy_max_partitions")
        ),
    )
    op.create_index(op.f("ix_retention_policy_endpoint_id"), "retention_policy", ["endpoint_id"])
    op.create_table(
        "retention_policy_run",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "policy_id",
            uuid,
            sa.ForeignKey("retention_policy.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("actor_id", uuid),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("cutoff", sa.String(10)),
        sa.Column("planned", sa.Integer(), nullable=False),
        sa.Column("done", sa.Integer(), nullable=False),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "trigger IN ('schedule', 'manual')", name=op.f("ck_retention_policy_run_trigger")
        ),
        sa.CheckConstraint(
            "state IN ('running', 'succeeded', 'failed', 'held', 'refused', 'nothing',"
            " 'interrupted')",
            name=op.f("ck_retention_policy_run_state"),
        ),
    )
    op.create_index(
        op.f("ix_retention_policy_run_policy_id"), "retention_policy_run", ["policy_id"]
    )
    op.create_index(
        "uq_retention_policy_run_active",
        "retention_policy_run",
        ["policy_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )


def downgrade() -> None:
    op.drop_table("retention_policy_run")
    op.drop_table("retention_policy")
