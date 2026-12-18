"""Kafka/Redpanda endpoints: the cluster's superusers, as an Admin lists them (D-143).

Apache Kafka doesn't report `super.users`, so DataCore can't tell which users are
superusers; Kafka user changes stay off until this is set (an empty list means none).

Revision ID: 0031
Revises: 0030
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "endpoint", sa.Column("superusers", postgresql.JSONB(none_as_null=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("endpoint", "superusers")
