"""Schema migrations (Phase 10a): tracks, stages, migrations and permissions.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy at this revision.
_GRANTS = {
    "migration.read": ("editor", "admin"),
    "migration.write": ("editor", "admin"),
    "migration.run": ("admin",),
    "migration.manage": ("admin",),
}


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    now = sa.func.now()
    op.create_table(
        "migration_track",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("engine", sa.String(16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_by", uuid),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.CheckConstraint(
            "engine IN ('postgresql', 'clickhouse')", name=op.f("ck_migration_track_engine")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived')", name=op.f("ck_migration_track_status")
        ),
    )
    op.create_table(
        "migration_stage",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "track_id",
            uuid,
            sa.ForeignKey("migration_track.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("endpoint_id", uuid, sa.ForeignKey("endpoint.id"), nullable=False),
        sa.Column("database", sa.String(128), nullable=False),
        sa.UniqueConstraint("track_id", "position", name=op.f("uq_migration_stage_position")),
        sa.UniqueConstraint(
            "track_id", "endpoint_id", "database", name=op.f("uq_migration_stage_target")
        ),
    )
    op.create_index(op.f("ix_migration_stage_track_id"), "migration_stage", ["track_id"])
    op.create_index(op.f("ix_migration_stage_endpoint_id"), "migration_stage", ["endpoint_id"])
    op.create_table(
        "migration",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "track_id",
            uuid,
            sa.ForeignKey("migration_track.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("script", sa.Text(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("recovery_script", sa.Text(), nullable=False),
        sa.Column("recovery_notes", sa.Text(), nullable=False),
        sa.Column("depends_on", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("dry_runs", postgresql.JSONB(), nullable=False),
        sa.Column("created_by", uuid),
        sa.Column("updated_by", uuid),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.UniqueConstraint("track_id", "version", name=op.f("uq_migration_version")),
        sa.CheckConstraint("status IN ('draft', 'locked')", name=op.f("ck_migration_status")),
    )
    op.create_index(op.f("ix_migration_track_id"), "migration", ["track_id"])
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
    op.drop_table("migration")
    op.drop_table("migration_stage")
    op.drop_table("migration_track")
    for perm in _GRANTS:
        op.execute(sa.text("DELETE FROM role_permission WHERE permission = :p").bindparams(p=perm))
        op.execute(sa.text("DELETE FROM access_grant WHERE permission = :p").bindparams(p=perm))
