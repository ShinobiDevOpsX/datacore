"""Data transfer tasks (Phase 9a, D-075).

- `datacore.transfer.run` (the `transfer` queue, `worker-transfer` service) executes a
  confirmed transfer table by table, batch by batch, saving a checkpoint after every batch.
  At the start and at every checkpoint it re-checks the actor's `transfer.create` on both
  endpoints (fresh grants), that both are active and non-production, and that the
  destination still has a management login; it also stops when cancelled, or when a resumed
  run has taken over (run_id). Transient connection errors are retried 3 times, resuming
  from the checkpoint. Failed and cancelled transfers keep their checkpoint and can resume.
- `datacore.transfer.preview` and `datacore.transfer.tables` (interactive queue) inspect
  the source and destination for the plan preview and the table picker."""

from __future__ import annotations

import logging
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field

from app.modules.access.authz import authorize
from app.modules.transfers.plan import TransferPlan
from app.workers.base import DataCoreTask, JobPayload
from app.workers.celery_app import celery_app
from app.workers.sql_tasks import _Replying

log = logging.getLogger("datacore.worker")

ENGINES = ("postgresql", "clickhouse")
NO_MANAGE_LOGIN = "The destination has no management login, so data can't be written to it."
RETRIES = 3


class Superseded(Exception):
    """A resumed run took over this transfer."""


def resolve_db(engine: str, requested: str | None, endpoint_db: str | None) -> str:
    return requested or endpoint_db or ("postgres" if engine == "postgresql" else "default")


def guard(
    session: Any, actor: Any, grants_of: Any, source_id: UUID, target_id: UUID
) -> tuple[Any, Any]:
    """Both endpoints usable for this transfer right now. Returns ((e, c, env), (e, c, env))."""
    from app.adapters.base import ProbeError
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.environments.service import effective_status, endpoint_scope

    sides = []
    grants = grants_of(actor)
    for eid in (source_id, target_id):
        loaded = load_endpoint(session, eid, lock=False)
        if loaded is None:
            raise PermissionError("endpoint not found")
        e, c, env = loaded
        authorize(actor, "transfer.create", endpoint_scope(c, e), grants)
        if c.engine not in ENGINES:
            raise ProbeError("Transfers support PostgreSQL and ClickHouse endpoints.")
        if effective_status(env.status, c.status, e.status) != "active":
            raise ProbeError(
                f"Endpoint {e.name} (or its cluster or environment) is disabled or archived."
            )
        sides.append(loaded)  # production: the run checks its approval (Phase 13c)
    src, tgt = sides
    if tgt[0].manage_username is None:
        raise ProbeError(NO_MANAGE_LOGIN)
    return src, tgt


def open_engine(stack: ExitStack, settings: Any, plan: TransferPlan, src: Any, tgt: Any) -> Any:
    from app.adapters.masking import Masker
    from app.core.crypto import derive_key

    eng = _open_engine(stack, settings, plan, src, tgt)
    # The masking key never leaves the worker (D-078).
    eng.masker = Masker(derive_key(settings.data_key.get_secret_value(), "transfer-mask"))
    return eng


def _open_engine(stack: ExitStack, settings: Any, plan: TransferPlan, src: Any, tgt: Any) -> Any:
    """Connections for one run: the source's read-only login, the destination's management
    login. Different engines get a `CrossEngine` over one engine per side."""
    from app.adapters.transfer_engine import ChEngine, CrossEngine, PgEngine
    from app.modules.environments.connectivity import build_target

    se, sc, senv = src
    te, tc, tenv = tgt
    s_target, _, _ = build_target(settings, se, sc, env=senv)
    t_target, _, _ = build_target(settings, te, tc, manage=True, env=tenv)
    timeout = settings.transfer_statement_timeout_seconds
    name = f"datacore-transfer-{uuid4().hex[:12]}"

    def pg(target: Any, db: str | None, read_only: bool) -> Any:
        from app.adapters import postgres_catalog

        return stack.enter_context(
            postgres_catalog.connect(
                target, db, read_only=read_only, statement_timeout_ms=timeout * 1000,
                application_name=name, row_factory=None,
            )
        )  # fmt: skip

    def ch(target: Any) -> Any:
        from dataclasses import replace

        from app.adapters import clickhouse_catalog

        return stack.enter_context(
            clickhouse_catalog.connect(
                replace(target, database=None), send_receive_timeout=timeout + 30
            )
        )

    s_db, t_db = plan.source_database or "", plan.target_database or ""
    if sc.engine == tc.engine == "postgresql":
        return PgEngine(
            pg(s_target, s_db, True), pg(t_target, t_db, False), plan.batch_size, timeout
        )
    if sc.engine == tc.engine == "clickhouse":
        return ChEngine(ch(s_target), ch(t_target), s_db, t_db, plan.batch_size, timeout)
    if sc.engine == "postgresql":
        s_eng: Any = PgEngine(pg(s_target, s_db, True), None, plan.batch_size, timeout)
        t_eng: Any = ChEngine(None, ch(t_target), "", t_db, plan.batch_size, timeout)
    else:
        s_eng = ChEngine(ch(s_target), None, s_db, "", plan.batch_size, timeout)
        t_eng = PgEngine(
            None,
            pg(t_target, t_db, False),
            plan.batch_size,
            timeout,
            plan.target_schema or "public",
        )
    return CrossEngine(s_eng, t_eng)


def masking_required(src: Any, tgt: Any) -> bool:
    """Production data going to a lower environment must have its sensitive-looking
    columns masked (SEC §7, T14), on top of its approval (Phase 13c)."""
    return bool(src[2].is_production and not tgt[2].is_production)


def same_table(plan: TransferPlan) -> bool:
    return plan.source_endpoint_id == plan.target_endpoint_id and (
        plan.source_database == plan.target_database
    )


def error_text(exc: BaseException, password: str | None = None) -> str:
    from app.adapters.base import ProbeError, scrub
    from app.adapters.sql_workspace import _ch_error, _pg_error

    if isinstance(exc, ProbeError):
        return exc.message
    try:
        import psycopg

        if isinstance(exc, psycopg.errors.QueryCanceled):
            return "A statement ran longer than the transfer timeout and was stopped."
        if isinstance(exc, psycopg.Error):
            return scrub("PostgreSQL: " + _pg_error(exc), password)
    except ImportError:  # pragma: no cover
        pass
    from clickhouse_connect.driver.exceptions import ClickHouseError

    if isinstance(exc, ClickHouseError):
        return scrub("ClickHouse: " + _ch_error(str(exc)), password)
    if isinstance(exc, OSError):
        return "The connection to a database was lost."
    return "The transfer failed."


def transient(exc: BaseException) -> bool:
    import psycopg
    from clickhouse_connect.driver.exceptions import OperationalError as ChOperational

    from app.adapters.base import ProbeError

    if isinstance(exc, psycopg.errors.QueryCanceled):
        return False
    if isinstance(exc, (psycopg.OperationalError, ChOperational, OSError)):
        return True
    return isinstance(exc, ProbeError) and "connection failed" in exc.message


# ---------------------------------------------------------------- run


class TransferRunPayload(JobPayload):
    transfer_id: UUID


class TransferRunTask(DataCoreTask):
    name = "datacore.transfer.run"
    payload_model = TransferRunPayload
    required_permission = "transfer.create"
    acks_late = False  # a lost run is resumed by a person, never re-run on its own
    reject_on_worker_lost = False

    def revalidate(self, payload: JobPayload) -> None:
        """Checked in execute(), against the transfer's own endpoints."""

    def execute(self, payload: JobPayload) -> Any:
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.transfers.models import Transfer

        assert isinstance(payload, TransferRunPayload)
        tid, actor = payload.transfer_id, payload.actor()
        run_id = uuid4()
        with sync_sessions()() as session:
            t = session.get(Transfer, tid, with_for_update=True)
            if t is None or t.state != "queued" or t.actor_id is None:
                return {"state": "skipped"}
            if t.cancel_requested:
                t.state, t.finished_at = "cancelled", datetime.now(UTC)
                session.commit()
                return {"state": "cancelled"}
            now = datetime.now(UTC)
            first = t.attempts == 0
            t.state, t.run_id, t.attempts = "running", run_id, t.attempts + 1
            t.started_at = t.started_at or now
            t.heartbeat_at, t.error, t.finished_at = now, None, None
            session.commit()
            problem = self._approval(session, tid, actor, first)
        if problem:
            self._finish(tid, run_id, "failed", problem)
            self._audit(tid, actor, payload, "transfer.run", "denied", {"error": problem})
            return {"state": "failed"}
        self._audit(tid, actor, payload, "transfer.run", "success", {"attempt": "start"})
        settings = get_settings()
        retries = 0
        while True:
            try:
                report = self._run(tid, run_id, actor, settings)
                break
            except Superseded:
                return {"state": "superseded"}
            except Exception as exc:
                from app.adapters.transfer_engine import Cancelled
                from app.modules.access.authz import PermissionDenied

                if isinstance(exc, Cancelled):
                    self._finish(tid, run_id, "cancelled", None)
                    self._audit(
                        tid, actor, payload, "transfer.run", "failure", {"outcome": "cancelled"}
                    )
                    return {"state": "cancelled"}
                if isinstance(exc, (PermissionDenied, PermissionError)):
                    msg = "Not permitted any more: access to an endpoint was removed."
                    self._finish(tid, run_id, "failed", msg)
                    self._audit(tid, actor, payload, "transfer.run", "denied", {"error": msg})
                    return {"state": "failed"}
                if transient(exc) and retries < RETRIES:
                    retries += 1
                    log.warning("transfer_retry", extra={"attempt": retries})
                    if self._wait(tid, run_id, 5 * retries):
                        continue
                    self._finish(tid, run_id, "cancelled", None)
                    return {"state": "cancelled"}
                msg = error_text(exc)
                if not transient(exc) and msg == "The transfer failed.":
                    log.exception("transfer_failed")
                self._finish(tid, run_id, "failed", msg)
                self._audit(tid, actor, payload, "transfer.run", "failure", {"error": msg[:1000]})
                return {"state": "failed"}
        self._finish(tid, run_id, "succeeded", None, report)
        self._audit(
            tid, actor, payload, "transfer.run", "success",
            {"outcome": "succeeded", "validation": report["validation"], "rows": report["rows"]},
        )  # fmt: skip
        return {"state": "succeeded"}

    def _approval(self, session: Any, tid: UUID, actor: Any, first: bool) -> str | None:
        """None when the run may go ahead. The first run uses up the approved request (D-099);
        a resumed run continues only a transfer whose approval it used."""
        from app.modules.approvals import service as approvals
        from app.modules.approvals.models import ApprovalRequest
        from app.modules.approvals.plans import transfer_kind
        from app.modules.environments.connectivity import load_endpoint
        from app.modules.transfers.models import Transfer

        t = session.get(Transfer, tid)
        assert t is not None
        src = load_endpoint(session, t.source_endpoint_id, lock=False)
        tgt = load_endpoint(session, t.target_endpoint_id, lock=False)
        if src is None or tgt is None:
            return "An endpoint of this transfer no longer exists."
        s_env, t_env = src[2], tgt[2]
        lower = s_env.is_production and not t_env.is_production
        env = s_env if lower else t_env
        eid = t.source_endpoint_id if lower else t.target_endpoint_id
        kind = transfer_kind(s_env.is_production, t_env.is_production)
        if first:
            try:
                approvals.use_sync(
                    session, actor, t.approval_id, kind=kind, env=env, endpoint_id=eid,
                    plan=t.plan, job_id=t.id,
                )  # fmt: skip
            except approvals.ApprovalError as exc:
                return exc.message
            return None
        if approvals.mode_for_sync(session, env, kind) == "none":
            return None
        req = session.get(ApprovalRequest, t.approval_id) if t.approval_id else None
        if (
            req is None or req.state != "used" or req.used_job_id != t.id or req.kind != kind
            or req.environment_id != env.id or req.endpoint_id != eid
        ):  # fmt: skip
            return "This transfer has no approval of its own. Start it again and request approval."
        if req.requested_by != actor.id:  # KI-148: an approval is the requester's alone
            return "Only the person who requested this transfer's approval can resume it."
        return None

    # -- state

    def _save(self, tid: UUID, run_id: UUID, actor: Any, **updates: Any) -> bool:
        """Saves progress; re-checks access and the endpoints. True when cancel was asked."""
        from app.core.db import sync_sessions
        from app.modules.transfers.models import Transfer

        with sync_sessions()() as session:
            t = session.get(Transfer, tid, with_for_update=True)
            if t is None or t.run_id != run_id:
                raise Superseded
            cp = updates.pop("table_cp", None)
            if cp is not None:
                index, data = cp
                t.checkpoint = {**t.checkpoint, str(index): data}
            for k, v in updates.items():
                setattr(t, k, v)
            t.heartbeat_at = datetime.now(UTC)
            cancel = t.cancel_requested
            src, tgt = t.source_endpoint_id, t.target_endpoint_id
            session.commit()
            guard(session, actor, self.load_grants, src, tgt)
            session.rollback()
        return cancel

    def _wait(self, tid: UUID, run_id: UUID, seconds: int) -> bool:
        """Sleeps before a retry; False when cancelled meanwhile."""
        from app.core.db import sync_sessions
        from app.modules.transfers.models import Transfer

        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(1)
            with sync_sessions()() as session:
                t = session.get(Transfer, tid)
                if t is None or t.run_id != run_id:
                    raise Superseded
                if t.cancel_requested:
                    return False
        return True

    def _finish(
        self,
        tid: UUID,
        run_id: UUID,
        state: str,
        error: str | None,
        report: dict[str, Any] | None = None,
    ) -> None:
        from app.core.db import sync_sessions
        from app.modules.transfers.models import Transfer

        with sync_sessions()() as session:
            t = session.get(Transfer, tid, with_for_update=True)
            if t is None or t.run_id != run_id:
                return
            t.state, t.error, t.finished_at = (
                state,
                (error or None) and error[:4000],
                datetime.now(UTC),
            )
            t.current_table = None
            if report is not None:
                t.report, t.validation = report["tables"], report["validation"]
            session.commit()

    def _audit(
        self, tid: UUID, actor: Any, payload: Any, action: str, outcome: str, detail: dict[str, Any]
    ) -> None:
        from app.core.db import sync_sessions
        from app.modules.audit.service import AuditInput, record_event
        from app.modules.transfers.models import Transfer

        with sync_sessions()() as session:
            t = session.get(Transfer, tid)
            if t is None:
                return
            record_event(
                session,
                AuditInput(
                    actor=actor,
                    action=action,
                    outcome=outcome,  # type: ignore[arg-type]
                    target=f"transfer:{tid}",
                    environment_id=t.target_environment_id,
                    job_id=tid,
                    request_id=payload.request_id,
                    detail={
                        "source_endpoint_id": str(t.source_endpoint_id),
                        "target_endpoint_id": str(t.target_endpoint_id),
                        "plan_sha256": t.plan_sha256,
                        **detail,
                    },
                ),
            )
            session.commit()

    # -- the copy

    def _run(self, tid: UUID, run_id: UUID, actor: Any, settings: Any) -> dict[str, Any]:
        from app.adapters.base import ProbeError
        from app.adapters.transfer_engine import Cancelled, plan_table
        from app.core.db import sync_sessions
        from app.modules.transfers.models import Transfer

        with sync_sessions()() as session:
            t = session.get(Transfer, tid)
            assert t is not None
            plan = TransferPlan.model_validate(t.plan)
            if plan.sha256() != t.plan_sha256:
                raise ProbeError("The stored plan doesn't match its checksum.")
            checkpoint = dict(t.checkpoint)
            src, tgt = guard(
                session, actor, self.load_grants, t.source_endpoint_id, t.target_endpoint_id
            )
            session.expunge_all()
        total_rows = sum(int(v.get("rows", 0)) for v in checkpoint.values())
        done = sum(1 for v in checkpoint.values() if v.get("status") == "done")
        with ExitStack() as stack:
            eng = open_engine(stack, settings, plan, src, tgt)

            def stop() -> bool:
                return self._save(tid, run_id, actor)

            for i, spec in enumerate(plan.tables):
                cp: dict[str, Any] = dict(checkpoint.get(str(i), {}))
                if cp.get("status") == "done":
                    continue
                if self._save(tid, run_id, actor, current_table=spec.label()):
                    raise Cancelled
                started = cp.get("status") == "started"
                tp, s_info, _ = plan_table(
                    eng, spec, plan.content, same_table=same_table(plan),
                    started=started or bool(cp.get("created")), counts=False,
                    require_masking=masking_required(src, tgt),
                )  # fmt: skip
                if tp.issues:
                    raise ProbeError(f"{spec.label()}: {tp.issues[0]}")
                if tp.creating and not cp.get("created"):
                    cp["notes"] = eng.create(spec, s_info, tp.columns, plan.include_indexes)
                    cp["created"] = True
                    self._save(tid, run_id, actor, table_cp=(i, cp))
                if tp.copying and spec.watermark:
                    # This run's upper bound, fixed once: rows arriving later go to the next run.
                    if "mark_upper" not in cp:
                        cp["mark_upper"] = eng.max_mark(spec)
                        self._save(tid, run_id, actor, table_cp=(i, cp))
                    eng.uppers[spec.label()] = cp["mark_upper"]
                    if cp["mark_upper"] is None:
                        cp.update(
                            rows=0,
                            validation={"status": "passed", "source": 0, "note": "no new rows"},
                        )
                        tp.copying = False
                if tp.copying:
                    if not started:
                        cp["target_before"] = (
                            0
                            if cp.get("created")
                            else eng.count("target", spec, None, eng.timeout_s)
                        )
                    keyless = not tp.resumable
                    if (
                        keyless
                        and started
                        and eng.target_engine == "clickhouse"
                        and spec.mode != "replace"
                    ):
                        raise ProbeError(
                            f"{spec.label()} was partly copied and has no key to resume from."
                            " Empty it, or re-run the transfer with replace for this table."
                        )
                    replace_first = spec.mode == "replace" and (not started or keyless)
                    if replace_first and eng.target_engine == "clickhouse":
                        eng.truncate_now(spec)
                        replace_first = False
                        cp["status"] = "started"
                        cp["rows"] = 0
                        self._save(tid, run_id, actor, table_cp=(i, cp))
                    if keyless:
                        cp.setdefault("rows", 0)
                        cp["status"] = "started"
                        self._save(tid, run_id, actor, table_cp=(i, cp))
                        n = eng.copy(
                            spec,
                            s_info,
                            tp.columns,
                            None,
                            None,
                            pk=tp.pk,
                            targets=tp.targets,
                            limits=tp.limits,
                            types=tp.dest_types,
                            truncate_first=replace_first,
                            should_stop=stop,
                        )
                        cp["rows"] = n
                        total_rows += n
                        self._save(tid, run_id, actor, table_cp=(i, cp), rows_copied=total_rows)
                    else:
                        after = cp.get("key")
                        while True:
                            upper = eng.next_bound(spec, s_info, after)
                            n = eng.copy(
                                spec, s_info, tp.columns, after, upper,
                                pk=tp.pk, targets=tp.targets, limits=tp.limits, types=tp.dest_types,
                                truncate_first=replace_first, should_stop=stop,
                            )  # fmt: skip
                            replace_first = False
                            after = upper
                            cp.update(status="started", key=after, rows=int(cp.get("rows", 0)) + n)
                            total_rows += n
                            if self._save(
                                tid, run_id, actor, table_cp=(i, cp), rows_copied=total_rows
                            ):
                                raise Cancelled
                            if upper is None:
                                break
                    cp["validation"] = self._validate(eng, spec, cp)
                cp["status"] = "done"
                done += 1
                self._save(tid, run_id, actor, table_cp=(i, cp), tables_done=done)
                checkpoint[str(i)] = cp
        tables = []
        for i, spec in enumerate(plan.tables):
            cp = checkpoint.get(str(i), {})
            tables.append(
                {
                    "table": spec.label(),
                    "mode": spec.mode,
                    "created": bool(cp.get("created")),
                    "rows": int(cp.get("rows", 0)),
                    "notes": cp.get("notes", []),
                    "validation": cp.get("validation"),
                    "watermark": spec.watermark,
                    "high_water": (cp.get("mark_upper") or spec.since) if spec.watermark else None,
                }
            )
        ok = all((t["validation"] or {}).get("status") != "differences" for t in tables)
        return {
            "tables": tables,
            "validation": "passed" if ok else "differences",
            "rows": total_rows,
        }

    @staticmethod
    def _validate(eng: Any, spec: Any, cp: dict[str, Any]) -> dict[str, Any]:
        """Row counts after the copy (honouring the filter). Live sources can legitimately
        differ; differences are reported, not treated as a failure."""
        source = eng.count("source", spec, spec.where, eng.timeout_s)
        target = eng.count("target", spec, None, eng.timeout_s)
        before = int(cp.get("target_before") or 0)
        if source is None or target is None:
            return {"status": "not checked", "source": source, "target": target}
        if spec.mode == "upsert":
            expected_ok = target >= source
        elif spec.mode == "append":
            expected_ok = target == before + source
        else:
            expected_ok = target == source
        return {
            "status": "passed" if expected_ok else "differences",
            "source": source,
            "target": target,
            "target_before": before,
        }


# ---------------------------------------------------------------- preview and table list


class TransferPreviewPayload(JobPayload):
    plan: TransferPlan


class TransferPreviewTask(_Replying):
    name = "datacore.transfer.preview"
    payload_model = TransferPreviewPayload
    required_permission = "transfer.create"

    def revalidate(self, payload: JobPayload) -> None:
        """Checked in execute() for both endpoints."""

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters.transfer_engine import check_filter, plan_table
        from app.core.config import get_settings
        from app.core.db import sync_sessions

        assert isinstance(payload, TransferPreviewPayload)
        plan, actor = payload.plan, payload.actor()
        with sync_sessions()() as session:
            src, tgt = guard(
                session, actor, self.load_grants, plan.source_endpoint_id, plan.target_endpoint_id
            )
            session.expunge_all()
        engine = src[1].engine
        for spec in plan.tables:
            if spec.where:
                check_filter(spec.where, engine)
        out = []
        with ExitStack() as stack:
            eng = open_engine(stack, get_settings(), plan, src, tgt)
            expanded = None
            if plan.all_tables:
                expanded = expand(eng, plan)
                plan = plan.model_copy(update={"tables": expanded, "all_tables": False})
            # Whole databases: row counts only for small ones (estimates otherwise).
            counts = len(plan.tables) <= 20
            for spec in plan.tables:
                tp, _, _ = plan_table(
                    eng, spec, plan.content, same_table=same_table(plan), counts=counts,
                    require_masking=masking_required(src, tgt),
                )  # fmt: skip
                out.append(tp.public())
        result: dict[str, Any] = {"tables": out}
        if expanded is not None:
            result["expanded"] = [t.model_dump(mode="json") for t in expanded]
        return result


def expand(eng: Any, plan: TransferPlan) -> list[Any]:
    """The source's tables for a whole-database plan (system schemas, views and unsupported
    engines left out), as table specs with the plan's mode."""
    from app.adapters.base import ProbeError
    from app.modules.transfers.plan import MAX_TABLES, TableSpec

    found = eng.list_tables(plan.schemas if eng.engine == "postgresql" else None)
    if not found:
        raise ProbeError(
            "The source has no tables to copy" + (" in those schemas." if plan.schemas else ".")
        )
    if len(found) > MAX_TABLES:
        raise ProbeError(
            f"The source has {len(found) if len(found) <= 2000 else 'over 2,000'} tables;"
            " a transfer"
            f" copies at most {MAX_TABLES}. Limit it to some schemas, or split it into several."
        )
    return [TableSpec(schema_name=sch, name=n, mode=plan.all_mode) for sch, n in found]


class TransferTablesPayload(JobPayload):
    endpoint_id: UUID
    database: str | None = Field(default=None, max_length=128)


class TransferTablesTask(_Replying):
    name = "datacore.transfer.tables"
    payload_model = TransferTablesPayload
    required_permission = "transfer.create"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, TransferTablesPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.adapters import clickhouse_catalog, postgres_catalog
        from app.adapters.base import ProbeError
        from app.core.config import get_settings
        from app.core.db import sync_sessions
        from app.modules.environments.connectivity import build_target, load_endpoint
        from app.modules.environments.service import effective_status

        assert isinstance(payload, TransferTablesPayload)
        settings = get_settings()
        with sync_sessions()() as session:
            loaded = load_endpoint(session, payload.endpoint_id, lock=False)
            if loaded is None:
                raise PermissionError("endpoint not found")
            e, c, env = loaded
            if c.engine not in ENGINES:
                raise ProbeError("Transfers support PostgreSQL and ClickHouse endpoints.")
            if effective_status(env.status, c.status, e.status) != "active":
                raise ProbeError("Endpoint is disabled or archived.")
            target, _, _ = build_target(settings, e, c)
            engine, default_db = c.engine, e.database
        db = resolve_db(engine, payload.database, default_db)
        if engine == "postgresql":
            with postgres_catalog.connect(target, db, row_factory=None) as conn:
                rows = conn.execute(
                    "SELECT n.nspname, c.relname, greatest(c.reltuples, 0)::bigint FROM pg_class c"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p')"
                    " AND NOT c.relispartition"
                    " AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
                    " AND n.nspname NOT LIKE 'pg\\_toast%%' AND n.nspname NOT LIKE 'pg\\_temp%%'"
                    " ORDER BY 1, 2 LIMIT 2000"
                ).fetchall()
            tables = [{"schema": s, "name": n, "rows": int(r)} for s, n, r in rows]
        else:
            from dataclasses import replace

            with clickhouse_catalog.connect(replace(target, database=db)) as client:
                rows = client.query(
                    "SELECT name, engine, total_rows FROM system.tables"
                    " WHERE database = {db:String} AND NOT is_temporary ORDER BY name LIMIT 2000",
                    parameters={"db": db},
                ).result_rows
            tables = [
                {"schema": None, "name": n, "engine": eng, "rows": None if r is None else int(r)}
                for n, eng, r in rows
            ]
        return {"database": db, "tables": tables}


transfer_run = celery_app.register_task(TransferRunTask())
transfer_preview = celery_app.register_task(TransferPreviewTask())
transfer_tables = celery_app.register_task(TransferTablesTask())
