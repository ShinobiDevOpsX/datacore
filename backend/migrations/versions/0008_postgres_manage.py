"""PostgreSQL changes (Phase 4b): management login on endpoints, change permissions.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {
    "postgres.query.cancel": ("editor", "admin"),
    "postgres.role.manage": ("admin",),
    "postgres.privilege.manage": ("admin",),
}


def upgrade() -> None:
    op.add_column("endpoint", sa.Column("manage_username", sa.String(128)))
    op.add_column("endpoint", sa.Column("manage_secret_ref", postgresql.JSONB()))
    op.create_check_constraint(
        op.f("ck_endpoint_manage_login_pair"),
        "endpoint",
        "(manage_username IS NULL) = (manage_secret_ref IS NULL)",
    )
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
    op.drop_constraint(op.f("ck_endpoint_manage_login_pair"), "endpoint", type_="check")
    op.drop_column("endpoint", "manage_secret_ref")
    op.drop_column("endpoint", "manage_username")
