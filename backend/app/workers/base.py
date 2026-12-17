"""Base for every DataCore task (SEC §8).

Each run:
1. validates the payload (IDs only; secret-looking keys are rejected),
2. binds actor, request and job IDs to the log context,
3. revalidates the actor's permission at execution time, so a queued job can't
   outlive a revoked grant.
Subclasses implement `execute()`."""

from __future__ import annotations

import logging
from typing import Any, ClassVar
from uuid import UUID

from celery import Task
from pydantic import BaseModel, ConfigDict, model_validator

from app.core.logging import SENSITIVE_KEYS, actor_id_var, job_id_var, request_id_var
from app.modules.access.authz import Actor, Grant, ScopePath, authorize

log = logging.getLogger("datacore.worker")


class JobPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: UUID
    actor_id: UUID | None
    actor_kind: str
    request_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_secrets(cls, data: Any) -> Any:
        if isinstance(data, dict):
            bad = [k for k in data if isinstance(k, str) and SENSITIVE_KEYS.search(k)]
            if bad:
                raise ValueError("job payloads must not carry secrets")
        return data

    def actor(self) -> Actor:
        kind = self.actor_kind if self.actor_kind in ("employee", "system") else "anonymous"
        return Actor(id=self.actor_id, kind=kind)  # type: ignore[arg-type]


class DataCoreTask(Task):  # type: ignore[type-arg]
    abstract = True
    payload_model: ClassVar[type[JobPayload]] = JobPayload
    # None means a system-internal task that only a system actor may run.
    required_permission: ClassVar[str | None] = None

    def scope_for(self, payload: JobPayload) -> ScopePath:
        raise NotImplementedError

    def load_grants(self, actor: Actor) -> list[Grant]:
        """Fresh from the metadata DB at execution time (SEC §8): a grant revoked after the
        job was queued is no longer honoured. Disabled employees get nothing."""
        if actor.kind != "employee" or actor.id is None:
            return []
        from app.core.db import sync_sessions
        from app.modules.access.service import load_grants_sync
        from app.modules.employees.models import Employee

        with sync_sessions()() as session:
            emp = session.get(Employee, actor.id)
            if emp is None or emp.status != "active":
                return []
            return load_grants_sync(session, actor.id)

    def revalidate(self, payload: JobPayload) -> None:
        actor = payload.actor()
        if self.required_permission is None:
            if actor.kind != "system":
                raise PermissionError("system task requires a system actor")
            return
        authorize(actor, self.required_permission, self.scope_for(payload), self.load_grants(actor))

    def execute(self, payload: JobPayload) -> Any:
        raise NotImplementedError

    def run(self, *args: Any, **kwargs: Any) -> Any:
        raw = args[0] if args else kwargs
        payload = self.payload_model.model_validate(raw)
        tokens = (
            request_id_var.set(payload.request_id),
            actor_id_var.set(str(payload.actor_id) if payload.actor_id else None),
            job_id_var.set(str(payload.job_id)),
        )
        try:
            self.revalidate(payload)
            log.info("task_started", extra={"task": self.name})
            return self.execute(payload)
        finally:
            request_id_var.reset(tokens[0])
            actor_id_var.reset(tokens[1])
            job_id_var.reset(tokens[2])
