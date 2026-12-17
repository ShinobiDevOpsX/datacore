"""Authentication endpoints: local password login, session info, logout (Phases 2a/2b)."""

import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.auth import mfa, service
from app.auth.deps import AnyPrincipalDep, DbDep, SettingsDep, client_ip, reject_cross_site
from app.auth.models import AuthSession
from app.auth.passwords import MAX_LENGTH
from app.auth.tokens import csrf_token_for
from app.core.config import Settings
from app.core.ratelimit import RateLimiter, RateLimitUnavailable, redis_client
from app.modules.access import service as access
from app.modules.access.authz import Actor
from app.modules.employees.models import Employee

router = APIRouter(prefix="/auth", tags=["auth"])
log = logging.getLogger("datacore.auth")

GENERIC_FAILURE = "Invalid email or password."


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=MAX_LENGTH * 2)


class EmployeeOut(BaseModel):
    id: UUID
    email: str
    display_name: str


class MfaOut(BaseModel):
    # complete: signed in. verify: enter a second factor. enroll: set one up first.
    state: Literal["complete", "verify", "enroll"]
    required: bool
    totp: bool
    passkeys: int
    recovery_remaining: int


class SessionOut(BaseModel):
    employee: EmployeeOut
    csrf_token: str
    mfa: MfaOut
    # Org-level permissions, for showing/hiding UI only. The server checks every request.
    permissions: list[str]


def _limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        settings: Settings = request.app.state.settings
        limiter = RateLimiter(redis_client(settings.redis_dsn()))
        request.app.state.rate_limiter = limiter
    return limiter


LimiterDep = Annotated[RateLimiter, Depends(_limiter)]


def client_state(settings: Settings, sess: AuthSession) -> Literal["complete", "verify", "enroll"]:
    if service.is_fully_authenticated(settings, sess):
        return "complete"
    return "verify" if sess.mfa_state == "verify" else "enroll"


async def session_out(
    db: DbDep, settings: Settings, emp: Employee, sess: AuthSession
) -> SessionOut:
    st = await mfa.status(db, emp.id)
    state = client_state(settings, sess)
    perms = (
        await access.org_permissions(db, Actor(id=emp.id, kind="employee"))
        if state == "complete"
        else []
    )
    return SessionOut(
        permissions=perms,
        employee=EmployeeOut(id=emp.id, email=emp.email, display_name=emp.display_name),
        csrf_token=csrf_token_for(settings.secret_key.get_secret_value(), sess.token_hash),
        mfa=MfaOut(
            state=state,
            required=settings.mfa_required,
            totp=st.totp,
            passkeys=st.passkeys,
            recovery_remaining=st.recovery_remaining,
        ),
    )


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_absolute_hours * 3600,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )


@router.post("/login", response_model=SessionOut)
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> SessionOut:
    reject_cross_site(request)
    ip = client_ip(request)
    account_key = body.email.strip().lower()[:320]
    try:
        within_ip = await limiter.hit(
            "login-ip",
            ip or "unknown",
            settings.login_rate_per_ip,
            settings.login_rate_window_seconds,
        )
        within_acct = await limiter.hit(
            "login-acct",
            account_key,
            settings.login_rate_per_account,
            settings.login_rate_window_seconds,
        )
    except RateLimitUnavailable:
        log.warning("login_rate_limiter_unavailable")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Try again later.") from None
    if not (within_ip and within_acct):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again later."
        )

    result = await service.login(
        db,
        settings,
        email=body.email,
        password=body.password,
        ip=ip,
        user_agent=request.headers.get("user-agent"),
    )
    if result.failure is not None or result.employee is None or result.token is None:
        # Same response for unknown account, wrong password, disabled or locked.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, GENERIC_FAILURE)

    set_session_cookie(response, settings, result.token)
    principal = await service.resolve_session(db, settings, result.token)
    assert principal is not None
    return await session_out(db, settings, principal.employee, principal.session)


@router.get("/me", response_model=SessionOut)
async def me(principal: AnyPrincipalDep, db: DbDep, settings: SettingsDep) -> SessionOut:
    return await session_out(db, settings, principal.employee, principal.session)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(principal: AnyPrincipalDep, db: DbDep, settings: SettingsDep) -> Response:
    await service.logout(db, principal)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return response
