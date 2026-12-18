"""Self-service account endpoints and public invitation/reset endpoints (Phase 2c)."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.auth import LimiterDep
from app.api.employees import ActivityRow, SessionRow, activity_rows, session_rows
from app.auth.deps import DbDep, PrincipalDep, SettingsDep, client_ip, reject_cross_site
from app.auth.passwords import MAX_LENGTH, PasswordPolicyError
from app.core.config import Settings
from app.core.ratelimit import RateLimiter, RateLimitUnavailable
from app.modules.employees import admin

router = APIRouter(tags=["account"])


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=128)


class TokenPasswordIn(TokenIn):
    password: str = Field(min_length=1, max_length=MAX_LENGTH * 2)


class TokenInfo(BaseModel):
    email: str
    display_name: str


class ForgotIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=MAX_LENGTH * 2)
    new_password: str = Field(min_length=1, max_length=MAX_LENGTH * 2)


def _refuse(message: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, {"code": "refused", "message": message})


async def _limit(
    limiter: RateLimiter,
    settings: Settings,
    request: Request,
    bucket: str,
    key: str | None = None,
    limit: int | None = None,
) -> None:
    reject_cross_site(request)
    try:
        ok = await limiter.hit(
            bucket,
            key or client_ip(request) or "unknown",
            limit or settings.login_rate_per_ip,
            settings.login_rate_window_seconds,
        )
    except RateLimitUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Try again later.") from None
    if not ok:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again later."
        )


# ---- Public (token-based) -----------------------------------------------------------


@router.post("/auth/invitations/inspect", response_model=TokenInfo)
async def inspect_invite(
    body: TokenIn, request: Request, db: DbDep, settings: SettingsDep, limiter: LimiterDep
) -> TokenInfo:
    await _limit(limiter, settings, request, "token-ip")
    emp = await admin.inspect_token(db, body.token, "invite")
    if emp is None:
        raise _refuse("This invitation link is invalid or has expired.")
    return TokenInfo(email=emp.email, display_name=emp.display_name)


@router.post("/auth/invitations/accept", status_code=204)
async def accept_invite(
    body: TokenPasswordIn, request: Request, db: DbDep, settings: SettingsDep, limiter: LimiterDep
) -> None:
    await _limit(limiter, settings, request, "token-ip")
    try:
        await admin.accept_invite(db, body.token, body.password)
    except PasswordPolicyError as exc:
        raise _refuse(str(exc)) from None
    except admin.EmployeeError as exc:
        raise _refuse(exc.message) from None


@router.post("/auth/password/forgot", status_code=202)
async def forgot_password(
    body: ForgotIn, request: Request, db: DbDep, settings: SettingsDep, limiter: LimiterDep
) -> dict[str, str]:
    await _limit(limiter, settings, request, "forgot-ip")
    await _limit(
        limiter,
        settings,
        request,
        "forgot-acct",
        body.email.strip().lower()[:320],
        settings.login_rate_per_account,
    )
    await admin.request_reset(db, settings, body.email)
    # Same answer whether or not the account exists.
    return {"status": "If that account exists, a reset link has been sent."}


@router.post("/auth/password/inspect", response_model=TokenInfo)
async def inspect_reset(
    body: TokenIn, request: Request, db: DbDep, settings: SettingsDep, limiter: LimiterDep
) -> TokenInfo:
    await _limit(limiter, settings, request, "token-ip")
    emp = await admin.inspect_token(db, body.token, "reset")
    if emp is None:
        raise _refuse("This reset link is invalid or has expired.")
    return TokenInfo(email=emp.email, display_name=emp.display_name)


@router.post("/auth/password/reset", status_code=204)
async def reset_password(
    body: TokenPasswordIn, request: Request, db: DbDep, settings: SettingsDep, limiter: LimiterDep
) -> None:
    await _limit(limiter, settings, request, "token-ip")
    try:
        await admin.complete_reset(db, body.token, body.password)
    except PasswordPolicyError as exc:
        raise _refuse(str(exc)) from None
    except admin.EmployeeError as exc:
        raise _refuse(exc.message) from None


# ---- Signed-in self-service ---------------------------------------------------------


@router.post("/auth/password/change", status_code=204)
async def change_password(
    body: ChangePasswordIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> None:
    try:
        await admin.change_password(
            db, settings, principal.employee, principal.session.id,
            body.current_password, body.new_password,
        )  # fmt: skip
    except PasswordPolicyError as exc:
        raise _refuse(str(exc)) from None
    except admin.EmployeeError as exc:
        raise _refuse(exc.message) from None


@router.get("/auth/sessions", response_model=list[SessionRow])
async def my_sessions(principal: PrincipalDep, db: DbDep) -> list[SessionRow]:
    return session_rows(
        await admin.list_sessions(db, principal.employee.id), current=principal.session.id
    )


@router.post("/auth/sessions/{session_id}/revoke", status_code=204)
async def revoke_my_session(session_id: UUID, principal: PrincipalDep, db: DbDep) -> None:
    try:
        await admin.revoke_own_session(db, principal.employee, session_id)
    except admin.EmployeeError as exc:
        raise _refuse(exc.message) from None


@router.get("/auth/activity", response_model=list[ActivityRow])
async def my_activity(principal: PrincipalDep, db: DbDep) -> list[ActivityRow]:
    return activity_rows(await admin.activity(db, principal.employee.id))
