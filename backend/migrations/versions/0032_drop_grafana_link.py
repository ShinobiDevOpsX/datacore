"""Remove Grafana from DataCore (owner's decision, D-148): drop the Grafana links table.

Past link changes stay in the audit trail (monitoring.grafana.add / .remove).

Revision ID: 0032
Revises: 0031
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("grafana_link")


def downgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "grafana_link",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("environment_id", uuid, sa.ForeignKey("environment.id", ondelete="CASCADE")),
        sa.Column("endpoint_id", uuid, sa.ForeignKey("endpoint.id", ondelete="CASCADE")),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "(environment_id IS NULL) <> (endpoint_id IS NULL)",
            name=op.f("ck_grafana_link_one_target"),
        ),
    )
    op.create_index(op.f("ix_grafana_link_environment_id"), "grafana_link", ["environment_id"])
    op.create_index(op.f("ix_grafana_link_endpoint_id"), "grafana_link", ["endpoint_id"])
