"""Prometheus mapping and Grafana links (Phase 12b, D-093).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    now = sa.func.now()
    op.create_table(
        "monitoring_target",
        sa.Column(
            "endpoint_id",
            uuid,
            sa.ForeignKey("endpoint.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("host", sa.String(128), nullable=False),
        sa.Column("container", sa.String(128)),
        sa.Column("updated_by", uuid),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
    )
    op.create_table(
        "grafana_link",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("environment_id", uuid, sa.ForeignKey("environment.id", ondelete="CASCADE")),
        sa.Column("endpoint_id", uuid, sa.ForeignKey("endpoint.id", ondelete="CASCADE")),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.CheckConstraint(
            "(environment_id IS NULL) <> (endpoint_id IS NULL)",
            name=op.f("ck_grafana_link_one_target"),
        ),
    )
    op.create_index(op.f("ix_grafana_link_environment_id"), "grafana_link", ["environment_id"])
    op.create_index(op.f("ix_grafana_link_endpoint_id"), "grafana_link", ["endpoint_id"])


def downgrade() -> None:
    op.drop_table("grafana_link")
    op.drop_table("monitoring_target")
