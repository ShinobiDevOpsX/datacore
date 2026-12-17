"""Saved retention policies and their runs (Phase 11b, D-086, D-088)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

POLICY_STATUSES = ("active", "paused", "archived")
RUN_STATES = ("running", "succeeded", "failed", "held", "refused", "nothing", "interrupted")


class RetentionPolicy(Base):
    """Archive or drop partitions older than `keep_days`, once a day. Runs act with the
    rights of `owner_id`, the employee who last created, edited or resumed the policy."""

    __tablename__ = "retention_policy"
    __table_args__ = (
        CheckConstraint("engine IN ('postgresql', 'clickhouse')", name="engine"),
        CheckConstraint("action IN ('archive', 'drop')", name="action"),
        CheckConstraint("status IN ('active', 'paused', 'archived')", name="status"),
        CheckConstraint("keep_days BETWEEN 1 AND 36500", name="keep_days"),
        CheckConstraint("max_partitions BETWEEN 1 AND 50", name="max_partitions"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("endpoint.id"), nullable=False, index=True
    )
    engine: Mapped[str] = mapped_column(String(16), nullable=False)
    database: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_name: Mapped[str | None] = mapped_column(String(128))
    table_name: Mapped[str] = mapped_column(String(256), nullable=False)
    keep_days: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(8), nullable=False)
    max_partitions: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    paused_reason: Mapped[str | None] = mapped_column(Text)
    owner_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("employee.id"), nullable=False
    )
    # Where the environment's policy needs approval (Phase 13c, D-099): the approved request
    # and the fingerprint of the definition it approved. Any edit clears both.
    approval_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    approved_sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RetentionPolicyRun(Base):
    __tablename__ = "retention_policy_run"
    __table_args__ = (
        CheckConstraint("trigger IN ('schedule', 'manual')", name="trigger"),
        CheckConstraint(
            "state IN ('running', 'succeeded', 'failed', 'held', 'refused', 'nothing',"
            " 'interrupted')",
            name="state",
        ),
        Index(
            "uq_retention_policy_run_active",
            "policy_id",
            unique=True,
            postgresql_where=text("state = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    policy_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("retention_policy.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    cutoff: Mapped[str | None] = mapped_column(String(10))
    planned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    results: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
