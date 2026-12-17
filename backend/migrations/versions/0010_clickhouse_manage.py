"""ClickHouse change permissions (Phase 5b).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {
    "clickhouse.query.cancel": ("editor", "admin"),
    "clickhouse.access.manage": ("admin",),
    "clickhouse.ttl.manage": ("admin",),
}


def upgrade() -> None:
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
