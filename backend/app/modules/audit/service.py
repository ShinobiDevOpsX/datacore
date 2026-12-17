"""Audit service: redacts, hash-chains and appends audit events (SEC §10).

Writers serialize on a transaction-scoped advisory lock so the chain stays linear.
The caller owns the transaction: the event commits or rolls back with the operation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.logging import redact, request_id_var
from app.modules.access.authz import Actor
from app.modules.audit.models import AuditEvent

GENESIS_HASH = "0" * 64
_CHAIN_LOCK_KEY = 0x0DA7AC0E  # arbitrary constant for pg_advisory_xact_lock

Outcome = Literal["success", "denied", "failure"]


@dataclass(frozen=True)
class AuditInput:
    actor: Actor
    action: str
    outcome: Outcome
    target: str | None = None
    environment_id: UUID | None = None
    job_id: UUID | None = None
    approval_ref: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    detail: dict[str, Any] | None = None
    request_id: str | None = field(default=None)


def _canonical(fields: dict[str, Any]) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str).encode()


def compute_hash(prev_hash: str, fields: dict[str, Any]) -> str:
    return hashlib.sha256(prev_hash.encode() + _canonical(fields)).hexdigest()


def _hashed_fields(row: AuditEvent) -> dict[str, Any]:
    return {
        "occurred_at": row.occurred_at.astimezone(UTC).isoformat(),
        "actor_id": str(row.actor_id) if row.actor_id else None,
        "actor_kind": row.actor_kind,
        "action": row.action,
        "target": row.target,
        "environment_id": str(row.environment_id) if row.environment_id else None,
        "request_id": row.request_id,
        "job_id": str(row.job_id) if row.job_id else None,
        "approval_ref": row.approval_ref,
        "outcome": row.outcome,
        "before": row.before,
        "after": row.after,
        "detail": row.detail,
    }


def _build(event: AuditInput, prev_hash: str) -> AuditEvent:
    row = AuditEvent(
        occurred_at=datetime.now(UTC),
        actor_id=event.actor.id,
        actor_kind=event.actor.kind,
        action=event.action,
        target=event.target,
        environment_id=event.environment_id,
        request_id=event.request_id or request_id_var.get(),
        job_id=event.job_id,
        approval_ref=event.approval_ref,
        outcome=event.outcome,
        before=redact(event.before) if event.before is not None else None,
        after=redact(event.after) if event.after is not None else None,
        detail=redact(event.detail) if event.detail is not None else None,
        prev_hash=prev_hash,
    )
    row.hash = compute_hash(prev_hash, _hashed_fields(row))
    return row


_LAST_HASH = select(AuditEvent.hash).order_by(AuditEvent.id.desc()).limit(1)
_LOCK = text("SELECT pg_advisory_xact_lock(:k)").bindparams(k=_CHAIN_LOCK_KEY)


def record_event(session: Session, event: AuditInput) -> AuditEvent:
    session.execute(_LOCK)
    prev = session.execute(_LAST_HASH).scalar_one_or_none() or GENESIS_HASH
    row = _build(event, prev)
    session.add(row)
    session.flush()
    return row


async def arecord_event(session: AsyncSession, event: AuditInput) -> AuditEvent:
    await session.execute(_LOCK)
    prev = (await session.execute(_LAST_HASH)).scalar_one_or_none() or GENESIS_HASH
    row = _build(event, prev)
    session.add(row)
    await session.flush()
    return row


def verify_chain(session: Session) -> int | None:
    """Returns the id of the first broken row, or None if the chain is intact."""
    prev = GENESIS_HASH
    for row in session.execute(
        select(AuditEvent).order_by(AuditEvent.id).execution_options(yield_per=1000)
    ).scalars():
        if row.prev_hash != prev or row.hash != compute_hash(prev, _hashed_fields(row)):
            return row.id
        prev = row.hash
    return None
