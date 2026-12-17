"""Approval requests, decisions and policies (Phase 13a, D-095).

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GRANTS = {"approval.decide": ("admin",), "approval.policy.manage": ("admin",)}


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    ts = sa.DateTime(timezone=True)
    op.create_table(
        "approval_policy",
        sa.Column(
            "environment_id",
            uuid,
            sa.ForeignKey("environment.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("kind", sa.String(64), primary_key=True),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("updated_by", uuid),
        sa.Column("updated_at", ts, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "mode IN ('none', 'single', 'dual')", name=op.f("ck_approval_policy_mode")
        ),
    )
    op.create_table(
        "approval_request",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("environment_id", uuid, sa.ForeignKey("environment.id"), nullable=False),
        sa.Column("endpoint_id", uuid, sa.ForeignKey("endpoint.id", ondelete="SET NULL")),
        sa.Column("target", sa.String(300), nullable=False),
        sa.Column("summary", sa.String(500), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        sa.Column("plan_sha256", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requested_by", uuid, sa.ForeignKey("employee.id"), nullable=False),
        sa.Column("requested_at", ts, nullable=False),
        sa.Column("required", sa.SmallInteger(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("expires_at", ts, nullable=False),
        sa.Column("closed_at", ts),
        sa.Column("used_at", ts),
        sa.Column("used_job_id", uuid),
        sa.CheckConstraint(
            "state IN ('pending', 'approved', 'rejected', 'cancelled', 'expired', 'used')",
            name=op.f("ck_approval_request_state"),
        ),
        sa.CheckConstraint("required IN (1, 2)", name=op.f("ck_approval_request_required")),
        sa.CheckConstraint(
            "char_length(plan_sha256) = 64", name=op.f("ck_approval_request_plan_sha256_len")
        ),
    )
    op.create_index(
        "ix_approval_request_state_env", "approval_request", ["state", "environment_id"]
    )
    op.create_index(op.f("ix_approval_request_requested_by"), "approval_request", ["requested_by"])
    op.create_table(
        "approval_decision",
        sa.Column("id", uuid, primary_key=True),
        sa.Column(
            "request_id",
            uuid,
            sa.ForeignKey("approval_request.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("approver_id", uuid, sa.ForeignKey("employee.id"), nullable=False),
        sa.Column("decision", sa.String(8), nullable=False),
        sa.Column("comment", sa.String(1000), nullable=False),
        sa.Column("decided_at", ts, nullable=False),
        sa.CheckConstraint(
            "decision IN ('approve', 'reject')", name=op.f("ck_approval_decision_decision")
        ),
        sa.UniqueConstraint(
            "request_id", "approver_id", name="uq_approval_decision_one_per_approver"
        ),
    )
    op.create_index(op.f("ix_approval_decision_request_id"), "approval_decision", ["request_id"])
    for perm, roles in _GRANTS.items():
        for key in roles:
            op.execute(
                sa.text(
                    "INSERT INTO role_permission (role_id, permission) "
                    "SELECT id, :perm FROM role WHERE key = :key ON CONFLICT DO NOTHING"
                ).bindparams(perm=perm, key=key)
            )


def downgrade() -> None:
    for perm in _GRANTS:
        op.execute(sa.text("DELETE FROM role_permission WHERE permission = :p").bindparams(p=perm))
        op.execute(sa.text("DELETE FROM access_grant WHERE permission = :p").bindparams(p=perm))
    op.drop_table("approval_decision")
    op.drop_table("approval_request")
    op.drop_table("approval_policy")
