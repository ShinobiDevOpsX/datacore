"""First-run setup endpoints (D-113). Public by design: they work only while no employee
exists, and creating the admin needs the one-time code issued on the server."""

import logging

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.api.auth import LimiterDep, SessionOut, session_out, set_session_cookie
from app.auth import service
from app.auth import setup as setup_service
from app.auth.deps import DbDep, SettingsDep, client_ip, reject_cross_site
from app.auth.passwords import MAX_LENGTH, PasswordPolicyError
from app.core.ratelimit import RateLimitUnavailable

router = APIRouter(prefix="/setup", tags=["setup"])
log = logging.getLogger("datacore.setup")

CLOSED = "Setup is already complete. Sign in instead."
BAD_CODE = (
    "The setup code is wrong or has expired. Run the setup-code command on the server "
    "for a new one."
)


class SetupStatusOut(BaseModel):
    required: bool


class SetupIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=MAX_LENGTH * 2)


@router.get("/status", response_model=SetupStatusOut)
async def setup_status(db: DbDep) -> SetupStatusOut:
    return SetupStatusOut(required=await setup_service.setup_required(db))


@router.post("", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def complete_setup(
    body: SetupIn,
    request: Request,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> SessionOut:
    reject_cross_site(request)
    ip = client_ip(request)
    try:
        within = await limiter.hit(
            "setup-ip",
            ip or "unknown",
            settings.login_rate_per_ip,
            settings.login_rate_window_seconds,
        )
    except RateLimitUnavailable:
        log.warning("setup_rate_limiter_unavailable")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Try again later.") from None
    if not within:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again later."
        )

    try:
        await setup_service.complete_setup(
            db,
            code=body.code,
            email=body.email,
            display_name=body.display_name,
            password=body.password,
            ip=ip,
        )
    except setup_service.SetupClosed:
        raise HTTPException(status.HTTP_409_CONFLICT, CLOSED) from None
    except setup_service.SetupCodeInvalid:
        raise HTTPException(status.HTTP_403_FORBIDDEN, BAD_CODE) from None
    except PasswordPolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid email address."
        ) from None

    # Sign the new admin in; the normal two-factor enrolment follows.
    result = await service.login(
        db,
        settings,
        email=body.email,
        password=body.password,
        ip=ip,
        user_agent=request.headers.get("user-agent"),
    )
    if result.token is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Sign in failed.")
    set_session_cookie(response, settings, result.token)
    principal = await service.resolve_session(db, settings, result.token)
    assert principal is not None
    log.info("setup_complete")
    return await session_out(db, settings, principal.employee, principal.session)
