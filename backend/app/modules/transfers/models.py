"""Data transfers (Phase 9a, D-075/D-076). One row per transfer: the confirmed plan (and
its checksum, which an approval binds, Phase 13c), execution state, the per-table checkpoint
and the final report. Never row data."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

TRANSFER_STATES = ("queued", "running", "succeeded", "failed", "cancelled")


class Transfer(Base):
    __tablename__ = "transfer"
    __table_args__ = (
        CheckConstraint(f"state IN {TRANSFER_STATES!r}", name="state"),
        CheckConstraint("content IN ('schema', 'data', 'both')", name="content"),
        Index("ix_transfer_created", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    engine: Mapped[str] = mapped_column(String(16), nullable=False)
    source_endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), nullable=False, index=True
    )
    target_endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), nullable=False, index=True
    )
    source_environment_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    target_environment_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_database: Mapped[str | None] = mapped_column(String(128))
    target_database: Mapped[str | None] = mapped_column(String(128))
    content: Mapped[str] = mapped_column(String(8), nullable=False)
    plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    plan_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # The approved request this transfer used, where its policy needed one (Phase 13c).
    approval_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", index=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Each worker run takes the transfer with a fresh run_id; a run whose id no longer
    # matches stops (so a resumed transfer never has two workers).
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tables_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tables_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_copied: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    current_table: Mapped[str | None] = mapped_column(String(300))
    # {"<index>": {"status", "key": [...], "rows", "target_before", "created"}}
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    report: Mapped[list[Any] | None] = mapped_column(JSONB)
    validation: Mapped[str | None] = mapped_column(String(16))  # passed | differences
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
