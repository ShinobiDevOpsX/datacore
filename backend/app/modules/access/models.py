from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Role(Base):
    """A named bundle of permissions. Built-in roles are seeded by migration."""

    __tablename__ = "role"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    built_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Anyone holding this role must use MFA, even if the global policy doesn't require it.
    mfa_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Custom roles only (16b): archived roles can't be granted any more; existing grants keep
    # working until revoked.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RolePermission(Base):
    __tablename__ = "role_permission"

    role_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("role.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(128), primary_key=True)


class AccessGrant(Base):
    """Grants a role or a single permission to an employee at a scope (SEC §3).

    `scope_path` is the canonical ScopePath encoding (see access.service.encode_scope),
    always built server-side from looked-up IDs."""

    __tablename__ = "access_grant"
    __table_args__ = (
        CheckConstraint("(role_id IS NULL) <> (permission IS NULL)", name="role_xor_permission"),
        CheckConstraint("effect IN ('allow', 'deny')", name="effect"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    employee_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("employee.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("role.id", ondelete="RESTRICT")
    )
    permission: Mapped[str | None] = mapped_column(String(128))
    effect: Mapped[str] = mapped_column(String(8), nullable=False, default="allow")
    scope_path: Mapped[str] = mapped_column(String(512), nullable=False)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
