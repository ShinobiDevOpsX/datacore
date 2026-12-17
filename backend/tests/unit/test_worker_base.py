from typing import Any, ClassVar
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.access.authz import Actor, Grant, PermissionDenied, ScopeLevel, ScopePath
from app.workers.base import DataCoreTask, JobPayload
from app.workers.tasks import PingTask

ORG = ScopePath(((ScopeLevel.ORGANIZATION, "org1"),))


def payload(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "job_id": str(uuid4()),
        "actor_id": str(uuid4()),
        "actor_kind": "employee",
    }
    base.update(kw)
    return base


class GuardedTask(DataCoreTask):
    name = "test.guarded"
    required_permission: ClassVar[str | None] = "environment.read"
    grants: ClassVar[list[Grant]] = []

    def scope_for(self, payload: JobPayload) -> ScopePath:
        return ORG

    def load_grants(self, actor: Actor) -> list[Grant]:
        return list(self.grants)

    def execute(self, payload: JobPayload) -> Any:
        return "ran"


def test_guarded_task_denied_without_grant() -> None:
    GuardedTask.grants = []
    with pytest.raises(PermissionDenied):
        GuardedTask().run(payload())


def test_guarded_task_runs_with_grant() -> None:
    GuardedTask.grants = [Grant("environment.read", ORG)]
    assert GuardedTask().run(payload()) == "ran"


def test_revoked_grant_blocks_already_queued_job() -> None:
    queued = payload()
    GuardedTask.grants = [Grant("environment.read", ORG)]
    GuardedTask.grants = []  # revoked after enqueue
    with pytest.raises(PermissionDenied):
        GuardedTask().run(queued)


def test_payload_rejects_secrets_and_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        GuardedTask().run(payload(password="x"))
    with pytest.raises(ValidationError):
        GuardedTask().run(payload(connection_string="postgresql://..."))
    with pytest.raises(ValidationError):
        GuardedTask().run(payload(unexpected=1))


def test_system_task_requires_system_actor() -> None:
    with pytest.raises(PermissionError):
        PingTask().run(payload())
    out = PingTask().run(payload(actor_kind="system", actor_id=None))
    assert "pong" in out


def test_unknown_actor_kind_treated_as_anonymous() -> None:
    GuardedTask.grants = [Grant("environment.read", ORG)]
    with pytest.raises(PermissionDenied):
        GuardedTask().run(payload(actor_kind="admin"))
