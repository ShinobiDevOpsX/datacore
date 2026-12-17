"""Employee and access administration (Phase 2c). Permission checks live in the services;
every route here also requires a fully authenticated session (PrincipalDep)."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.auth.deps import DbDep, PrincipalDep, SettingsDep
from app.modules.access import service as access
from app.modules.access.catalog import PERMISSIONS
from app.modules.audit.models import AuditEvent
from app.modules.employees import admin
from app.modules.employees.models import Employee
from app.modules.environments import service as envs

router = APIRouter(tags=["employees"])


class EmployeeRow(BaseModel):
    id: UUID
    email: str
    display_name: str
    status: str
    roles: list[str]
    mfa_enabled: bool
    locked: bool
    last_login_at: datetime | None
    created_at: datetime


class EmployeeDetail(BaseModel):
    id: UUID
    email: str
    display_name: str
    status: str
    locked_until: datetime | None
    locked: bool
    last_login_at: datetime | None
    created_at: datetime


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    role: str | None = Field(default=None, max_length=64)


class LinkOut(BaseModel):
    employee_id: UUID
    delivered: bool
    # Present only when no email was sent. Shown once; hand it to the employee directly.
    link: str | None


class UpdateIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)


class ScopeIn(BaseModel):
    level: Literal["environment", "cluster", "endpoint"]
    id: UUID


class GrantIn(BaseModel):
    role: str | None = Field(default=None, max_length=64)
    permission: str | None = Field(default=None, max_length=128)
    effect: Literal["allow", "deny"] = "allow"
    # None = organization-wide.
    scope: ScopeIn | None = None


class GrantOut(BaseModel):
    id: UUID
    role_key: str | None
    role_name: str | None
    permission: str | None
    effect: str
    scope_path: str
    scope_label: str


class RoleOut(BaseModel):
    key: str
    name: str
    description: str
    built_in: bool
    mfa_required: bool
    permissions: list[str]


class PermissionOut(BaseModel):
    key: str
    description: str


class SessionRow(BaseModel):
    id: UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str | None
    user_agent: str | None
    mfa_state: str
    current: bool = False


class ActivityRow(BaseModel):
    id: int
    occurred_at: datetime
    action: str
    outcome: str
    actor_id: UUID | None
    actor_kind: str
    detail: dict[str, Any] | None


def _bad(exc: admin.EmployeeError | access.AccessError | envs.EnvError) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, {"code": "refused", "message": exc.message})


def _detail(e: Employee) -> EmployeeDetail:
    return EmployeeDetail(
        id=e.id,
        email=e.email,
        display_name=e.display_name,
        status=e.status,
        locked_until=e.locked_until,
        locked=bool(e.locked_until and e.locked_until > datetime.now(UTC)),
        last_login_at=e.last_login_at,
        created_at=e.created_at,
    )


def _link(r: admin.LinkResult) -> LinkOut:
    return LinkOut(employee_id=r.employee.id, delivered=r.delivered, link=r.link)


def activity_rows(events: list[AuditEvent]) -> list[ActivityRow]:
    return [
        ActivityRow(
            id=e.id,
            occurred_at=e.occurred_at,
            action=e.action,
            outcome=e.outcome,
            actor_id=e.actor_id,
            actor_kind=e.actor_kind,
            detail=e.detail,
        )
        for e in events
    ]


def session_rows(sessions: list[Any], current: UUID | None = None) -> list[SessionRow]:
    return [
        SessionRow(
            id=s.id,
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            expires_at=s.expires_at,
            ip=str(s.ip) if s.ip else None,
            user_agent=s.user_agent,
            mfa_state=s.mfa_state,
            current=s.id == current,
        )
        for s in sessions
    ]


# ---- Catalog ------------------------------------------------------------------------


@router.get("/roles", response_model=list[RoleOut])
async def roles(principal: PrincipalDep, db: DbDep) -> list[RoleOut]:
    await access.check(db, principal.actor, "employee.read")
    return [
        RoleOut(
            key=r.key,
            name=r.name,
            description=r.description,
            built_in=r.built_in,
            mfa_required=r.mfa_required,
            permissions=perms,
        )
        for r, perms in await access.list_roles(db)
    ]


@router.get("/permissions", response_model=list[PermissionOut])
async def permissions(principal: PrincipalDep, db: DbDep) -> list[PermissionOut]:
    await access.check(db, principal.actor, "employee.read")
    return [PermissionOut(key=p.key, description=p.description) for p in PERMISSIONS.values()]


# ---- Employees ----------------------------------------------------------------------


@router.get("/employees", response_model=list[EmployeeRow])
async def list_employees(principal: PrincipalDep, db: DbDep) -> list[EmployeeRow]:
    return [
        EmployeeRow(
            id=s.employee.id,
            email=s.employee.email,
            display_name=s.employee.display_name,
            status=s.employee.status,
            roles=s.roles,
            mfa_enabled=s.mfa_enabled,
            locked=s.locked,
            last_login_at=s.employee.last_login_at,
            created_at=s.employee.created_at,
        )
        for s in await admin.list_employees(db, principal.actor)
    ]


@router.post("/employees", response_model=LinkOut, status_code=status.HTTP_201_CREATED)
async def invite(
    body: InviteIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> LinkOut:
    try:
        result = await admin.invite(
            db,
            settings,
            principal.actor,
            email=body.email,
            display_name=body.display_name,
            role_key=body.role,
        )
    except admin.EmployeeError as exc:
        raise _bad(exc) from None
    return _link(result)


async def _get(db: DbDep, principal: PrincipalDep, employee_id: UUID) -> Employee:
    await access.check(db, principal.actor, "employee.read")
    try:
        return await admin.get_employee(db, employee_id)
    except admin.EmployeeError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Employee not found.") from None


@router.get("/employees/{employee_id}", response_model=EmployeeDetail)
async def get_employee(employee_id: UUID, principal: PrincipalDep, db: DbDep) -> EmployeeDetail:
    return _detail(await _get(db, principal, employee_id))


@router.patch("/employees/{employee_id}", response_model=EmployeeDetail)
async def update_employee(
    employee_id: UUID, body: UpdateIn, principal: PrincipalDep, db: DbDep
) -> EmployeeDetail:
    try:
        return _detail(
            await admin.update_details(db, principal.actor, employee_id, body.display_name)
        )
    except admin.EmployeeError as exc:
        raise _bad(exc) from None


def _action(name: str) -> Any:
    """POST /employees/{id}/<name> → admin.<fn>; all return the employee detail."""

    async def handler(employee_id: UUID, principal: PrincipalDep, db: DbDep) -> EmployeeDetail:
        try:
            if name == "disable":
                emp = await admin.set_active(db, principal.actor, employee_id, False)
            elif name == "enable":
                emp = await admin.set_active(db, principal.actor, employee_id, True)
            elif name == "unlock":
                emp = await admin.unlock(db, principal.actor, employee_id)
            else:
                emp = await admin.reset_mfa(db, principal.actor, employee_id)
        except admin.EmployeeError as exc:
            raise _bad(exc) from None
        return _detail(emp)

    return handler


for _name, _path in (
    ("disable", "disable"),
    ("enable", "enable"),
    ("unlock", "unlock"),
    ("mfa_reset", "mfa/reset"),
):
    router.add_api_route(
        f"/employees/{{employee_id}}/{_path}",
        _action(_name),
        methods=["POST"],
        response_model=EmployeeDetail,
        name=f"employee_{_name}",
    )


@router.post("/employees/{employee_id}/invite/resend", response_model=LinkOut)
async def resend_invite(
    employee_id: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> LinkOut:
    try:
        return _link(await admin.resend_invite(db, settings, principal.actor, employee_id))
    except admin.EmployeeError as exc:
        raise _bad(exc) from None


@router.post("/employees/{employee_id}/password-reset", response_model=LinkOut)
async def issue_reset(
    employee_id: UUID, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> LinkOut:
    try:
        return _link(await admin.issue_reset(db, settings, principal.actor, employee_id))
    except admin.EmployeeError as exc:
        raise _bad(exc) from None


@router.get("/employees/{employee_id}/sessions", response_model=list[SessionRow])
async def employee_sessions(
    employee_id: UUID, principal: PrincipalDep, db: DbDep
) -> list[SessionRow]:
    emp = await _get(db, principal, employee_id)
    return session_rows(await admin.list_sessions(db, emp.id))


@router.post("/employees/{employee_id}/sessions/revoke")
async def revoke_employee_sessions(
    employee_id: UUID, principal: PrincipalDep, db: DbDep
) -> dict[str, int]:
    try:
        return {"revoked": await admin.admin_revoke_sessions(db, principal.actor, employee_id)}
    except admin.EmployeeError as exc:
        raise _bad(exc) from None


@router.get("/employees/{employee_id}/activity", response_model=list[ActivityRow])
async def employee_activity(
    employee_id: UUID, principal: PrincipalDep, db: DbDep
) -> list[ActivityRow]:
    emp = await _get(db, principal, employee_id)
    await access.check(db, principal.actor, "audit.read")
    return activity_rows(await admin.activity(db, emp.id))


# ---- Grants -------------------------------------------------------------------------


@router.get("/employees/{employee_id}/grants", response_model=list[GrantOut])
async def grants(employee_id: UUID, principal: PrincipalDep, db: DbDep) -> list[GrantOut]:
    emp = await _get(db, principal, employee_id)
    return await _grant_rows(db, await access.list_grants(db, emp.id))


async def _grant_rows(db: DbDep, views: list[access.GrantView]) -> list[GrantOut]:
    labels = await envs.scope_labels(db, [g.scope_path for g in views])
    return [GrantOut(**g.__dict__, scope_label=labels[g.scope_path]) for g in views]


@router.post("/employees/{employee_id}/grants", response_model=GrantOut, status_code=201)
async def add_grant(
    employee_id: UUID, body: GrantIn, principal: PrincipalDep, db: DbDep
) -> GrantOut:
    emp = await _get(db, principal, employee_id)
    try:
        # The full scope path is rebuilt from IDs looked up server-side.
        scope = (
            await envs.resolve_scope(db, body.scope.level, body.scope.id)
            if body.scope
            else access.ORG_SCOPE
        )
        grant = await access.add_grant(
            db,
            principal.actor,
            emp,
            role_key=body.role,
            permission=body.permission,
            effect=body.effect,
            scope=scope,
        )
    except (access.AccessError, envs.EnvError) as exc:
        raise _bad(exc) from None
    views = [g for g in await access.list_grants(db, emp.id) if g.id == grant.id]
    return (await _grant_rows(db, views))[0]


@router.post("/employees/{employee_id}/grants/{grant_id}/revoke", status_code=204)
async def revoke_grant(
    employee_id: UUID, grant_id: UUID, principal: PrincipalDep, db: DbDep
) -> None:
    emp = await _get(db, principal, employee_id)
    try:
        await access.revoke_grant(db, principal.actor, emp, grant_id)
    except access.AccessError as exc:
        raise _bad(exc) from None
