"""Monitoring figures and the service-to-database map (Phase 12a, D-090, D-091)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

LINK_KINDS = ("endpoint", "database", "topic", "consumer_group", "redis_db")
LINK_ACCESS = ("read", "write", "read_write")


class EndpointMetric(Base):
    """A few figures read by the scheduled health check; kept 48 hours (D-091)."""

    __tablename__ = "endpoint_metric"
    __table_args__ = (Index("ix_endpoint_metric_endpoint_time", "endpoint_id", "collected_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("endpoint.id", ondelete="CASCADE"), nullable=False
    )
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    figures: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(String(500))


class Service(Base):
    """An application or job that uses databases, recorded by an admin."""

    __tablename__ = "monitored_service"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    team: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ServiceLink(Base):
    """One thing a service uses: a whole endpoint, or a database, topic, consumer group or
    Redis database on it. `name` is empty for a whole endpoint."""

    __tablename__ = "monitored_service_link"
    __table_args__ = (
        UniqueConstraint("service_id", "endpoint_id", "kind", "name", name="uq_service_link"),
        CheckConstraint(f"kind IN {LINK_KINDS!r}", name="kind"),
        CheckConstraint(f"access IN {LINK_ACCESS!r}", name="access"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    service_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("monitored_service.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("endpoint.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    access: Mapped[str] = mapped_column(String(16), nullable=False, default="read_write")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MonitoringTarget(Base):
    """Which Prometheus host (and optionally container) an endpoint runs on (D-093)."""

    __tablename__ = "monitoring_target"

    endpoint_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("endpoint.id", ondelete="CASCADE"), primary_key=True
    )
    host: Mapped[str] = mapped_column(String(128), nullable=False)
    container: Mapped[str | None] = mapped_column(String(128))
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


GRAFANA_SLOTS = ("postgresql", "clickhouse", "redis", "kafka", "containers")


class GrafanaPanel(Base):
    """One Grafana panel shown on the Overview for an environment (Phase 21, D-149).

    Only the parts of the panel link that name the panel are kept; the browser builds the
    embed address from them and the configured Grafana address, so nothing else from the
    pasted link reaches the page."""

    __tablename__ = "grafana_panel"
    __table_args__ = (
        CheckConstraint(
            "slot IN ('postgresql','clickhouse','redis','kafka','containers')", name="slot"
        ),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    environment_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("environment.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slot: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    dashboard_uid: Mapped[str] = mapped_column(String(64), nullable=False)
    dashboard_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    panel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    org_id: Mapped[int | None] = mapped_column(BigInteger)
    variables: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    position: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
