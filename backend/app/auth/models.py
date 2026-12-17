from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

# complete: fully signed in. verify: password ok, second factor pending.
# enroll: password ok, must enrol a second factor (policy). optional: no MFA enrolled and
# policy doesn't require it. Only complete/optional sessions reach protected routes.
MFA_STATES = ("complete", "verify", "enroll", "optional")


class AuthSession(Base):
    """Server-side session. Only the SHA-256 of the cookie token is stored, so a database
    read alone can't hijack a session."""

    __tablename__ = "auth_session"
    __table_args__ = (CheckConstraint(f"mfa_state IN {MFA_STATES!r}", name="mfa_state"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    employee_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("employee.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(64))
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(String(256))
    mfa_state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="complete", server_default="complete"
    )
    mfa_failed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Pending WebAuthn challenge (base64url) for this session; single use, short-lived.
    webauthn_challenge: Mapped[str | None] = mapped_column(Text)
    webauthn_challenge_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SetupCode(Base):
    """The one-time code for creating the first admin from the web (D-113). At most one row;
    only the SHA-256 of the code is stored. Issued by `app.cli setup-code` while no employee
    exists, and deleted when setup completes."""

    __tablename__ = "setup_code"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
