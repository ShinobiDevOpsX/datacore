"""SQL workspace writes (Phase 8b): history mode and permission.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {
    "sql.write": ("admin",),
}


def upgrade() -> None:
    op.add_column(
        "sql_query",
        sa.Column("mode", sa.String(8), nullable=False, server_default="read"),
    )
    op.create_check_constraint(op.f("ck_sql_query_mode"), "sql_query", "mode IN ('read', 'write')")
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
    op.drop_constraint(op.f("ck_sql_query_mode"), "sql_query", type_="check")
    op.drop_column("sql_query", "mode")
    for perm in _GRANTS:
        op.execute(sa.text("DELETE FROM role_permission WHERE permission = :p").bindparams(p=perm))
        op.execute(sa.text("DELETE FROM access_grant WHERE permission = :p").bindparams(p=perm))
