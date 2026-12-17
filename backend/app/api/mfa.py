"""MFA endpoints (Phase 2b).

State rules (the security core of this module):
- `verify` sessions (password ok, factor pending) may ONLY verify a factor. They can never
  enrol one, or a stolen password would be enough to plant an attacker's authenticator.
- `enroll` / `optional` sessions may set up a first factor; success upgrades the session.
- Managing existing factors (list, remove, new recovery codes) needs a full session.
"""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.api.auth import LimiterDep, SessionOut, session_out, set_session_cookie
from app.auth import mfa, service
from app.auth.deps import AnyPrincipalDep, DbDep, PrincipalDep, SettingsDep
from app.auth.passwords import verify_password
from app.auth.service import Principal
from app.core.config import Settings
from app.core.ratelimit import RateLimiter, RateLimitUnavailable

router = APIRouter(prefix="/auth/mfa", tags=["mfa"])

_ENROL_STATES = ("enroll", "optional", "complete")


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class CredentialIn(BaseModel):
    credential: dict[str, Any]


class PasskeyRegisterIn(CredentialIn):
    name: str = Field(default="Passkey", max_length=64)


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class TotpSetupOut(BaseModel):
    secret: str
    uri: str
    qr_svg_data_uri: str


class EnrolledOut(BaseModel):
    session: SessionOut
    # Shown once, when they're first created. Never retrievable again.
    recovery_codes: list[str] | None


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class PasskeyOut(BaseModel):
    id: UUID
    name: str
    created_at: str
    last_used_at: str | None


def _refuse(message: str, code: str = "mfa_refused") -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, {"code": code, "message": message})


def _require_state(principal: Principal, allowed: tuple[str, ...]) -> None:
    if principal.session.mfa_state not in allowed:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "mfa_state", "message": "Not allowed at this sign-in step."},
        )


async def _rate_limit(limiter: RateLimiter, settings: Settings, principal: Principal) -> None:
    try:
        ok = await limiter.hit(
            "mfa-acct",
            str(principal.employee.id),
            settings.mfa_rate_per_account,
            settings.login_rate_window_seconds,
        )
    except RateLimitUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Try again later.") from None
    if not ok:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again later."
        )


async def _fail(db: DbDep, settings: Settings, principal: Principal, method: str) -> HTTPException:
    revoked = await mfa.record_failure(db, settings, principal, method)
    if revoked:
        return HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            {"code": "mfa_locked", "message": "Too many failed attempts. Sign in again."},
        )
    return _refuse("That code or passkey wasn't accepted.", "mfa_invalid")


async def _finish(
    db: DbDep,
    settings: Settings,
    principal: Principal,
    response: Response,
    method: str,
    *,
    enrolled: bool,
) -> EnrolledOut:
    """Upgrades a pending session (new token + cookie) and, on first enrolment, issues
    recovery codes. Commits."""
    sess = principal.session
    if sess.mfa_state != "complete":
        token, sess = await service.upgrade_session(db, settings, principal, method=method)
        set_session_cookie(response, settings, token)
    codes = None
    if enrolled and (await mfa.status(db, principal.employee.id)).recovery_remaining == 0:
        codes = await mfa.issue_recovery_codes(db, settings, principal)
    await db.commit()
    return EnrolledOut(
        session=await session_out(db, settings, principal.employee, sess), recovery_codes=codes
    )


# ---- Enrolment ----------------------------------------------------------------------


@router.post("/totp/setup", response_model=TotpSetupOut)
async def totp_setup(principal: AnyPrincipalDep, db: DbDep, settings: SettingsDep) -> TotpSetupOut:
    _require_state(principal, _ENROL_STATES)
    try:
        setup = await mfa.begin_totp_setup(db, settings, principal.employee)
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None
    return TotpSetupOut(secret=setup.secret, uri=setup.uri, qr_svg_data_uri=setup.qr_svg_data_uri)


@router.post("/totp/confirm", response_model=EnrolledOut)
async def totp_confirm(
    body: CodeIn,
    principal: AnyPrincipalDep,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> EnrolledOut:
    _require_state(principal, _ENROL_STATES)
    await _rate_limit(limiter, settings, principal)
    try:
        ok = await mfa.check_totp(db, settings, principal.employee, body.code, confirming=True)
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None
    if not ok:
        raise await _fail(db, settings, principal, "totp_enroll")
    await mfa.audit(db, principal, "auth.mfa.enroll", "success", method="totp")
    return await _finish(db, settings, principal, response, "totp", enrolled=True)


@router.post("/passkeys/register/options")
async def passkey_register_options(
    principal: AnyPrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    _require_state(principal, _ENROL_STATES)
    return await mfa.passkey_registration_options(db, settings, principal)


@router.post("/passkeys/register", response_model=EnrolledOut)
async def passkey_register(
    body: PasskeyRegisterIn,
    principal: AnyPrincipalDep,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
) -> EnrolledOut:
    _require_state(principal, _ENROL_STATES)
    try:
        await mfa.register_passkey(db, settings, principal, body.credential, body.name)
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None
    return await _finish(db, settings, principal, response, "passkey", enrolled=True)


# ---- Verification (second step of sign-in) ------------------------------------------


@router.post("/totp/verify", response_model=EnrolledOut)
async def totp_verify(
    body: CodeIn,
    principal: AnyPrincipalDep,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> EnrolledOut:
    _require_state(principal, ("verify",))
    await _rate_limit(limiter, settings, principal)
    try:
        ok = await mfa.check_totp(db, settings, principal.employee, body.code, confirming=False)
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None
    if not ok:
        raise await _fail(db, settings, principal, "totp")
    return await _finish(db, settings, principal, response, "totp", enrolled=False)


@router.post("/recovery/verify", response_model=EnrolledOut)
async def recovery_verify(
    body: CodeIn,
    principal: AnyPrincipalDep,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> EnrolledOut:
    _require_state(principal, ("verify",))
    await _rate_limit(limiter, settings, principal)
    if not await mfa.use_recovery_code(db, settings, principal.employee, body.code):
        raise await _fail(db, settings, principal, "recovery_code")
    await mfa.audit(db, principal, "auth.mfa.recovery_code_used", "success")
    return await _finish(db, settings, principal, response, "recovery_code", enrolled=False)


@router.post("/passkeys/authenticate/options")
async def passkey_auth_options(
    principal: AnyPrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    _require_state(principal, ("verify",))
    try:
        return await mfa.passkey_authentication_options(db, settings, principal)
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None


@router.post("/passkeys/authenticate", response_model=EnrolledOut)
async def passkey_authenticate(
    body: CredentialIn,
    principal: AnyPrincipalDep,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> EnrolledOut:
    _require_state(principal, ("verify",))
    await _rate_limit(limiter, settings, principal)
    try:
        ok = await mfa.check_passkey(db, settings, principal, body.credential)
    except mfa.MfaError as exc:
        await db.commit()
        raise _refuse(exc.message) from None
    if not ok:
        raise await _fail(db, settings, principal, "passkey")
    return await _finish(db, settings, principal, response, "passkey", enrolled=False)


# ---- Management (full session) ------------------------------------------------------


@router.get("/passkeys", response_model=list[PasskeyOut])
async def passkeys(principal: PrincipalDep, db: DbDep) -> list[PasskeyOut]:
    return [
        PasskeyOut(
            id=c.id,
            name=c.name,
            created_at=c.created_at.isoformat(),
            last_used_at=c.last_used_at.isoformat() if c.last_used_at else None,
        )
        for c in await mfa.list_passkeys(db, principal.employee.id)
    ]


@router.post("/recovery/regenerate", response_model=RecoveryCodesOut)
async def recovery_regenerate(
    body: PasswordIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> RecoveryCodesOut:
    if not await service.has_mfa_method(db, principal.employee.id):
        raise _refuse("Set up an authenticator app or passkey first.")
    if not verify_password(principal.employee.password_hash, body.password):
        await mfa.audit(
            db, principal, "auth.mfa.recovery_codes_issued", "denied", reason="bad_password"
        )
        await db.commit()
        raise _refuse("Password is incorrect.")
    codes = await mfa.issue_recovery_codes(db, settings, principal)
    await db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


def _removed(kind: Literal["totp", "passkey"]) -> dict[str, str]:
    return {"removed": kind}


@router.post("/totp/remove")
async def totp_remove(
    body: PasswordIn, principal: PrincipalDep, db: DbDep, settings: SettingsDep
) -> dict[str, str]:
    try:
        await mfa.remove_method(db, settings, principal, password=body.password, totp_app=True)
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None
    return _removed("totp")


@router.post("/passkeys/{passkey_id}/remove")
async def passkey_remove(
    passkey_id: UUID,
    body: PasswordIn,
    principal: PrincipalDep,
    db: DbDep,
    settings: SettingsDep,
) -> dict[str, str]:
    try:
        await mfa.remove_method(
            db, settings, principal, password=body.password, passkey_id=passkey_id
        )
    except mfa.MfaError as exc:
        raise _refuse(exc.message) from None
    return _removed("passkey")
