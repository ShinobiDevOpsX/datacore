"""Environments, clusters, endpoints; environment permissions (Phase 3a).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)

# Frozen copy at this revision.
_NEW = {
    "admin": ["environment.read", "environment.manage", "connection.read", "connection.manage"],
    "editor": ["environment.read", "connection.read"],
    "viewer": ["environment.read", "connection.read"],
}
# New installs start with no environments: the first admin creates their own (D-135).
# Databases created before that keep the four records this list used to seed (Staging,
# UAT, Production, Data Production) as ordinary data that can be edited or deleted.
_INITIAL: list[tuple[str, str, bool, int]] = []


def _ts() -> list[sa.Column[sa.DateTime]]:
    return [
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _status(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        "status IN ('active', 'disabled', 'archived')", name=op.f(f"ck_{table}_status")
    )


def upgrade() -> None:
    env = op.create_table(
        "environment",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("slug", sa.String(63), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("is_production", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        *_ts(),
        _status("environment"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_environment")),
        sa.UniqueConstraint("slug", name=op.f("uq_environment_slug")),
    )
    op.create_index("uq_environment_name_ci", "environment", [sa.text("lower(name)")], unique=True)
    op.create_table(
        "cluster",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("environment_id", _UUID, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("engine", sa.String(16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        *_ts(),
        _status("cluster"),
        sa.CheckConstraint(
            "engine IN ('postgresql', 'clickhouse', 'redis', 'kafka', 'redpanda')",
            name=op.f("ck_cluster_engine"),
        ),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environment.id"],
            name=op.f("fk_cluster_environment_id_environment"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cluster")),
        sa.UniqueConstraint("environment_id", "name", name=op.f("uq_cluster_environment_id")),
    )
    op.create_index(op.f("ix_cluster_environment_id"), "cluster", ["environment_id"])
    op.create_table(
        "endpoint",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("cluster_id", _UUID, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("tls_mode", sa.String(16), nullable=False),
        sa.Column("database", sa.String(128), nullable=True),
        sa.Column("username", sa.String(128), nullable=True),
        sa.Column("secret_ref", postgresql.JSONB(), nullable=True),
        sa.Column("admin_port", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("engine_version", sa.String(128), nullable=True),
        sa.Column("health_status", sa.String(16), nullable=False),
        sa.Column("health_detail", sa.String(500), nullable=True),
        sa.Column("health_checked_at", sa.DateTime(timezone=True), nullable=True),
        *_ts(),
        _status("endpoint"),
        sa.CheckConstraint("role IN ('primary', 'replica')", name=op.f("ck_endpoint_role")),
        sa.CheckConstraint(
            "tls_mode IN ('disable', 'require', 'verify-full')", name=op.f("ck_endpoint_tls_mode")
        ),
        sa.CheckConstraint(
            "health_status IN ('unknown', 'healthy', 'unhealthy')",
            name=op.f("ck_endpoint_health_status"),
        ),
        sa.CheckConstraint("port BETWEEN 1 AND 65535", name=op.f("ck_endpoint_port")),
        sa.CheckConstraint(
            "admin_port IS NULL OR admin_port BETWEEN 1 AND 65535",
            name=op.f("ck_endpoint_admin_port"),
        ),
        sa.ForeignKeyConstraint(
            ["cluster_id"],
            ["cluster.id"],
            name=op.f("fk_endpoint_cluster_id_cluster"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_endpoint")),
        sa.UniqueConstraint("cluster_id", "name", name=op.f("uq_endpoint_cluster_id")),
    )
    op.create_index(op.f("ix_endpoint_cluster_id"), "endpoint", ["cluster_id"])

    if _INITIAL:
        op.bulk_insert(
            env,
            [
                {
                    "id": uuid.uuid4(),
                    "name": name,
                    "slug": slug,
                    "description": "",
                    "is_production": prod,
                    "status": "active",
                    "sort_order": order,
                }
                for name, slug, prod, order in _INITIAL
            ],
        )
    conn = op.get_bind()
    for key, perms in _NEW.items():
        for perm in perms:
            conn.execute(
                sa.text(
                    "INSERT INTO role_permission (role_id, permission) "
                    "SELECT id, :perm FROM role WHERE key = :key ON CONFLICT DO NOTHING"
                ),
                {"perm": perm, "key": key},
            )


def downgrade() -> None:
    perms = sorted({p for ps in _NEW.values() for p in ps})
    op.execute(
        sa.text("DELETE FROM role_permission WHERE permission = ANY(:p)").bindparams(p=perms)
    )
    op.execute(sa.text("DELETE FROM access_grant WHERE scope_path LIKE '0:default/%'"))
    op.drop_table("endpoint")
    op.drop_table("cluster")
    op.drop_index("uq_environment_name_ci", table_name="environment")
    op.drop_table("environment")
