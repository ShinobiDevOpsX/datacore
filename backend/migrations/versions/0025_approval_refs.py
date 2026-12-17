"""Approval references for transfers, migration runs and retention policies (Phase 13c, D-099).

Revision ID: 0025
Revises: 0024
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("transfer", sa.Column("approval_id", UUID, nullable=True))
    op.add_column("migration_run", sa.Column("approval_id", UUID, nullable=True))
    # The approved definition's fingerprint; scheduled runs check it is unchanged.
    op.add_column("retention_policy", sa.Column("approval_id", UUID, nullable=True))
    op.add_column("retention_policy", sa.Column("approved_sha256", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("retention_policy", "approved_sha256")
    op.drop_column("retention_policy", "approval_id")
    op.drop_column("migration_run", "approval_id")
    op.drop_column("transfer", "approval_id")
