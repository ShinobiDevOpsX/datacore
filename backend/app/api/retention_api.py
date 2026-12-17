"""Retention overview, partition lifecycle (Phase 11a, D-086), saved policies and Redis key
expiry (Phase 11b, D-088).

Reads need `retention.read` on the endpoint; changes need `retention.manage`, a typed
confirmation, the management login and, where the environment's policy says so, an approved
request (Phase 13c, D-099). Workers re-check
everything and re-plan before touching a partition. ClickHouse TTLs, Kafka retention and
Redis key TTLs keep their own screens (Phases 5b, 7b, 6b); this module links to them."""

from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.adapters.redis_retention import KEY_CAP, MATCH_MAX, TTL_MAX, TTL_MIN
from app.adapters.retention import CREATE_MAX, MAX_PARTITIONS
from app.api.engines import approval_gate, approval_needed, ask_worker, refused
from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.core.logging import request_id_var
from app.modules.approvals import service as approvals
from app.modules.approvals.plans import policy_kind, policy_plan, retention_kind, retention_plan
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.employees.models import Employee
from app.modules.environments import service as envs
from app.modules.environments.models import Environment
from app.modules.retention.models import RetentionPolicy, RetentionPolicyRun
from app.modules.retention.runner import cutoff_for

router = APIRouter(tags=["retention"])

ENGINES = ("postgresql", "clickhouse", "redis", "kafka", "redpanda")
PARTITIONED = ("postgresql", "clickhouse")
PREFIX = {"postgresql": "pg", "clickhouse": "ch", "redis": "redis"}
_PERMS = ("retention.read", "retention.manage", "kafka.read")
WAIT_READ = 60
WAIT_CHANGE = 600  # up to 50 partitions, each waiting at most a few seconds for its lock


class RetentionEndpoint(BaseModel):
    id: UUID
    environment_id: UUID
    label: str
    engine: str
    database: str | None
    is_production: bool
    has_manage_login: bool
    active: bool
    can_manage: bool
    can_read_kafka: bool


async def _endpoints(db: Any, actor: Any) -> dict[UUID, RetentionEndpoint]:
    rows = await envs.list_endpoints(db, actor, engine=ENGINES, permissions=_PERMS)
    return {
        r.endpoint.id: RetentionEndpoint(
            id=r.endpoint.id,
            environment_id=r.environment.id,
            label=f"{r.environment.name} / {r.cluster.name} / {r.endpoint.name}",
            engine=r.cluster.engine,
            database=r.endpoint.database,
            is_production=r.environment.is_production,
            has_manage_login=r.endpoint.manage_username is not None,
            active=r.effective_status == "active",
            can_manage="retention.manage" in r.permissions,
            can_read_kafka="kafka.read" in r.permissions,
        )
        for r in rows
        if "retention.read" in r.permissions
    }


@router.get("/retention/endpoints", response_model=list[RetentionEndpoint])
async def retention_endpoints(principal: PrincipalDep, db: DbDep) -> list[RetentionEndpoint]:
    eps = await _endpoints(db, principal.actor)
    return sorted(eps.values(), key=lambda e: (e.engine, e.label))


async def _endpoint(
    db: Any, actor: Any, eid: UUID, manage: bool, engines: tuple[str, ...] = PARTITIONED
) -> RetentionEndpoint:
    e = (await _endpoints(db, actor)).get(eid)
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    if e.engine not in engines:
        raise refused(
            "Partition lifecycle is for PostgreSQL and ClickHouse endpoints."
            if engines == PARTITIONED
            else "This is for Redis endpoints."
        )
    if manage and not e.can_manage:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    if not e.active:
        raise refused("Endpoint is disabled or archived.")
    if manage and not e.has_manage_login:
        raise refused("This endpoint has no management login, which retention changes need.")
    return e


class Approval(BaseModel):
    """Where a policy requires approval: a reason requests it, an approved request's id runs it."""

    reason: str | None = Field(default=None, min_length=5, max_length=1000)
    approval_id: UUID | None = None


async def _gate(
    db: Any, actor: Any, settings: Any, response: Response, e: RetentionEndpoint, op: str,
    fields: dict[str, Any], summary: str, body: Approval,
) -> dict[str, Any] | None:  # fmt: skip
    """None: go ahead (the approval id, if any, is in `fields`). A dict: the request was filed."""
    full = f"{PREFIX[e.engine]}_{op}"
    gate = await approval_gate(
        db, actor, settings, response, env=await db.get(Environment, e.environment_id),
        endpoint_id=e.id, kind=retention_kind(full, fields.get("action")),
        plan=retention_plan(full, fields), target=e.label, summary=summary[:300],
        reason=body.reason, approval_id=body.approval_id,
    )  # fmt: skip
    if isinstance(gate, dict):
        return gate
    if gate is not None:
        fields["approval_id"] = str(gate)
    return None


def _payload(actor: Any, e: RetentionEndpoint, op: str, **extra: Any) -> dict[str, Any]:
    prefix = PREFIX[e.engine]
    return {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        "endpoint_id": str(e.id),
        "op": f"{prefix}_{op}",
        **{k: v for k, v in extra.items() if v is not None},
    }


class TablesIn(BaseModel):
    database: str | None = Field(default=None, max_length=128)


@router.post("/retention/endpoints/{eid}/tables")
async def tables(
    eid: UUID, body: TablesIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor  # read before the session is released below
    e = await _endpoint(db, actor, eid, manage=False)
    await db.rollback()
    return await ask_worker(
        settings, "datacore.retention.read",
        _payload(actor, e, "list", database=body.database), "retention.read", WAIT_READ,
    )  # fmt: skip


class TableIn(TablesIn):
    schema_name: str | None = Field(default=None, max_length=128)
    table: str = Field(min_length=1, max_length=256)


class PreviewIn(TableIn):
    cutoff: str | None = Field(default=None, max_length=10)


@router.post("/retention/endpoints/{eid}/preview")
async def preview(
    eid: UUID, body: PreviewIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Partitions of one table, each with whether it may be archived or dropped for the
    cutoff, and why not."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor  # read before the session is released below
    e = await _endpoint(db, actor, eid, manage=False)
    _schema_rule(e, body)
    await db.rollback()
    out = await ask_worker(
        settings, "datacore.retention.read",
        _payload(actor, e, "preview", **body.model_dump()), "retention.read", WAIT_READ,
    )  # fmt: skip
    out["confirm"] = confirm_phrase(body.table)
    out["confirm_drop"] = confirm_phrase(body.table, "drop")
    return out


def _schema_rule(e: RetentionEndpoint, body: TableIn) -> None:
    if e.engine == "postgresql" and not body.schema_name:
        raise refused("A schema is required for PostgreSQL tables.")


def confirm_phrase(table: str, action: str = "archive") -> str:
    return f"drop {table}" if action == "drop" else table


class ApplyIn(PreviewIn, Approval):
    action: Literal["archive", "drop"]
    partitions: list[str] = Field(min_length=1, max_length=MAX_PARTITIONS)
    confirm: str = Field(max_length=300)


@router.post("/retention/endpoints/{eid}/apply")
async def apply(
    eid: UUID, body: ApplyIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Archives (detaches) or drops the chosen partitions. The worker re-plans with the same
    cutoff and refuses any partition that is no longer eligible."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor  # read before the session is released below
    e = await _endpoint(db, actor, eid, manage=True)
    _schema_rule(e, body)
    if not body.cutoff:
        raise refused("Choose a cutoff.")
    fields = body.model_dump(exclude={"confirm", "reason", "approval_id"})
    verb = "Drop" if body.action == "drop" else "Archive"
    summary = f"{verb} {len(body.partitions)} partition(s) of {body.table} older than {body.cutoff}"
    if filed := await _gate(db, actor, settings, response, e, "apply", fields, summary, body):
        return filed
    want = confirm_phrase(body.table, body.action)
    if body.confirm.strip() != want:
        raise refused(f"Type “{want}” to confirm.")
    await db.rollback()
    return await ask_worker(
        settings, "datacore.retention.change", _payload(actor, e, "apply", **fields),
        "retention.manage", WAIT_CHANGE,
    )  # fmt: skip


class CreateIn(TableIn, Approval):
    interval: Literal["day", "week", "month"]
    count: int = Field(ge=1, le=CREATE_MAX)


@router.post("/retention/endpoints/{eid}/upcoming")
async def upcoming(
    eid: UUID, body: CreateIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """The PostgreSQL partitions that `create` would add (nothing is changed)."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor  # read before the session is released below
    e = await _endpoint(db, actor, eid, manage=False)
    _pg_only(e, body)
    await db.rollback()
    fields = body.model_dump(exclude={"reason", "approval_id"})
    return await ask_worker(
        settings, "datacore.retention.read",
        _payload(actor, e, "upcoming", **fields), "retention.read", WAIT_READ,
    )  # fmt: skip


def _pg_only(e: RetentionEndpoint, body: TableIn) -> None:
    if e.engine != "postgresql":
        raise refused("Creating partitions is for PostgreSQL tables.")
    _schema_rule(e, body)


@router.post("/retention/endpoints/{eid}/create")
async def create(
    eid: UUID, body: CreateIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Creates the next PostgreSQL range partitions after the newest one."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor  # read before the session is released below
    e = await _endpoint(db, actor, eid, manage=True)
    _pg_only(e, body)
    fields = body.model_dump(exclude={"reason", "approval_id"})
    summary = f"Create {body.count} {body.interval} partition(s) of {body.table}"
    if filed := await _gate(db, actor, settings, response, e, "create", fields, summary, body):
        return filed
    await db.rollback()
    return await ask_worker(
        settings, "datacore.retention.change", _payload(actor, e, "create", **fields),
        "retention.manage", WAIT_CHANGE,
    )  # fmt: skip


# ---------------------------------------------------------------- Redis key expiry (11b)

_REDIS = ("redis",)


class RedisCoverageIn(BaseModel):
    db: int = Field(default=0, ge=0, le=255)
    match: str = Field(default="*", min_length=1, max_length=MATCH_MAX)
    separator: str = Field(default=":", min_length=1, max_length=1)


@router.post("/retention/endpoints/{eid}/redis/coverage")
async def redis_coverage(
    eid: UUID, body: RedisCoverageIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Keys with and without a TTL by prefix (at most 10,000 keys read, bounded SCAN)."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    e = await _endpoint(db, actor, eid, manage=False, engines=_REDIS)
    await db.rollback()
    fields = {"redis_db": body.db, "match": body.match, "separator": body.separator}
    return await ask_worker(
        settings, "datacore.retention.read", _payload(actor, e, "coverage", **fields),
        "retention.read", WAIT_READ,
    )  # fmt: skip


class RedisTtlIn(Approval):
    db: int = Field(default=0, ge=0, le=255)
    match: str = Field(min_length=1, max_length=MATCH_MAX)
    ttl_seconds: int = Field(ge=TTL_MIN, le=TTL_MAX)
    dry_run: bool = True
    confirm: str = Field(default="", max_length=MATCH_MAX + 10)


@router.post("/retention/endpoints/{eid}/redis/ttl")
async def redis_ttl(
    eid: UUID, body: RedisTtlIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Gives keys matching a prefix pattern that have no TTL an expiry (at most 10,000 per
    run). `dry_run` counts them; the real run needs the pattern typed as confirmation."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    e = await _endpoint(db, actor, eid, manage=not body.dry_run, engines=_REDIS)
    fields: dict[str, Any] = {"redis_db": body.db, "match": body.match,
                              "ttl_seconds": body.ttl_seconds}  # fmt: skip
    if not body.dry_run:
        summary = f"Expire keys matching {body.match} without a TTL after {body.ttl_seconds}s"
        if filed := await _gate(db, actor, settings, response, e, "ttl", fields, summary, body):
            return filed
        if body.confirm.strip() != body.match:
            raise refused(f"Type “{body.match}” to confirm.")
    await db.rollback()
    if body.dry_run:
        return await ask_worker(
            settings, "datacore.retention.read", _payload(actor, e, "ttl_preview", **fields),
            "retention.read", WAIT_READ,
        )  # fmt: skip
    return await ask_worker(
        settings, "datacore.retention.change", _payload(actor, e, "ttl", **fields),
        "retention.manage", WAIT_CHANGE,
    )  # fmt: skip


class RedisDeleteIn(Approval):
    db: int = Field(default=0, ge=0, le=255)
    match: str = Field(min_length=1, max_length=MATCH_MAX)
    max_keys: int | None = Field(default=None, ge=1, le=KEY_CAP)
    dry_run: bool = True
    confirm: str = Field(default="", max_length=MATCH_MAX + 10)


def delete_phrase(match: str) -> str:
    return f"delete {match}"


@router.post("/retention/endpoints/{eid}/redis/delete")
async def redis_delete(
    eid: UUID, body: RedisDeleteIn, response: Response, principal: PrincipalDep, db: DbDep,
    settings: SettingsDep,
) -> dict[str, Any]:  # fmt: skip
    """Deletes keys matching a prefix pattern (Phase 13c). `dry_run` counts them and shows
    samples; the real run needs a key limit, the phrase typed as confirmation and, where the
    environment's policy says so, an approved request (dual on production by default)."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    e = await _endpoint(db, actor, eid, manage=not body.dry_run, engines=_REDIS)
    fields: dict[str, Any] = {"redis_db": body.db, "match": body.match,
                              "max_keys": body.max_keys}  # fmt: skip
    if not body.dry_run:
        if body.max_keys is None:
            raise refused("Set the most keys this may delete.")
        summary = f"Delete up to {body.max_keys:,} keys matching {body.match} (db {body.db})"
        if (filed := await _gate(db, actor, settings, response, e, "delete", fields, summary,
                                 body)):  # fmt: skip
            return filed
        want = delete_phrase(body.match)
        if body.confirm.strip() != want:
            raise refused(f"Type “{want}” to confirm.")
    await db.rollback()
    if body.dry_run:
        out = await ask_worker(
            settings, "datacore.retention.read",
            _payload(actor, e, "delete_preview", **fields), "retention.read", WAIT_READ,
        )  # fmt: skip
        out["confirm"] = delete_phrase(body.match)
        return out
    return await ask_worker(
        settings, "datacore.retention.change", _payload(actor, e, "delete", **fields),
        "retention.manage", WAIT_CHANGE,
    )  # fmt: skip


# ---------------------------------------------------------------- policies (11b)


class PolicyRunOut(BaseModel):
    id: UUID
    trigger: str
    state: str
    cutoff: str | None
    planned: int
    done: int
    results: list[dict[str, Any]]
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class PolicyOut(BaseModel):
    id: UUID
    name: str
    endpoint_id: UUID
    endpoint_label: str
    engine: str
    database: str
    schema_name: str | None
    table: str
    keep_days: int
    action: str
    max_partitions: int
    status: str
    paused_reason: str | None
    owner: str | None
    cutoff_today: str
    last_run_at: datetime | None
    last_run: PolicyRunOut | None
    can_manage: bool
    # Phase 13c: the approval the current definition needs here ("single"/"dual"), when it
    # doesn't have one; scheduled runs are refused meanwhile.
    needs_approval: str | None = None


def _run_out(r: RetentionPolicyRun) -> PolicyRunOut:
    return PolicyRunOut(
        id=r.id, trigger=r.trigger, state=r.state, cutoff=r.cutoff, planned=r.planned,
        done=r.done, results=r.results, error=r.error, started_at=r.started_at,
        finished_at=r.finished_at,
    )  # fmt: skip


async def _policy_out(
    db: Any, p: RetentionPolicy, e: RetentionEndpoint, last: RetentionPolicyRun | None = None
) -> PolicyOut:
    owner = await db.get(Employee, p.owner_id)
    return PolicyOut(
        id=p.id, name=p.name, endpoint_id=p.endpoint_id, endpoint_label=e.label,
        engine=p.engine, database=p.database, schema_name=p.schema_name, table=p.table_name,
        keep_days=p.keep_days, action=p.action, max_partitions=p.max_partitions,
        status=p.status, paused_reason=p.paused_reason,
        owner=owner.display_name if owner else None, cutoff_today=cutoff_for(p.keep_days),
        last_run_at=p.last_run_at, last_run=_run_out(last) if last else None,
        can_manage=e.can_manage, needs_approval=await _missing_approval(db, p, e),
    )  # fmt: skip


async def _env(db: Any, e: RetentionEndpoint) -> Environment:
    env = await db.get(Environment, e.environment_id)
    if env is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Endpoint not found.")
    return cast(Environment, env)


async def _policy_mode(db: Any, p: RetentionPolicy, e: RetentionEndpoint) -> tuple[str, Any, str]:
    env = await _env(db, e)
    kind = policy_kind(p.action)
    return kind, env, await approvals.mode_for(db, env, kind)


async def _missing_approval(db: Any, p: RetentionPolicy, e: RetentionEndpoint) -> str | None:
    kind, env, mode = await _policy_mode(db, p, e)
    if mode == "none":
        return None
    sha = approvals.plan_sha256(kind, env.id, p.endpoint_id, policy_plan(p))
    return None if p.approved_sha256 == sha else mode


async def _request_policy_approval(
    db: Any, actor: Any, settings: Any, p: RetentionPolicy, e: RetentionEndpoint, reason: str,
    what: str,
) -> None:  # fmt: skip
    """Pauses the policy and files a request for its definition (D-099)."""
    kind, env, _ = await _policy_mode(db, p, e)
    p.status, p.paused_reason = "paused", "Waiting for approval."
    p.approval_id = p.approved_sha256 = None
    verb = "Drop" if p.action == "drop" else "Archive"
    try:
        req = await approvals.request_approval(
            db, actor, kind=kind, environment_id=env.id, endpoint_id=p.endpoint_id,
            target=e.label, plan=policy_plan(p), reason=reason,
            summary=f"{what} daily policy “{p.name}”: {verb} partitions of {p.table_name}"
            f" older than {p.keep_days} days (at most {p.max_partitions} a run)",
        )  # fmt: skip
    except approvals.ApprovalError as exc:
        await db.rollback()
        raise refused(exc.message) from None
    await db.commit()
    await approvals.notify_approvers(db, settings, req)


async def _audit(
    db: Any, actor: Any, action: str, p: RetentionPolicy, detail: dict[str, Any]
) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action=action,
            outcome="success",
            target=f"retention_policy:{p.id}",
            request_id=request_id_var.get(),
            detail={
                "name": p.name, "endpoint_id": str(p.endpoint_id), "database": p.database,
                "schema": p.schema_name, "table": p.table_name, **detail,
            },
        ),
    )  # fmt: skip


def _settings_of(p: RetentionPolicy) -> dict[str, Any]:
    return {"keep_days": p.keep_days, "action": p.action, "max_partitions": p.max_partitions,
            "status": p.status}  # fmt: skip


@router.get("/retention/policies", response_model=list[PolicyOut])
async def list_policies(principal: PrincipalDep, db: DbDep) -> list[PolicyOut]:
    eps = await _endpoints(db, principal.actor)
    rows = (
        await db.scalars(
            select(RetentionPolicy)
            .where(RetentionPolicy.status != "archived")
            .where(RetentionPolicy.endpoint_id.in_(list(eps)))
            .order_by(RetentionPolicy.name)
        )
    ).all()
    out = []
    for p in rows:
        last = await db.scalar(
            select(RetentionPolicyRun)
            .where(RetentionPolicyRun.policy_id == p.id)
            .order_by(RetentionPolicyRun.started_at.desc())
            .limit(1)
        )
        out.append(await _policy_out(db, p, eps[p.endpoint_id], last))
    return out


class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    endpoint_id: UUID
    database: str | None = Field(default=None, max_length=128)
    schema_name: str | None = Field(default=None, max_length=128)
    table: str = Field(min_length=1, max_length=256)
    keep_days: int = Field(ge=1, le=36500)
    action: Literal["archive", "drop"] = "archive"
    max_partitions: int = Field(default=12, ge=1, le=MAX_PARTITIONS)
    confirm: str = Field(default="", max_length=300)
    reason: str | None = Field(default=None, min_length=5, max_length=1000)


@router.post("/retention/policies", status_code=201)
async def create_policy(
    body: PolicyIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Saves a daily policy after checking the table is managed. Drop policies need
    "drop <table>" typed."""
    actor = principal.actor
    e = await _endpoint(db, actor, body.endpoint_id, manage=True)
    if e.engine == "postgresql" and not body.schema_name:
        raise refused("A schema is required for PostgreSQL tables.")
    if body.action == "drop" and body.confirm.strip() != confirm_phrase(body.table, "drop"):
        raise refused(f"Type “{confirm_phrase(body.table, 'drop')}” to confirm a drop policy.")
    database = (
        body.database or e.database or ("postgres" if e.engine == "postgresql" else "default")
    )
    schema = body.schema_name if e.engine == "postgresql" else None
    clash = await db.scalar(
        select(RetentionPolicy.id)
        .where(RetentionPolicy.status != "archived")
        .where(RetentionPolicy.endpoint_id == e.id)
        .where(RetentionPolicy.database == database)
        .where(RetentionPolicy.table_name == body.table)
        .where(
            RetentionPolicy.schema_name.is_(None)
            if schema is None
            else RetentionPolicy.schema_name == schema
        )
    )
    if clash is not None:
        raise refused("This table already has a policy.")
    kind = policy_kind(body.action)
    mode = await approvals.mode_for(db, await _env(db, e), kind)
    if mode != "none" and not body.reason:
        raise approval_needed(kind, mode)
    await db.rollback()
    plan = await ask_worker(
        settings, "datacore.retention.read",
        _payload(actor, e, "preview", database=database, schema_name=schema, table=body.table,
                 cutoff=cutoff_for(body.keep_days)),
        "retention.read", WAIT_READ,
    )  # fmt: skip
    p = RetentionPolicy(
        id=uuid4(), name=body.name, endpoint_id=e.id, engine=e.engine, database=database,
        schema_name=schema, table_name=body.table, keep_days=body.keep_days,
        action=body.action, max_partitions=body.max_partitions, status="active",
        owner_id=_employee_id(actor),
    )  # fmt: skip
    db.add(p)
    await db.flush()
    await _audit(db, actor, "retention.policy.create", p, _settings_of(p))
    if mode != "none" and body.reason:
        await _request_policy_approval(db, actor, settings, p, e, body.reason, "New")
    await db.commit()
    await db.refresh(p)
    due = sum(1 for x in plan["partitions"] if x["eligible"])
    return {**(await _policy_out(db, p, e)).model_dump(mode="json"), "due_now": due}


def _employee_id(actor: Any) -> UUID:
    if actor.id is None or actor.kind != "employee":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")
    return UUID(str(actor.id))


async def _policy(
    db: Any, actor: Any, pid: UUID, lock: bool = True
) -> tuple[RetentionPolicy, RetentionEndpoint]:
    p = await db.get(RetentionPolicy, pid, with_for_update=lock)
    eps = await _endpoints(db, actor)
    if p is None or p.status == "archived" or p.endpoint_id not in eps:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Policy not found.")
    return p, eps[p.endpoint_id]


def _can_manage(e: RetentionEndpoint) -> None:
    if not e.can_manage:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")


class PolicyPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    keep_days: int | None = Field(default=None, ge=1, le=36500)
    action: Literal["archive", "drop"] | None = None
    max_partitions: int | None = Field(default=None, ge=1, le=MAX_PARTITIONS)
    confirm: str = Field(default="", max_length=300)
    reason: str | None = Field(default=None, min_length=5, max_length=1000)


@router.patch("/retention/policies/{pid}")
async def update_policy(
    pid: UUID, body: PolicyPatch, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> PolicyOut:
    """Edits make the editor the policy's owner. Switching to drop, or keeping less data on a
    drop policy, needs "drop <table>" typed."""
    actor = principal.actor
    p, e = await _policy(db, actor, pid)
    await _endpoint(db, actor, p.endpoint_id, manage=True)
    before = _settings_of(p)
    action = body.action or p.action
    keep = body.keep_days or p.keep_days
    riskier = action == "drop" and (p.action != "drop" or keep < p.keep_days)
    phrase = confirm_phrase(p.table_name, "drop")
    if riskier and body.confirm.strip() != phrase:
        raise refused(f"Type “{phrase}” to confirm.")
    max_parts = body.max_partitions or p.max_partitions
    changed = (keep, action, max_parts) != (p.keep_days, p.action, p.max_partitions)
    kind = policy_kind(action)
    mode = await approvals.mode_for(db, await _env(db, e), kind)
    if changed and mode != "none" and not body.reason:
        raise approval_needed(kind, mode)
    p.name = body.name or p.name
    p.keep_days, p.action = keep, action
    p.max_partitions = body.max_partitions or p.max_partitions
    p.owner_id = _employee_id(actor)
    p.updated_at = datetime.now().astimezone()
    await _audit(
        db, actor, "retention.policy.update", p, {"before": before, "after": _settings_of(p)}
    )
    if changed and mode != "none" and body.reason:
        await _request_policy_approval(db, actor, settings, p, e, body.reason, "Changed")
    await db.commit()
    await db.refresh(p)
    return await _policy_out(db, p, e)


@router.post("/retention/policies/{pid}/pause")
async def pause_policy(pid: UUID, principal: PrincipalDep, db: DbDep) -> PolicyOut:
    actor = principal.actor
    p, e = await _policy(db, actor, pid)
    _can_manage(e)  # pausing is always allowed to managers, whatever the endpoint's state
    if p.status == "active":
        p.status, p.paused_reason = "paused", "Paused by hand."
        p.updated_at = datetime.now().astimezone()
        await _audit(db, actor, "retention.policy.pause", p, {})
        await db.commit()
        await db.refresh(p)
    return await _policy_out(db, p, e)


@router.post("/retention/policies/{pid}/resume")
async def resume_policy(pid: UUID, principal: PrincipalDep, db: DbDep) -> PolicyOut:
    """Resuming makes the resumer the owner whose rights scheduled runs use."""
    actor = principal.actor
    p, e = await _policy(db, actor, pid)
    await _endpoint(db, actor, p.endpoint_id, manage=True)
    if p.status == "paused":
        if (mode := await _missing_approval(db, p, e)) is not None:
            raise refused(
                "This policy's definition isn't approved yet"
                f" ({'two approvals' if mode == 'dual' else 'one approval'} needed here):"
                " activate it from Audit & Approvals once approved."
            )
        p.status, p.paused_reason, p.owner_id = "active", None, _employee_id(actor)
        p.updated_at = datetime.now().astimezone()
        await _audit(db, actor, "retention.policy.resume", p, {})
        await db.commit()
        await db.refresh(p)
    return await _policy_out(db, p, e)


class ActivateIn(BaseModel):
    approval_id: UUID


@router.post("/retention/policies/{pid}/activate")
async def activate_policy(
    pid: UUID, body: ActivateIn, principal: PrincipalDep, db: DbDep
) -> PolicyOut:
    """Uses up an approved request for the policy's current definition and starts it; the
    requester becomes its owner (Phase 13c, D-099)."""
    actor = principal.actor
    p, e = await _policy(db, actor, pid)
    await _endpoint(db, actor, p.endpoint_id, manage=True)
    kind, env, _ = await _policy_mode(db, p, e)
    try:
        req = await approvals.aconsume(
            db, actor, body.approval_id, kind=kind, environment_id=env.id,
            endpoint_id=p.endpoint_id, plan=policy_plan(p),
        )  # fmt: skip
    except approvals.ApprovalError as exc:
        raise refused(exc.message) from None
    p.approval_id, p.approved_sha256 = req.id, req.plan_sha256
    p.status, p.paused_reason, p.owner_id = "active", None, _employee_id(actor)
    p.updated_at = datetime.now().astimezone()
    await _audit(db, actor, "retention.policy.activate", p, {"approval_id": str(req.id)})
    await db.commit()
    await db.refresh(p)
    return await _policy_out(db, p, e)


@router.post("/retention/policies/{pid}/delete")
async def delete_policy(pid: UUID, principal: PrincipalDep, db: DbDep) -> dict[str, bool]:
    """Archives the policy; its runs stay in the audit trail."""
    actor = principal.actor
    p, e = await _policy(db, actor, pid)
    _can_manage(e)
    p.status = "archived"
    p.updated_at = datetime.now().astimezone()
    await _audit(db, actor, "retention.policy.delete", p, {})
    await db.commit()
    return {"ok": True}


@router.post("/retention/policies/{pid}/run")
async def run_policy_now(
    pid: UUID, response: Response, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Runs the policy now with the requester's rights; same plan, limits and checks."""
    response.headers["Cache-Control"] = "no-store"
    actor = principal.actor
    p, _ = await _policy(db, actor, pid, lock=False)
    await _endpoint(db, actor, p.endpoint_id, manage=True)
    payload = {
        "job_id": str(uuid4()), "actor_id": str(actor.id), "actor_kind": actor.kind,
        "request_id": request_id_var.get(), "policy_id": str(p.id),
        "endpoint_id": str(p.endpoint_id),
    }  # fmt: skip
    await db.rollback()
    return await ask_worker(
        settings, "datacore.retention.policy_run", payload, "retention.manage", WAIT_CHANGE
    )


@router.get("/retention/policies/{pid}/runs", response_model=list[PolicyRunOut])
async def policy_runs(pid: UUID, principal: PrincipalDep, db: DbDep) -> list[PolicyRunOut]:
    p, _ = await _policy(db, principal.actor, pid, lock=False)
    rows = (
        await db.scalars(
            select(RetentionPolicyRun)
            .where(RetentionPolicyRun.policy_id == p.id)
            .order_by(RetentionPolicyRun.started_at.desc())
            .limit(50)
        )
    ).all()
    return [_run_out(r) for r in rows]
