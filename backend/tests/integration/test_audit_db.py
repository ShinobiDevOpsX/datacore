"""Runs against a real, disposable PostgreSQL 17 (TEST_DATABASE_URL), migrated to head."""

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.modules.access.authz import Actor
from app.modules.audit.service import (
    GENESIS_HASH,
    AuditInput,
    compute_hash,
    record_event,
    verify_chain,
)

pytestmark = pytest.mark.integration

URL = os.environ.get("TEST_DATABASE_URL")
if not URL:
    pytest.skip("TEST_DATABASE_URL not set", allow_module_level=True)

ACTOR = Actor(id=uuid4(), kind="employee")


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine(URL)  # type: ignore[arg-type]
    with Session(engine) as s:
        yield s
        s.rollback()
    engine.dispose()


def test_tables_exist_after_migration(session: Session) -> None:
    rev = session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert rev == "0026"
    assert session.execute(text("SELECT to_regclass('setup_code')")).scalar_one() is not None


def test_events_are_hash_chained_and_redacted(session: Session) -> None:
    a = record_event(session, AuditInput(ACTOR, "test.first", "success"))
    b = record_event(
        session,
        AuditInput(ACTOR, "test.second", "success", after={"name": "x", "password": "p@ss"}),
    )
    assert b.prev_hash == a.hash
    assert b.after == {"name": "x", "password": "[REDACTED]"}
    session.commit()
    assert verify_chain(session) is None


def test_update_and_delete_are_blocked(session: Session) -> None:
    record_event(session, AuditInput(ACTOR, "test.immutable", "success"))
    session.commit()
    for stmt in (
        "UPDATE audit_event SET action = 'tampered'",
        "DELETE FROM audit_event",
        "TRUNCATE audit_event",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(text(stmt))
        session.rollback()


def test_verify_detects_tampering_in_memory() -> None:
    fields = {"action": "x"}
    good = compute_hash(GENESIS_HASH, fields)
    assert compute_hash(GENESIS_HASH, {"action": "y"}) != good


def test_job_state_constraint(session: Session) -> None:
    with pytest.raises(DBAPIError):
        session.execute(
            text(
                "INSERT INTO job (id, type, state, actor_kind, payload, progress, attempts,"
                " cancel_requested) VALUES (:id, 't', 'bogus', 'system', '{}', 0, 0, false)"
            ),
            {"id": uuid4()},
        )
    session.rollback()
