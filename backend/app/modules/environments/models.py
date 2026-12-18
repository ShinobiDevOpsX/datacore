"""Environment hierarchy (SPEC §4): Organization → Environment → Cluster → Endpoint.

Environments are data, never an enum. Production protection keys off `is_production`,
never names. Endpoints store a *reference* to a secret, never a secret value."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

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

STATUSES = ("active", "disabled", "archived")
ENGINES = ("postgresql", "clickhouse", "redis", "kafka", "redpanda")
ENDPOINT_ROLES = ("primary", "replica")
TLS_MODES = ("disable", "require", "verify-full")
HEALTH = ("unknown", "healthy", "unhealthy")
SASL_MECHANISMS = ("PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Environment(Base):
    __tablename__ = "environment"
    __table_args__ = (
        CheckConstraint(_in("status", STATUSES), name="status"),
        Index("uq_environment_name_ci", func.lower("name"), unique=True),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(63), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_production: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    # Where this environment's endpoint secrets live: {project, environment, path}. Endpoint
    # secret references must sit inside it, so editing one environment's endpoint can't
    # borrow another environment's credentials (KI-139). Set at organization level only.
    secret_scope: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Cluster(Base):
    __tablename__ = "cluster"
    __table_args__ = (
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint(_in("engine", ENGINES), name="engine"),
        UniqueConstraint("environment_id", "name"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    environment_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("environment.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    engine: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Endpoint(Base):
    """One instance of a cluster's engine. `secret_ref` = {project, environment, path, key}
    in the configured secret provider; the value is fetched only by workers at use time."""

    __tablename__ = "endpoint"
    __table_args__ = (
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint(_in("role", ENDPOINT_ROLES), name="role"),
        CheckConstraint(_in("tls_mode", TLS_MODES), name="tls_mode"),
        CheckConstraint(_in("health_status", HEALTH), name="health_status"),
        CheckConstraint("port BETWEEN 1 AND 65535", name="port"),
        CheckConstraint("admin_port IS NULL OR admin_port BETWEEN 1 AND 65535", name="admin_port"),
        CheckConstraint(
            "(manage_username IS NULL) = (manage_secret_ref IS NULL)", name="manage_login_pair"
        ),
        CheckConstraint(
            "sasl_mechanism IS NULL OR " + _in("sasl_mechanism", SASL_MECHANISMS),
            name="sasl_mechanism",
        ),
        UniqueConstraint("cluster_id", "name"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    cluster_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("cluster.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    host: Mapped[str] = mapped_column(String(253), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="primary")
    tls_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="disable")
    database: Mapped[str | None] = mapped_column(String(128))
    username: Mapped[str | None] = mapped_column(String(128))
    secret_ref: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Optional management login (PostgreSQL, Phase 4b): used only for changes such as
    # creating users and grants. Endpoints without one stay read-only (D-053).
    manage_username: Mapped[str | None] = mapped_column(String(128))
    # none_as_null: Python None must be SQL NULL for the pairing check, not JSON null.
    manage_secret_ref: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # Kafka/Redpanda clusters without SASL have no logins to separate: an Admin may allow
    # changes explicitly instead of a management login (D-067). Always false elsewhere.
    changes_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Redpanda Admin API port on the same host (version and cluster health).
    admin_port: Mapped[int | None] = mapped_column(Integer)
    # Kafka/Redpanda superusers an Admin lists (Kafka hides super.users; D-143). None = unset.
    superusers: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    # Kafka/Redpanda SASL mechanism, used when a username is set.
    sasl_mechanism: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    # Filled in by connection tests and health checks (Phase 3b).
    engine_version: Mapped[str | None] = mapped_column(String(128))
    health_status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    health_detail: Mapped[str | None] = mapped_column(String(500))
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
