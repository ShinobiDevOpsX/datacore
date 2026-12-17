"""Approval requests bound to an exact operation plan, the decisions on them, and
per-environment policies (Phase 13a, D-095)."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

STATES = ("pending", "approved", "rejected", "cancelled", "expired", "used")
MODES = ("none", "single", "dual")
DECISIONS = ("approve", "reject")


class ApprovalPolicy(Base):
    """An environment's choice for one kind of operation. Without a row the default
    applies (approvals.kinds.default_mode)."""

    __tablename__ = "approval_policy"
    __table_args__ = (CheckConstraint(f"mode IN {MODES!r}", name="mode"),)

    environment_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("environment.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ApprovalRequest(Base):
    __tablename__ = "approval_request"
    __table_args__ = (
        CheckConstraint(f"state IN {STATES!r}", name="state"),
        CheckConstraint("required IN (1, 2)", name="required"),
        CheckConstraint("char_length(plan_sha256) = 64", name="plan_sha256_len"),
        Index("ix_approval_request_state_env", "state", "environment_id"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    # None for organization-wide requests (the two-factor switch, 16c).
    environment_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("environment.id"), nullable=True
    )
    endpoint_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("endpoint.id", ondelete="SET NULL")
    )
    target: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    plan_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    requested_by: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("employee.id"), nullable=False, index=True
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    required: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    # Pending: when it lapses unanswered. Approved: when the approval stops counting.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_job_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))


class ApprovalDecision(Base):
    __tablename__ = "approval_decision"
    __table_args__ = (
        CheckConstraint(f"decision IN {DECISIONS!r}", name="decision"),
        UniqueConstraint("request_id", "approver_id", name="uq_approval_decision_one_per_approver"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    request_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("approval_request.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    approver_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("employee.id"), nullable=False
    )
    decision: Mapped[str] = mapped_column(String(8), nullable=False)
    comment: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
