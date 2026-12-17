"""Connectivity: SASL mechanism on endpoints, connection.test permission (Phase 3b).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLES = ("admin", "editor")  # frozen copy at this revision


def upgrade() -> None:
    op.add_column("endpoint", sa.Column("sasl_mechanism", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f("ck_endpoint_sasl_mechanism"),
        "endpoint",
        "sasl_mechanism IS NULL OR sasl_mechanism IN ('PLAIN', 'SCRAM-SHA-256', 'SCRAM-SHA-512')",
    )
    conn = op.get_bind()
    for key in _ROLES:
        conn.execute(
            sa.text(
                "INSERT INTO role_permission (role_id, permission) "
                "SELECT id, 'connection.test' FROM role WHERE key = :key ON CONFLICT DO NOTHING"
            ),
            {"key": key},
        )


def downgrade() -> None:
    op.execute("DELETE FROM role_permission WHERE permission = 'connection.test'")
    op.execute("DELETE FROM access_grant WHERE permission = 'connection.test'")
    op.drop_constraint(op.f("ck_endpoint_sasl_mechanism"), "endpoint", type_="check")
    op.drop_column("endpoint", "sasl_mechanism")
