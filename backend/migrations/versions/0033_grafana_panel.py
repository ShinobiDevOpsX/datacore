"""Grafana panels on the Overview (Phase 21, D-149): one row per panel, per environment and
slot (an engine, or containers).

Revision ID: 0033
Revises: 0032
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "grafana_panel",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "environment_id",
            uuid,
            sa.ForeignKey("environment.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slot", sa.String(16), nullable=False),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("dashboard_uid", sa.String(64), nullable=False),
        sa.Column("dashboard_slug", sa.String(128), nullable=False),
        sa.Column("panel_id", sa.BigInteger, nullable=False),
        sa.Column("org_id", sa.BigInteger),
        sa.Column("variables", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("position", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("created_by", uuid),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "slot IN ('postgresql','clickhouse','redis','kafka','containers')",
            name=op.f("ck_grafana_panel_slot"),
        ),
    )
    op.create_index(op.f("ix_grafana_panel_environment_id"), "grafana_panel", ["environment_id"])


def downgrade() -> None:
    op.drop_table("grafana_panel")
