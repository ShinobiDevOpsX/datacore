"""Monitoring figures, service map and permissions (Phase 12a, D-090, D-091).

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {
    "monitoring.read": ("viewer", "editor", "admin"),
    "monitoring.manage": ("admin",),
}


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    now = sa.func.now()
    op.create_table(
        "endpoint_metric",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "endpoint_id", uuid, sa.ForeignKey("endpoint.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("figures", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.String(500)),
    )
    op.create_index(
        "ix_endpoint_metric_endpoint_time", "endpoint_metric", ["endpoint_id", "collected_at"]
    )
    op.create_table(
        "monitored_service",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("team", sa.String(100)),
        sa.Column("description", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.UniqueConstraint("name", name=op.f("uq_monitored_service_name")),
    )
    op.create_table(
        "monitored_service_link",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "service_id",
            uuid,
            sa.ForeignKey("monitored_service.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "endpoint_id", uuid, sa.ForeignKey("endpoint.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("access", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.UniqueConstraint("service_id", "endpoint_id", "kind", "name", name="uq_service_link"),
        sa.CheckConstraint(
            "kind IN ('endpoint', 'database', 'topic', 'consumer_group', 'redis_db')",
            name=op.f("ck_monitored_service_link_kind"),
        ),
        sa.CheckConstraint(
            "access IN ('read', 'write', 'read_write')",
            name=op.f("ck_monitored_service_link_access"),
        ),
    )
    op.create_index(
        op.f("ix_monitored_service_link_service_id"), "monitored_service_link", ["service_id"]
    )
    op.create_index(
        op.f("ix_monitored_service_link_endpoint_id"), "monitored_service_link", ["endpoint_id"]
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
    op.drop_table("monitored_service_link")
    op.drop_table("monitored_service")
    op.drop_table("endpoint_metric")
