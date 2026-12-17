"""MFA: TOTP, recovery codes, WebAuthn credentials, session MFA state (Phase 2b).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def _created() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _emp_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["employee_id"],
        ["employee.id"],
        name=op.f(f"fk_{table}_employee_id_employee"),
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.add_column(
        "auth_session",
        sa.Column("mfa_state", sa.String(16), server_default="complete", nullable=False),
    )
    op.add_column(
        "auth_session",
        sa.Column("mfa_failed_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("auth_session", sa.Column("webauthn_challenge", sa.Text(), nullable=True))
    op.add_column(
        "auth_session",
        sa.Column("webauthn_challenge_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_auth_session_mfa_state"),
        "auth_session",
        "mfa_state IN ('complete', 'verify', 'enroll', 'optional')",
    )

    op.create_table(
        "mfa_totp",
        sa.Column("employee_id", _UUID, nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_step", sa.Integer(), nullable=True),
        _created(),
        _emp_fk("mfa_totp"),
        sa.PrimaryKeyConstraint("employee_id", name=op.f("pk_mfa_totp")),
    )
    op.create_table(
        "mfa_recovery_code",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("employee_id", _UUID, nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
        _emp_fk("mfa_recovery_code"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mfa_recovery_code")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_mfa_recovery_code_code_hash")),
    )
    op.create_index(op.f("ix_mfa_recovery_code_employee_id"), "mfa_recovery_code", ["employee_id"])
    op.create_table(
        "webauthn_credential",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("employee_id", _UUID, nullable=False),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("transports", sa.String(128), nullable=True),
        _created(),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        _emp_fk("webauthn_credential"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webauthn_credential")),
        sa.UniqueConstraint("credential_id", name=op.f("uq_webauthn_credential_credential_id")),
    )
    op.create_index(
        op.f("ix_webauthn_credential_employee_id"), "webauthn_credential", ["employee_id"]
    )


def downgrade() -> None:
    op.drop_table("webauthn_credential")
    op.drop_table("mfa_recovery_code")
    op.drop_table("mfa_totp")
    op.drop_constraint(op.f("ck_auth_session_mfa_state"), "auth_session", type_="check")
    for col in (
        "webauthn_challenge_expires_at",
        "webauthn_challenge",
        "mfa_failed_count",
        "mfa_state",
    ):
        op.drop_column("auth_session", col)
