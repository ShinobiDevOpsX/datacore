"""Schema migration checks (Phase 10a, D-082), on the interactive queue with request/reply.

- `datacore.migration.dry_run`: re-checks `migration.run` on the stage's endpoint, refuses
  production (D-099: production is tested by a lower stage) and runs
  `app.adapters.migrations.dry_run`: PostgreSQL with the management login in an
  always-rolled-back transaction, ClickHouse `EXPLAIN AST` with the read-only login.
- `datacore.migration.schema`: re-checks `migration.read` and reads a schema snapshot with
  the read-only login (production included: it only reads catalog metadata).
- `datacore.migration.run` (Phase 10b, `migration` queue on the worker-transfer service):
  runs a queued migration run after re-checking permission and every rule."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import Field
from sqlalchemy import select

from app.workers.base import DataCoreTask, JobPayload
from app.workers.celery_app import celery_app
from app.workers.sql_tasks import _Replying

log = logging.getLogger(__name__)

ENGINES = ("postgresql", "clickhouse")
# Production stages are tested by applying on a lower stage first (D-099).
PRODUCTION = "Dry runs don't run on production: the migration is applied on a lower stage first."
NO_MANAGE_LOGIN = (
    "This endpoint has no management login, which a PostgreSQL dry run needs (it runs the"
    " script and rolls it back)."
)


class _StagePayload(JobPayload):
    endpoint_id: UUID
    database: str = Field(min_length=1, max_length=128)


class DryRunPayload(_StagePayload):
    script: str = Field(min_length=1, max_length=200_000)


def _load(session: Any, endpoint_id: UUID) -> Any:
    from app.adapters.base import ProbeError
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.environments.service import effective_status

    loaded = load_endpoint(session, endpoint_id, lock=False)
    if loaded is None:
        raise PermissionError("endpoint not found")
    e, c, env = loaded
    if c.engine not in ENGINES:
        raise ProbeError("Migrations support PostgreSQL and ClickHouse endpoints.")
    if effective_status(env.status, c.status, e.status) != "active":
        raise ProbeError("Endpoint is disabled or archived.")
    return e, c, env


class MigrationDryRunTask(_Replying):
    name = "datacore.migration.dry_run"
    payload_model = DryRunPayload
    required_permission = "migration.run"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, DryRunPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import migrations
        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.environments.connectivity import build_target

        assert isinstance(payload, DryRunPayload)
        settings = get_settings()
        with sync_sessions()() as session:
            e, c, env = _load(session, payload.endpoint_id)
            if env.is_production:
                raise ProbeError(PRODUCTION)
            pg = c.engine == "postgresql"
            if pg and e.manage_username is None:
                raise ProbeError(NO_MANAGE_LOGIN)
            target, _, _ = build_target(settings, e, c, manage=pg)
            engine = c.engine
        return migrations.dry_run(
            target,
            engine,
            payload.database,
            payload.script,
            f"datacore-dryrun-{payload.job_id.hex[:12]}",
        )


class MigrationSchemaTask(_Replying):
    name = "datacore.migration.schema"
    payload_model = _StagePayload
    required_permission = "migration.read"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, _StagePayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import migrations
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.environments.connectivity import build_target

        assert isinstance(payload, _StagePayload)
        with sync_sessions()() as session:
            e, c, _ = _load(session, payload.endpoint_id)
            target, _, _ = build_target(get_settings(), e, c)
            engine = c.engine
        return {"tables": migrations.snapshot(target, engine, payload.database)}


# ---------------------------------------------------------------- execution (Phase 10b)


class MigrationRunPayload(JobPayload):
    run_id: UUID


def stage_infos(session: Any, stages: list[Any]) -> list[Any]:
    """StageInfo for each stage, read fresh (endpoint status, production flag, login)."""
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.environments.service import effective_status
    from app.modules.migrations.rules import StageInfo

    out = []
    for s in stages:
        loaded = load_endpoint(session, s.endpoint_id, lock=False)
        if loaded is None:
            out.append(
                StageInfo(s.id, s.position, "(missing endpoint)", s.database, True, False, False)
            )
            continue
        e, c, env = loaded
        out.append(
            StageInfo(
                id=s.id,
                position=s.position,
                label=f"{env.name} / {c.name} / {e.name}",
                database=s.database,
                is_production=env.is_production,
                active=effective_status(env.status, c.status, e.status) == "active",
                has_manage_login=e.manage_username is not None,
            )
        )
    return out


def _use_approval(
    session: Any, actor: Any, run: Any, m: Any, stage: Any, env: Any, script: str, engine: str
) -> str | None:
    from app.adapters import migrations as checks
    from app.modules.approvals import service as approvals
    from app.modules.approvals.plans import migration_kind, migration_plan

    try:
        approvals.use_sync(
            session, actor, run.approval_id, env=env, endpoint_id=stage.endpoint_id,
            kind=migration_kind(checks.analyze(script, engine).destructive),
            plan=migration_plan(m, run.kind, stage.id, stage.database, script, run.checksum),
            job_id=run.id, commit=False,  # committed with the run's state, under its lock
        )  # fmt: skip
    except approvals.ApprovalError as exc:
        return exc.message
    return None


class MigrationRunTask(DataCoreTask):
    """Runs one queued migration run on the `migration` queue (worker-transfer service).
    Re-checks permission and every rule first; never retried (a lost run is marked
    interrupted by a person, D-084)."""

    name = "datacore.migration.run"
    payload_model = MigrationRunPayload
    required_permission = "migration.run"
    acks_late = False
    reject_on_worker_lost = False

    def revalidate(self, payload: JobPayload) -> None:
        """Checked in execute(), so a refusal is recorded on the run."""

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import migrations as checks
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.access.authz import PermissionDenied, authorize
        from app.modules.environments.connectivity import build_target, load_endpoint
        from app.modules.environments.service import endpoint_scope
        from app.modules.migrations import rules
        from app.modules.migrations.models import (
            Migration,
            MigrationRun,
            MigrationStage,
            MigrationTrack,
        )

        assert isinstance(payload, MigrationRunPayload)
        actor = payload.actor()
        with sync_sessions()() as session:
            run = session.get(MigrationRun, payload.run_id, with_for_update=True)
            if run is None or run.state != "queued":
                return {"state": "skipped"}
            if run.cancel_requested:
                run.state, run.changed, run.finished_at = "cancelled", "none", datetime.now(UTC)
                session.commit()
                return {"state": "cancelled"}
            m = session.get(Migration, run.migration_id)
            assert m is not None
            track = session.get(MigrationTrack, m.track_id)
            assert track is not None
            stages = list(
                session.scalars(
                    select(MigrationStage)
                    .where(MigrationStage.track_id == track.id)
                    .order_by(MigrationStage.position)
                )
            )
            stage_row = next(s for s in stages if s.id == run.stage_id)
            infos = stage_infos(session, stages)
            info = next(i for i in infos if i.id == run.stage_id)
            loaded = load_endpoint(session, stage_row.endpoint_id, lock=False)
            problems: list[str] = []
            try:
                if loaded is None:
                    raise PermissionError("endpoint not found")
                e, c, _ = loaded
                authorize(actor, "migration.run", endpoint_scope(c, e), self.load_grants(actor))
            except (PermissionDenied, PermissionError):
                problems.append("Not permitted any more: access to the stage was removed.")
            script = m.script if run.kind == "apply" else m.recovery_script
            if checks.checksum(script) != run.checksum:
                problems.append("The script changed after the run was queued.")
            in_track = Migration.track_id == track.id
            decision = rules.decide(
                run.kind, m, info, engine=track.engine, track_active=track.status == "active",
                migrations=list(session.scalars(select(Migration).where(in_track))),
                stages=infos,
                runs=list(session.scalars(select(MigrationRun).join(Migration).where(in_track))),
                exclude_run=run.id,
            )  # fmt: skip
            problems += decision.problems
            target = None
            if not problems and loaded is not None:
                try:
                    target, _, _ = build_target(get_settings(), loaded[0], loaded[1], manage=True)
                except Exception as exc:  # secret unavailable, address refused, …
                    from app.workers.transfer_tasks import error_text

                    problems.append(error_text(exc))
            if not problems and target is not None and loaded is not None:
                # Last check before the script runs: uses up an approval where one is needed.
                problem = _use_approval(session, actor, run, m, stage_row, loaded[2], script,
                                        track.engine)  # fmt: skip
                if problem:
                    problems.append(problem)
            now = datetime.now(UTC)
            if problems or target is None:
                run.state, run.changed, run.finished_at = "failed", "none", now
                run.error = " ".join(problems)[:4000] or "The run can't start."
                session.commit()
                self._audit(run.id, actor, payload, "failure", {"error": run.error})
                return {"state": "failed"}
            engine, database = track.engine, stage_row.database
            run.state, run.started_at = "running", now
            session.commit()
        self._audit(payload.run_id, actor, payload, "success", {"step": "start"})
        try:
            out = checks.execute(
                target, engine, database, script, f"datacore-migration-{payload.run_id.hex[:12]}"
            )
        except Exception as exc:  # connection lost, refused login, …: state unknown
            from app.workers.transfer_tasks import error_text

            msg = error_text(exc, target.password)
            if msg == "The transfer failed.":
                log.exception("migration_run_failed")
                msg = "The run failed unexpectedly: check the database before retrying."
            out = {"changed": "unknown", "results": [], "error": msg}
        with sync_sessions()() as session:
            run = session.get(MigrationRun, payload.run_id, with_for_update=True)
            assert run is not None
            run.state = "succeeded" if out["error"] is None else "failed"
            run.changed, run.results = out["changed"], out["results"]
            run.error = out["error"] and str(out["error"])[:4000]
            run.finished_at = datetime.now(UTC)
            state = run.state
            session.commit()
        self._audit(
            payload.run_id, actor, payload, "success" if state == "succeeded" else "failure",
            {"step": "finish", "changed": out["changed"], "error": out["error"]},
        )  # fmt: skip
        return {"state": state}

    def _audit(
        self, run_id: UUID, actor: Any, payload: Any, outcome: str, detail: dict[str, Any]
    ) -> None:
        from app.core.db import sync_sessions
        from app.modules.audit.service import AuditInput, record_event
        from app.modules.environments.connectivity import load_endpoint
        from app.modules.migrations.models import MigrationRun, MigrationStage

        with sync_sessions()() as session:
            run = session.get(MigrationRun, run_id)
            if run is None:
                return
            stage = session.get(MigrationStage, run.stage_id)
            loaded = stage and load_endpoint(session, stage.endpoint_id, lock=False)
            record_event(
                session,
                AuditInput(
                    actor=actor,
                    action=f"migration.{run.kind}",
                    outcome=outcome,  # type: ignore[arg-type]
                    target=f"migration:{run.migration_id}",
                    environment_id=loaded[2].id if loaded else None,
                    job_id=run.id,
                    request_id=payload.request_id,
                    detail={
                        "run_id": str(run.id),
                        "stage_id": str(run.stage_id),
                        "database": stage.database if stage else None,
                        "checksum": run.checksum,
                        **detail,
                    },
                ),
            )
            session.commit()


migration_dry_run = celery_app.register_task(MigrationDryRunTask())
migration_schema = celery_app.register_task(MigrationSchemaTask())
migration_run = celery_app.register_task(MigrationRunTask())
