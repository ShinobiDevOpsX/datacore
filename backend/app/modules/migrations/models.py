"""Schema migrations (Phase 10, D-082).

A track is an ordered list of stages (endpoint + database, one engine) a migration is
promoted through, lowest environment first. A migration belongs to a track: a version, the
SQL script and its SHA-256 checksum, an optional recovery script and notes, and the
earlier versions it depends on. Drafts can be edited; a migration that has run anywhere
(Phase 10b) is locked. Dry-run results are kept per stage, bound to the checksum they
checked."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class MigrationTrack(Base):
    __tablename__ = "migration_track"
    __table_args__ = (
        CheckConstraint("engine IN ('postgresql', 'clickhouse')", name="engine"),
        CheckConstraint("status IN ('active', 'archived')", name="status"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    engine: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MigrationStage(Base):
    __tablename__ = "migration_stage"
    __table_args__ = (
        UniqueConstraint("track_id", "position", name="uq_migration_stage_position"),
        UniqueConstraint("track_id", "endpoint_id", "database", name="uq_migration_stage_target"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    track_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("migration_track.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("endpoint.id"), nullable=False, index=True
    )
    database: Mapped[str] = mapped_column(String(128), nullable=False)


class Migration(Base):
    __tablename__ = "migration"
    __table_args__ = (
        UniqueConstraint("track_id", "version", name="uq_migration_version"),
        CheckConstraint("status IN ('draft', 'locked')", name="status"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    track_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("migration_track.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    script: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    recovery_script: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recovery_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    depends_on: Mapped[list[int]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    # stage id -> {checksum, ok, at, actor_id, statements: [...], error}
    dry_runs: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


RUN_STATES = ("queued", "running", "succeeded", "failed", "cancelled", "interrupted")
ACTIVE_STATES = ("queued", "running")


class MigrationRun(Base):
    """One execution of a migration's script (`apply`) or recovery script (`recovery`) on
    one stage (Phase 10b, D-084). `changed` says what the run left in the database: none,
    partial, all or unknown (worker lost mid-run). One active run per stage at a time."""

    __tablename__ = "migration_run"
    __table_args__ = (
        CheckConstraint("kind IN ('apply', 'recovery')", name="kind"),
        CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted')",
            name="state",
        ),
        CheckConstraint(
            "changed IS NULL OR changed IN ('none', 'partial', 'all', 'unknown')", name="changed"
        ),
        Index(
            "uq_migration_run_active_stage",
            "stage_id",
            unique=True,
            postgresql_where=text("state IN ('queued', 'running')"),
        ),
        Index("ix_migration_run_migration_stage", "migration_id", "stage_id"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    migration_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("migration.id"), nullable=False
    )
    stage_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("migration_stage.id"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    transactional: Mapped[bool] = mapped_column(Boolean, nullable=False)
    changed: Mapped[str | None] = mapped_column(String(16))
    # [{index, status: passed|failed|not run, ms, error}]
    results: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    approval_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))  # Phase 13c
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
