"""Schema migrations (Phase 10a, D-082): tracks, migrations, checks and schema comparison.

A track's stages are endpoints in scope; acting on a track needs the permission on every
stage's endpoint (`migration.manage` for the track itself, `migration.write` for drafts,
`migration.read` to see it). Dry runs need `migration.run` on that stage. Workers re-check
dry runs and schema reads. Running migrations arrives in Phase 10b."""

import asyncio
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.adapters import migrations as checks
from app.api.engines import approval_gate, ask_worker, refused
from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.core.logging import request_id_var
from app.modules.approvals.plans import migration_kind, migration_plan
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.environments import service as envs
from app.modules.environments.models import Cluster, Endpoint, Environment
from app.modules.migrations import rules
from app.modules.migrations.models import (
    Migration,
    MigrationRun,
    MigrationStage,
    MigrationTrack,
)
from app.workers.celery_app import celery_app
from app.workers.migration_tasks import PRODUCTION as DRY_RUN_PRODUCTION

router = APIRouter(tags=["migrations"])

ENGINES = ("postgresql", "clickhouse")
_PERMS = ("migration.read", "migration.write", "migration.run", "migration.manage")
MAX_STAGES = 10
STUCK_MARGIN_S = 5 * 60
rules_active = ("queued", "running")


class Info(BaseModel):
    id: UUID
    label: str
    engine: str
    database: str | None
    is_production: bool
    has_manage_login: bool
    active: bool
    sort_order: int
    permissions: list[str]


async def _endpoints(db: Any, actor: Any) -> dict[UUID, Info]:
    rows = await envs.list_endpoints(db, actor, engine=ENGINES, permissions=_PERMS)
    return {
        r.endpoint.id: Info(
            id=r.endpoint.id,
            label=f"{r.environment.name} / {r.cluster.name} / {r.endpoint.name}",
            engine=r.cluster.engine,
            database=r.endpoint.database,
            is_production=r.environment.is_production,
            has_manage_login=r.endpoint.manage_username is not None,
            active=r.effective_status == "active",
            sort_order=r.environment.sort_order,
            permissions=r.permissions,
        )
        for r in rows
    }


def _default_db(engine: str, endpoint_db: str | None) -> str:
    return endpoint_db or ("postgres" if engine == "postgresql" else "default")


def _actor_id(actor: Any) -> UUID:
    if actor.id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return UUID(str(actor.id))


def _payload(actor: Any, **extra: Any) -> dict[str, Any]:
    return {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        **extra,
    }


async def _audit(db: Any, actor: Any, action: str, target: str, detail: dict[str, Any]) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action=action,
            outcome="success",
            target=target,
            request_id=request_id_var.get(),
            detail=detail,
        ),
    )


# ---------------------------------------------------------------- endpoints and tracks


@router.get("/migrations/endpoints", response_model=list[Info])
async def migration_endpoints(principal: PrincipalDep, db: DbDep) -> list[Info]:
    """Endpoints that can be stages: those where the actor has any migration permission."""
    eps = await _endpoints(db, principal.actor)
    return sorted(
        (e for e in eps.values() if e.permissions),
        key=lambda e: (e.sort_order, e.label),
    )


class StageIn(BaseModel):
    endpoint_id: UUID
    database: str | None = Field(default=None, max_length=128)


class TrackIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    engine: Literal["postgresql", "clickhouse"]
    description: str = Field(default="", max_length=2000)
    stages: list[StageIn] = Field(min_length=1, max_length=MAX_STAGES)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a name is required")
        return v


def _can(eps: dict[UUID, Info], endpoint_id: UUID, perm: str) -> bool:
    e = eps.get(endpoint_id)
    return e is not None and perm in e.permissions


async def _track(
    db: Any, eps: dict[UUID, Info], tid: UUID, perm: str
) -> tuple[MigrationTrack, list[MigrationStage]]:
    """The track and its stages, if the actor holds `perm` on every stage (404 when they can't
    even read it)."""
    t = await db.get(MigrationTrack, tid)
    stages = (
        (
            await db.execute(
                select(MigrationStage)
                .where(MigrationStage.track_id == tid)
                .order_by(MigrationStage.position)
            )
        )
        .scalars()
        .all()
        if t
        else []
    )
    if t is None or not all(_can(eps, s.endpoint_id, "migration.read") for s in stages):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Track not found.")
    if not all(_can(eps, s.endpoint_id, perm) for s in stages):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return t, list(stages)


def _check_stages(eps: dict[UUID, Info], body: TrackIn) -> list[tuple[UUID, str]]:
    out: list[tuple[UUID, str]] = []
    for s in body.stages:
        e = eps.get(s.endpoint_id)
        if e is None or "migration.manage" not in e.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
        if e.engine != body.engine:
            raise refused(
                f"{e.label} isn't a {body.engine} endpoint: every stage uses the track's engine."
            )
        target = (s.endpoint_id, (s.database or "").strip() or _default_db(e.engine, e.database))
        if target in out:
            raise refused(f"{e.label} · {target[1]} is listed twice.")
        out.append(target)
    return out


def _stage_out(s: MigrationStage, eps: dict[UUID, Info]) -> dict[str, Any]:
    e = eps.get(s.endpoint_id)
    return {
        "id": s.id,
        "position": s.position,
        "endpoint_id": s.endpoint_id,
        "database": s.database,
        "label": e.label if e else "(endpoint not visible)",
        "is_production": bool(e and e.is_production),
        "has_manage_login": bool(e and e.has_manage_login),
        "active": bool(e and e.active),
        "can_run": bool(e and "migration.run" in e.permissions),
    }


def _track_out(
    t: MigrationTrack, stages: list[MigrationStage], eps: dict[UUID, Info]
) -> dict[str, Any]:
    def all_have(p: str) -> bool:
        return bool(stages) and all(_can(eps, s.endpoint_id, p) for s in stages)

    return {
        "id": t.id,
        "name": t.name,
        "engine": t.engine,
        "description": t.description,
        "status": t.status,
        "created_at": t.created_at,
        "stages": [_stage_out(s, eps) for s in stages],
        "can_manage": all_have("migration.manage"),
        "can_write": all_have("migration.write") and t.status == "active",
    }


@router.get("/migrations/tracks")
async def list_tracks(principal: PrincipalDep, db: DbDep) -> list[dict[str, Any]]:
    eps = await _endpoints(db, principal.actor)
    tracks = (
        (await db.execute(select(MigrationTrack).order_by(MigrationTrack.name))).scalars().all()
    )
    stages = (
        (await db.execute(select(MigrationStage).order_by(MigrationStage.position))).scalars().all()
    )
    by_track: dict[UUID, list[MigrationStage]] = {}
    for s in stages:
        by_track.setdefault(s.track_id, []).append(s)
    counts = dict(
        (
            await db.execute(select(Migration.track_id, func.count()).group_by(Migration.track_id))
        ).all()
    )
    out = []
    for t in tracks:
        ss = by_track.get(t.id, [])
        if ss and all(_can(eps, s.endpoint_id, "migration.read") for s in ss):
            out.append({**_track_out(t, ss, eps), "migrations": int(counts.get(t.id, 0))})
    return out


@router.post("/migrations/tracks", status_code=201)
async def create_track(body: TrackIn, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    actor = principal.actor
    _actor_id(actor)
    eps = await _endpoints(db, actor)
    targets = _check_stages(eps, body)
    if await db.scalar(select(MigrationTrack.id).where(MigrationTrack.name == body.name)):
        raise refused("A track with that name already exists.")
    t = MigrationTrack(
        id=uuid4(),
        name=body.name,
        engine=body.engine,
        description=body.description,
        status="active",
        created_by=actor.id,
    )
    db.add(t)
    await db.flush()
    stages = [
        MigrationStage(id=uuid4(), track_id=t.id, position=i, endpoint_id=e, database=d)
        for i, (e, d) in enumerate(targets)
    ]
    db.add_all(stages)
    await _audit(
        db,
        actor,
        "migration.track.create",
        f"migration_track:{t.id}",
        {
            "name": t.name,
            "engine": t.engine,
            "stages": [{"endpoint_id": str(e), "database": d} for e, d in targets],
        },
    )
    await db.commit()
    await db.refresh(t)
    return _track_out(t, stages, eps)


@router.patch("/migrations/tracks/{tid}")
async def update_track(
    tid: UUID, body: TrackIn, principal: PrincipalDep, db: DbDep
) -> dict[str, Any]:
    actor = principal.actor
    eps = await _endpoints(db, actor)
    t, stages = await _track(db, eps, tid, "migration.manage")
    if body.engine != t.engine:
        raise refused("A track's engine can't change.")
    targets = _check_stages(eps, body)
    if await db.scalar(
        select(MigrationTrack.id).where(MigrationTrack.name == body.name, MigrationTrack.id != tid)
    ):
        raise refused("A track with that name already exists.")
    current = [(s.endpoint_id, s.database) for s in stages]
    if targets != current:
        if await db.scalar(
            select(Migration.id)
            .where(Migration.track_id == tid, Migration.status == "locked")
            .limit(1)
        ):
            raise refused("Stages can't change once a migration of this track has run.")
        await db.execute(delete(MigrationStage).where(MigrationStage.track_id == tid))
        await db.flush()
        stages = [
            MigrationStage(id=uuid4(), track_id=tid, position=i, endpoint_id=e, database=d)
            for i, (e, d) in enumerate(targets)
        ]
        db.add_all(stages)
        for m in (await db.execute(select(Migration).where(Migration.track_id == tid))).scalars():
            m.dry_runs = {}  # results were per stage
    t.name, t.description = body.name, body.description
    await _audit(
        db,
        actor,
        "migration.track.update",
        f"migration_track:{tid}",
        {"name": t.name, "stages_changed": targets != current},
    )
    await db.commit()
    await db.refresh(t)
    return _track_out(t, stages, eps)


@router.post("/migrations/tracks/{tid}/archive")
async def archive_track(tid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    actor = principal.actor
    eps = await _endpoints(db, actor)
    t, stages = await _track(db, eps, tid, "migration.manage")
    t.status = "active" if t.status == "archived" else "archived"
    await _audit(
        db, actor, "migration.track.archive", f"migration_track:{tid}", {"status": t.status}
    )
    await db.commit()
    await db.refresh(t)
    return _track_out(t, stages, eps)


def _summary(m: Migration, stages: list[MigrationStage]) -> dict[str, Any]:
    runs = {}
    for s in stages:
        r = (m.dry_runs or {}).get(str(s.id))
        runs[str(s.id)] = None if r is None else {**r, "current": r.get("checksum") == m.checksum}
    return {
        "id": m.id,
        "version": m.version,
        "name": m.name,
        "status": m.status,
        "checksum": m.checksum,
        "depends_on": m.depends_on,
        "updated_at": m.updated_at,
        "dry_runs": runs,
    }


@router.get("/migrations/tracks/{tid}")
async def get_track(tid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    eps = await _endpoints(db, principal.actor)
    t, stages = await _track(db, eps, tid, "migration.read")
    ms = (
        (
            await db.execute(
                select(Migration).where(Migration.track_id == tid).order_by(Migration.version)
            )
        )
        .scalars()
        .all()
    )
    runs = await _runs(db, tid)
    st = rules.statuses(r for r in runs if r.state not in rules_active)
    active = {(r.migration_id, r.stage_id): r.state for r in runs if r.state in rules_active}
    items = []
    for m in ms:
        a = checks.analyze(m.script, t.engine)
        items.append(
            {
                **_summary(m, stages),
                "ok": a.ok,
                "destructive": a.destructive,
                "transactional": a.transactional,
                "stage_status": {
                    str(s.id): active.get((m.id, s.id)) or st.get((m.id, s.id), rules.PENDING)
                    for s in stages
                },
            }
        )
    return {**_track_out(t, stages, eps), "migrations": items}


# ---------------------------------------------------------------- migrations


class MigrationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    script: str = Field(min_length=1, max_length=checks.MAX_SCRIPT)
    recovery_script: str = Field(default="", max_length=checks.MAX_SCRIPT)
    recovery_notes: str = Field(default="", max_length=10_000)
    depends_on: list[int] = Field(default_factory=list, max_length=50)


async def _deps(db: Any, tid: UUID, version: int, deps: list[int]) -> list[int]:
    deps = sorted(set(deps))
    existing = set(
        (await db.execute(select(Migration.version).where(Migration.track_id == tid))).scalars()
    )
    for d in deps:
        if d >= version:
            raise refused(f"Version {version} can only depend on earlier versions ({d} isn't).")
        if d not in existing:
            raise refused(f"Version {d} doesn't exist in this track.")
    return deps


def _migration_out(m: Migration, t: MigrationTrack, stages: list[MigrationStage]) -> dict[str, Any]:
    a = checks.analyze(m.script, t.engine)
    destructive = a.destructive
    return {
        **_summary(m, stages),
        "track_id": m.track_id,
        "script": m.script,
        "recovery_script": m.recovery_script,
        "recovery_notes": m.recovery_notes,
        "analysis": a.public(),
        "recovery_needed": (destructive or t.engine == "clickhouse")
        and not (m.recovery_script.strip() or m.recovery_notes.strip()),
        "created_at": m.created_at,
    }


@router.post("/migrations/analyze")
async def analyze(body: dict[str, Any], principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    """Checks a script without saving or connecting anything."""
    eps = await _endpoints(db, principal.actor)
    if not any("migration.write" in e.permissions for e in eps.values()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    engine, script = body.get("engine"), body.get("script")
    if engine not in ENGINES or not isinstance(script, str):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "engine and script are required.")
    return {
        "checksum": checks.checksum(script),
        **checks.analyze(checks.normalize(script), engine).public(),
    }


@router.post("/migrations/tracks/{tid}/migrations", status_code=201)
async def create_migration(
    tid: UUID, body: MigrationIn, principal: PrincipalDep, db: DbDep
) -> dict[str, Any]:
    actor = principal.actor
    eps = await _endpoints(db, actor)
    t, stages = await _track(db, eps, tid, "migration.write")
    if t.status != "active":
        raise refused("The track is archived.")
    top = await db.scalar(
        select(func.coalesce(func.max(Migration.version), 0)).where(Migration.track_id == tid)
    )
    version = int(top or 0) + 1
    script = checks.normalize(body.script)
    m = Migration(
        id=uuid4(), track_id=tid, version=version, name=body.name.strip(), script=script,
        checksum=checks.checksum(script), recovery_script=body.recovery_script,
        recovery_notes=body.recovery_notes,
        depends_on=await _deps(db, tid, version, body.depends_on),
        status="draft", dry_runs={}, created_by=actor.id, updated_by=actor.id,
    )  # fmt: skip
    db.add(m)
    await _audit(
        db,
        actor,
        "migration.create",
        f"migration:{m.id}",
        {"track_id": str(tid), "version": version, "checksum": m.checksum, "script": script},
    )
    await db.commit()
    await db.refresh(m)
    return _migration_out(m, t, stages)


async def _migration(
    db: Any, eps: dict[UUID, Info], mid: UUID, perm: str
) -> tuple[Migration, MigrationTrack, list[MigrationStage]]:
    m = await db.get(Migration, mid)
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration not found.")
    try:
        t, stages = await _track(db, eps, m.track_id, perm)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration not found.") from None
        raise
    return m, t, stages


@router.get("/migrations/{mid}")
async def get_migration(mid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    eps = await _endpoints(db, principal.actor)
    m, t, stages = await _migration(db, eps, mid, "migration.read")
    return await _migration_full(db, eps, m, t, stages)


async def _runs(db: Any, tid: UUID) -> list[MigrationRun]:
    q = select(MigrationRun).join(Migration).where(Migration.track_id == tid)
    return list((await db.execute(q.order_by(MigrationRun.created_at))).scalars().all())


def _infos(stages: list[MigrationStage], eps: dict[UUID, Info]) -> list[rules.StageInfo]:
    out = []
    for s in stages:
        e = eps.get(s.endpoint_id)
        out.append(
            rules.StageInfo(
                id=s.id,
                position=s.position,
                label=e.label if e else "(endpoint not visible)",
                database=s.database,
                is_production=e.is_production if e else True,
                active=bool(e and e.active),
                has_manage_login=bool(e and e.has_manage_login),
            )
        )
    return out


def _run_out(r: MigrationRun) -> dict[str, Any]:
    return {
        "id": r.id,
        "migration_id": r.migration_id,
        "stage_id": r.stage_id,
        "kind": r.kind,
        "state": r.state,
        "changed": r.changed,
        "checksum": r.checksum,
        "transactional": r.transactional,
        "results": r.results,
        "error": r.error,
        "actor_id": r.actor_id,
        "cancel_requested": r.cancel_requested,
        "created_at": r.created_at,
        "started_at": r.started_at,
        "finished_at": r.finished_at,
        "can_mark_interrupted": _stuck(r),
    }


def _stuck(r: MigrationRun) -> bool:
    """A run still "running" past the longest a statement may take, plus a margin."""
    if r.state != "running" or r.started_at is None:
        return False
    limit = checks.EXEC_STATEMENT_MS / 1000 + STUCK_MARGIN_S
    return (datetime.now(UTC) - r.started_at).total_seconds() > limit


async def _migration_full(
    db: Any, eps: dict[UUID, Info], m: Migration, t: MigrationTrack, stages: list[MigrationStage]
) -> dict[str, Any]:
    migrations = list(
        (await db.execute(select(Migration).where(Migration.track_id == t.id))).scalars().all()
    )
    runs = await _runs(db, t.id)
    infos = _infos(stages, eps)
    st = rules.statuses(r for r in runs if r.state not in rules_active)
    per_stage = {}
    for info, s in zip(infos, stages, strict=True):
        can_run = _can(eps, s.endpoint_id, "migration.run")
        out: dict[str, Any] = {
            "status": st.get((m.id, s.id), rules.PENDING),
            "active_run": next(
                (
                    str(r.id)
                    for r in runs
                    if r.migration_id == m.id and r.stage_id == s.id and r.state in rules_active
                ),
                None,
            ),
        }
        for kind in ("apply", "recovery"):
            d = rules.decide(
                kind, m, info, engine=t.engine, track_active=t.status == "active",
                migrations=migrations, stages=infos, runs=runs,
            )  # fmt: skip
            problems = d.problems if can_run else ["You can't run migrations here.", *d.problems]
            out[kind] = {"ok": not problems, "problems": problems, "confirm": d.confirm}
        per_stage[str(s.id)] = out
    mine = [r for r in runs if r.migration_id == m.id]
    return {
        **_migration_out(m, t, stages),
        "stages": per_stage,
        "runs": [_run_out(r) for r in reversed(mine)][:50],
    }


@router.patch("/migrations/{mid}")
async def update_migration(
    mid: UUID, body: MigrationIn, principal: PrincipalDep, db: DbDep
) -> dict[str, Any]:
    actor = principal.actor
    eps = await _endpoints(db, actor)
    m, t, stages = await _migration(db, eps, mid, "migration.write")
    if m.status != "draft":
        raise refused(
            "This migration has run, so it's locked: write a new migration for further changes."
        )
    if t.status != "active":
        raise refused("The track is archived.")
    script = checks.normalize(body.script)
    before = m.checksum
    m.name, m.script, m.checksum = body.name.strip(), script, checks.checksum(script)
    m.recovery_script, m.recovery_notes = body.recovery_script, body.recovery_notes
    m.depends_on = await _deps(db, t.id, m.version, body.depends_on)
    m.updated_by = actor.id
    if m.checksum != before:
        m.dry_runs = {}
    await _audit(
        db,
        actor,
        "migration.update",
        f"migration:{mid}",
        {"version": m.version, "checksum_before": before, "checksum": m.checksum, "script": script},
    )
    await db.commit()
    await db.refresh(m)
    return _migration_out(m, t, stages)


@router.post("/migrations/{mid}/delete", status_code=204)
async def delete_migration(mid: UUID, principal: PrincipalDep, db: DbDep) -> Response:
    actor = principal.actor
    eps = await _endpoints(db, actor)
    m, t, _ = await _migration(db, eps, mid, "migration.write")
    if m.status != "draft":
        raise refused("This migration has run: it stays in the history.")
    others = (
        (await db.execute(select(Migration).where(Migration.track_id == t.id, Migration.id != mid)))
        .scalars()
        .all()
    )
    users = [o.version for o in others if m.version in (o.depends_on or [])]
    if users:
        raise refused(f"Version(s) {', '.join(map(str, users))} depend on it.")
    await db.delete(m)
    await _audit(
        db,
        actor,
        "migration.delete",
        f"migration:{mid}",
        {"track_id": str(t.id), "version": m.version, "checksum": m.checksum},
    )
    await db.commit()
    return Response(status_code=204)


class DryRunIn(BaseModel):
    stage_id: UUID


@router.post("/migrations/{mid}/dry-run")
async def dry_run(
    mid: UUID,
    body: DryRunIn,
    response: Response,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Runs the script on one stage without keeping anything: PostgreSQL in a transaction that
    is rolled back, ClickHouse as a syntax check."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    _actor_id(actor)
    eps = await _endpoints(db, actor)
    m, t, stages = await _migration(db, eps, mid, "migration.read")
    stage = next((s for s in stages if s.id == body.stage_id), None)
    if stage is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stage not found.")
    e = eps[stage.endpoint_id]
    if "migration.run" not in e.permissions:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    if e.is_production:
        raise refused(DRY_RUN_PRODUCTION)
    a = checks.analyze(m.script, t.engine)
    if not a.ok:
        raise refused("Fix the script's problems before a dry run.")
    script, checksum, sid, endpoint_id, database = (
        m.script,
        m.checksum,
        str(stage.id),
        stage.endpoint_id,
        stage.database,
    )
    await db.rollback()
    result = await ask_worker(
        settings, "datacore.migration.dry_run",
        _payload(actor, endpoint_id=str(endpoint_id), database=database, script=script),
        "migration.run", wait=120,
    )  # fmt: skip
    locked = await db.get(Migration, mid, with_for_update=True)
    if locked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration not found.")
    record = {
        "checksum": checksum,
        "ok": bool(result.get("passed")),
        "at": datetime.now(UTC).isoformat(),
        "actor_id": str(actor.id),
        "results": result.get("results", []),
        "error": result.get("error"),
    }
    if locked.checksum == checksum:  # the script didn't change meanwhile
        locked.dry_runs = {**(locked.dry_runs or {}), sid: record}
    await arecord_event(
        db,
        AuditInput(
            actor=actor, action="migration.dry_run",
            outcome="success" if record["ok"] else "failure",
            target=f"migration:{mid}", environment_id=None, request_id=request_id_var.get(),
            detail={
                "stage_id": sid, "endpoint_id": str(endpoint_id), "database": database,
                "checksum": checksum, "error": record["error"],
            },
        ),
    )  # fmt: skip
    await db.commit()
    return {**record, "current": True, "analysis": result.get("analysis")}


# ---------------------------------------------------------------- runs (Phase 10b)


class RunIn(BaseModel):
    stage_id: UUID
    kind: Literal["apply", "recovery"] = "apply"
    confirm: str | None = Field(default=None, max_length=200)
    # Where a policy requires approval (Phase 13c): a reason requests it (the database name
    # is typed when it runs); an approved request's id runs it.
    reason: str | None = Field(default=None, min_length=5, max_length=1000)
    approval_id: UUID | None = None


async def _stage_env(db: Any, endpoint_id: UUID) -> Environment:
    env = await db.scalar(
        select(Environment)
        .join(Cluster, Cluster.environment_id == Environment.id)
        .join(Endpoint, Endpoint.cluster_id == Cluster.id)
        .where(Endpoint.id == endpoint_id)
    )
    if env is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stage not found.")
    return cast(Environment, env)


@router.post("/migrations/{mid}/runs", status_code=202)
async def start_run(
    mid: UUID, body: RunIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Queues the migration's script (or its recovery script) on one stage. The worker checks
    everything again before running it."""
    actor = principal.actor
    _actor_id(actor)
    eps = await _endpoints(db, actor)
    m, t, stages = await _migration(db, eps, mid, "migration.read")
    stage = next((s for s in stages if s.id == body.stage_id), None)
    if stage is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stage not found.")
    if not _can(eps, stage.endpoint_id, "migration.run"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    await db.execute(select(MigrationTrack.id).where(MigrationTrack.id == t.id).with_for_update())
    migrations = list(
        (await db.execute(select(Migration).where(Migration.track_id == t.id))).scalars().all()
    )
    runs = await _runs(db, t.id)
    infos = _infos(stages, eps)
    info = next(i for i in infos if i.id == stage.id)
    d = rules.decide(
        body.kind, m, info, engine=t.engine, track_active=t.status == "active",
        migrations=migrations, stages=infos, runs=runs,
    )  # fmt: skip
    if d.problems:
        raise refused(" ".join(d.problems))
    script = m.script if body.kind == "apply" else m.recovery_script
    a = checks.analyze(script, t.engine)
    sha = checks.checksum(script)
    verb = "Apply" if body.kind == "apply" else "Recover"
    gate = await approval_gate(
        db, actor, settings, response, env=await _stage_env(db, stage.endpoint_id),
        endpoint_id=stage.endpoint_id, kind=migration_kind(a.destructive),
        plan=migration_plan(m, body.kind, stage.id, stage.database, script, sha),
        target=f"{info.label} · {stage.database}",
        summary=f"{verb} version {m.version}: {m.name}"[:300],
        reason=body.reason, approval_id=body.approval_id, release=False,
    )  # fmt: skip
    if isinstance(gate, dict):
        return gate
    if d.confirm is not None and (body.confirm or "").strip() != d.confirm:
        raise refused(f"Type the database name ({d.confirm}) to confirm.")
    run = MigrationRun(
        id=uuid4(), migration_id=m.id, stage_id=stage.id, kind=body.kind, state="queued",
        checksum=sha,
        transactional=a.transactional and t.engine == "postgresql",
        results=[], actor_id=actor.id, cancel_requested=False, approval_id=gate,
    )  # fmt: skip
    db.add(run)
    m.status = "locked"  # it has been queued to run: no more edits
    await _audit(
        db, actor, f"migration.{body.kind}.queue", f"migration:{m.id}",
        {"run_id": str(run.id), "stage_id": str(stage.id), "database": stage.database,
         "checksum": run.checksum, "version": m.version},
    )  # fmt: skip
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise refused("Another migration run is queued or running on this stage.") from None
    payload = _payload(actor, run_id=str(run.id))
    payload["job_id"] = str(run.id)
    await asyncio.to_thread(celery_app.send_task, "datacore.migration.run", args=[payload])
    await db.refresh(run)
    return _run_out(run)


async def _run(db: Any, eps: dict[UUID, Info], rid: UUID, perm: str) -> MigrationRun:
    r: MigrationRun | None = await db.get(MigrationRun, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found.")
    _, _, stages = await _migration(db, eps, r.migration_id, "migration.read")
    stage = next(s for s in stages if s.id == r.stage_id)
    if perm != "migration.read" and not _can(eps, stage.endpoint_id, perm):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return r


@router.get("/migrations/runs/{rid}")
async def get_run(rid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    eps = await _endpoints(db, principal.actor)
    return _run_out(await _run(db, eps, rid, "migration.read"))


@router.post("/migrations/runs/{rid}/cancel")
async def cancel_run(rid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    """Only a queued run can be cancelled: a running migration is never stopped midway."""
    actor = principal.actor
    eps = await _endpoints(db, actor)
    await _run(db, eps, rid, "migration.run")
    r = await db.get(MigrationRun, rid, with_for_update=True, populate_existing=True)
    assert r is not None
    if r.state != "queued":
        raise refused("Only a queued run can be cancelled; a running one finishes on its own.")
    r.cancel_requested = True
    r.state, r.changed, r.finished_at = "cancelled", "none", datetime.now(UTC)
    await _audit(
        db, actor, "migration.run.cancel", f"migration:{r.migration_id}", {"run_id": str(rid)}
    )
    await db.commit()
    await db.refresh(r)
    return _run_out(r)


@router.post("/migrations/runs/{rid}/mark-interrupted")
async def mark_interrupted(rid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, Any]:
    """For a run whose worker was lost: frees the stage and records that what the database
    holds is unknown, so a person checks it before anything else runs there."""
    actor = principal.actor
    eps = await _endpoints(db, actor)
    await _run(db, eps, rid, "migration.run")
    r = await db.get(MigrationRun, rid, with_for_update=True, populate_existing=True)
    assert r is not None
    if not _stuck(r):
        raise refused("Only a run still marked running long after any statement could finish.")
    r.state, r.changed, r.finished_at = "interrupted", "unknown", datetime.now(UTC)
    r.error = "Marked interrupted by a person: check the database before running anything else."
    await _audit(
        db, actor, "migration.run.interrupted", f"migration:{r.migration_id}", {"run_id": str(rid)}
    )
    await db.commit()
    await db.refresh(r)
    return _run_out(r)


@router.get("/migrations/tracks/{tid}/runs")
async def track_history(tid: UUID, principal: PrincipalDep, db: DbDep) -> list[dict[str, Any]]:
    eps = await _endpoints(db, principal.actor)
    _, stages = await _track(db, eps, tid, "migration.read")
    versions = dict(
        (
            await db.execute(
                select(Migration.id, Migration.version).where(Migration.track_id == tid)
            )
        ).all()
    )
    labels = {
        s.id: f"{s.position + 1}. {_stage_out(s, eps)['label']} · {s.database}" for s in stages
    }
    runs = list(reversed(await _runs(db, tid)))[:200]
    return [
        {**_run_out(r), "version": versions.get(r.migration_id), "stage": labels.get(r.stage_id)}
        for r in runs
    ]


# ---------------------------------------------------------------- schema comparison


class Side(BaseModel):
    endpoint_id: UUID
    database: str | None = Field(default=None, max_length=128)


class CompareIn(BaseModel):
    a: Side
    b: Side


@router.post("/migrations/compare")
async def compare(
    body: CompareIn, response: Response, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Read-only: the tables of two databases of one engine and how they differ."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    eps = await _endpoints(db, actor)
    sides = []
    for s in (body.a, body.b):
        e = eps.get(s.endpoint_id)
        if e is None or "migration.read" not in e.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
        if not e.active:
            raise refused(f"{e.label} is disabled or archived.")
        sides.append((e, (s.database or "").strip() or _default_db(e.engine, e.database)))
    if sides[0][0].engine != sides[1][0].engine:
        raise refused("Both sides must use the same engine.")
    await db.rollback()
    a, b = await asyncio.gather(
        *(
            ask_worker(
                settings,
                "datacore.migration.schema",
                _payload(actor, endpoint_id=str(e.id), database=d),
                "migration.read",
                wait=60,
            )
            for e, d in sides
        )
    )
    return {
        "a": {"label": sides[0][0].label, "database": sides[0][1]},
        "b": {"label": sides[1][0].label, "database": sides[1][1]},
        **checks.diff(a["tables"], b["tables"]),
    }
