"""SQL workspace query history (Phase 8a, D-071). Query text and outcome only, never
results. Rows older than `sql_history_days` are purged by a scheduled task."""

from datetime import datetime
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
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

QUERY_STATES = ("running", "succeeded", "failed", "cancelled")
MAX_QUERY_BYTES = 20 * 1024


class SqlQuery(Base):
    __tablename__ = "sql_query"
    __table_args__ = (
        CheckConstraint(f"state IN {QUERY_STATES!r}", name="state"),
        CheckConstraint("mode IN ('read', 'write')", name="mode"),
        Index("ix_sql_query_actor_started", "actor_id", "started_at"),
    )

    # The job ID: also the ClickHouse query_id and part of the PostgreSQL application_name,
    # which is how a cancel finds the query.
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    endpoint_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    environment_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    engine: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(
        String(8), nullable=False, default="read", server_default="read"
    )
    database: Mapped[str | None] = mapped_column(String(128))
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    query_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    row_count: Mapped[int | None] = mapped_column(BigInteger)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
