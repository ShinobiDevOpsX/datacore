"""Second factors: TOTP, WebAuthn passkeys and recovery codes (SEC §2).

Callers (app/api/mfa.py) decide which session states may use each operation; this module
does the cryptography, persistence and auditing. Nothing here returns or logs a secret
except the one-time display of a new TOTP secret and new recovery codes.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import segno
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.auth import totp
from app.auth.mfa_models import MfaRecoveryCode, MfaTotp, WebAuthnCredential
from app.auth.service import Principal, check_current_password, has_mfa_method
from app.core.config import Settings
from app.core.crypto import DecryptionError, decrypt, encrypt, keyed_hash
from app.modules.access.service import mfa_required_for
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.employees.models import Employee

RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
_CHALLENGE_TTL = timedelta(minutes=5)
_TOTP_PURPOSE = "mfa-totp"
_RECOVERY_PURPOSE = "mfa-recovery"


class MfaError(Exception):
    """A refused MFA operation. `message` is safe to show the user."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class MfaStatus:
    totp: bool
    passkeys: int
    recovery_remaining: int


@dataclass(frozen=True)
class TotpSetup:
    secret: str
    uri: str
    qr_svg_data_uri: str


def _now() -> datetime:
    return datetime.now(UTC)


def _data_key(settings: Settings) -> str:
    return settings.data_key.get_secret_value()


async def status(db: AsyncSession, employee_id: UUID) -> MfaStatus:
    totp_ok = (
        await db.execute(
            select(MfaTotp.employee_id).where(
                MfaTotp.employee_id == employee_id, MfaTotp.confirmed_at.is_not(None)
            )
        )
    ).first() is not None
    keys = (
        await db.execute(select(func.count()).where(WebAuthnCredential.employee_id == employee_id))
    ).scalar_one()
    codes = (
        await db.execute(
            select(func.count()).where(
                MfaRecoveryCode.employee_id == employee_id, MfaRecoveryCode.used_at.is_(None)
            )
        )
    ).scalar_one()
    return MfaStatus(totp=totp_ok, passkeys=keys, recovery_remaining=codes)


async def audit(
    db: AsyncSession, principal: Principal, action: str, outcome: str, **detail: Any
) -> None:
    await arecord_event(
        db,
        AuditInput(
            actor=principal.actor,
            action=action,
            outcome=outcome,  # type: ignore[arg-type]
            target=f"employee:{principal.employee.id}",
            detail=detail or None,
        ),
    )


async def record_failure(
    db: AsyncSession, settings: Settings, principal: Principal, method: str
) -> bool:
    """Counts a failed verification; revokes the pending session at the limit.
    Returns True if the session was revoked. Commits."""
    sess = principal.session
    sess.mfa_failed_count += 1
    revoked = sess.mfa_failed_count >= settings.mfa_max_failures_per_session
    if revoked:
        sess.revoked_at = _now()
        sess.revoked_reason = "mfa_failed"
    await audit(db, principal, "auth.mfa.verify", "denied", method=method, session_revoked=revoked)
    await db.commit()
    return revoked


# ---- TOTP ---------------------------------------------------------------------------


async def begin_totp_setup(db: AsyncSession, settings: Settings, emp: Employee) -> TotpSetup:
    existing = await db.get(MfaTotp, emp.id)
    if existing is not None and existing.confirmed_at is not None:
        raise MfaError("An authenticator app is already set up. Remove it first.")
    secret = totp.generate_secret()
    ciphertext = encrypt(_data_key(settings), _TOTP_PURPOSE, secret.encode(), aad=emp.id.bytes)
    if existing is None:
        db.add(MfaTotp(employee_id=emp.id, secret_encrypted=ciphertext))
    else:  # replace an unconfirmed attempt
        existing.secret_encrypted = ciphertext
        existing.last_used_step = None
    await db.commit()
    uri = totp.provisioning_uri(secret, emp.email, settings.webauthn_rp_name)
    qr = segno.make(uri, error="m").svg_data_uri(scale=4, border=2)
    return TotpSetup(secret=secret, uri=uri, qr_svg_data_uri=qr)


def _secret(settings: Settings, row: MfaTotp) -> str:
    owner = row.employee_id.bytes
    ciphertext = row.secret_encrypted
    try:
        return decrypt(_data_key(settings), _TOTP_PURPOSE, ciphertext, aad=owner).decode()
    except DecryptionError as exc:
        # Wrong/rotated DATACORE_DATA_KEY or a tampered row: fail closed.
        raise MfaError("Authenticator app can't be verified. Contact an administrator.") from exc


async def check_totp(
    db: AsyncSession, settings: Settings, emp: Employee, code: str, *, confirming: bool
) -> bool:
    """Verifies a code against the confirmed secret (or the pending one when confirming).
    Marks the step used on success. Does not commit."""
    # Locked: two parallel checks of one code must not both succeed (KI-149).
    row = await db.get(MfaTotp, emp.id, with_for_update=True)
    if row is None or (row.confirmed_at is None) != confirming:
        return False
    step = totp.verify(_secret(settings, row), code, last_step=row.last_used_step)
    if step is None:
        return False
    row.last_used_step = step
    if confirming:
        row.confirmed_at = _now()
    return True


# ---- Recovery codes -----------------------------------------------------------------


def _normalize_code(code: str) -> str:
    return code.strip().upper().replace("-", "").replace(" ", "")


async def issue_recovery_codes(
    db: AsyncSession, settings: Settings, principal: Principal
) -> list[str]:
    """Replaces all recovery codes; returns the new ones for one-time display."""
    emp_id = principal.employee.id
    await db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.employee_id == emp_id))
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))  # ~50 bits
        codes.append(f"{raw[:5]}-{raw[5:]}")
        db.add(
            MfaRecoveryCode(
                employee_id=emp_id,
                code_hash=keyed_hash(_data_key(settings), _RECOVERY_PURPOSE, raw),
            )
        )
    await audit(db, principal, "auth.mfa.recovery_codes_issued", "success", count=len(codes))
    return codes


async def use_recovery_code(db: AsyncSession, settings: Settings, emp: Employee, code: str) -> bool:
    """Consumes a matching unused code. Does not commit."""
    norm = _normalize_code(code)
    if len(norm) != 10:
        return False
    row = (
        await db.execute(
            select(MfaRecoveryCode)
            .where(
                MfaRecoveryCode.employee_id == emp.id,
                MfaRecoveryCode.code_hash
                == keyed_hash(_data_key(settings), _RECOVERY_PURPOSE, norm),
                MfaRecoveryCode.used_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    row.used_at = _now()
    return True


# ---- WebAuthn -----------------------------------------------------------------------


async def _credentials(db: AsyncSession, employee_id: UUID) -> list[WebAuthnCredential]:
    return list(
        (
            await db.execute(
                select(WebAuthnCredential)
                .where(WebAuthnCredential.employee_id == employee_id)
                .order_by(WebAuthnCredential.created_at)
            )
        ).scalars()
    )


def _descriptor(cred: WebAuthnCredential) -> PublicKeyCredentialDescriptor:
    transports = []
    for t in (cred.transports or "").split(","):
        try:
            transports.append(AuthenticatorTransport(t))
        except ValueError:
            continue
    return PublicKeyCredentialDescriptor(id=cred.credential_id, transports=transports or None)


def _store_challenge(principal: Principal, challenge: bytes) -> None:
    principal.session.webauthn_challenge = bytes_to_base64url(challenge)
    principal.session.webauthn_challenge_expires_at = _now() + _CHALLENGE_TTL


def _take_challenge(principal: Principal) -> bytes:
    """Single use: cleared whether or not verification then succeeds."""
    sess = principal.session
    raw, expires = sess.webauthn_challenge, sess.webauthn_challenge_expires_at
    sess.webauthn_challenge = None
    sess.webauthn_challenge_expires_at = None
    if raw is None or expires is None or expires <= _now():
        raise MfaError("The passkey request expired. Try again.")
    return base64url_to_bytes(raw)


async def passkey_registration_options(
    db: AsyncSession, settings: Settings, principal: Principal
) -> dict[str, Any]:
    emp = principal.employee
    options = generate_registration_options(
        rp_id=settings.webauthn_rp_id,
        rp_name=settings.webauthn_rp_name,
        user_id=emp.id.bytes,
        user_name=emp.email,
        user_display_name=emp.display_name,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        exclude_credentials=[_descriptor(c) for c in await _credentials(db, emp.id)],
    )
    _store_challenge(principal, options.challenge)
    await db.commit()
    result: dict[str, Any] = json.loads(options_to_json(options))
    return result


async def register_passkey(
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    credential: dict[str, Any],
    name: str,
) -> WebAuthnCredential:
    """Verifies the attestation and stores the credential. Does not commit on success."""
    challenge = _take_challenge(principal)
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=settings.webauthn_rp_id,
            expected_origin=settings.webauthn_origins,
        )
    except (WebAuthnException, ValueError, KeyError, TypeError) as exc:
        await db.commit()  # persist the cleared challenge
        raise MfaError("The passkey could not be verified.") from exc
    transports = credential.get("response", {}).get("transports") or []
    cred = WebAuthnCredential(
        employee_id=principal.employee.id,
        credential_id=verified.credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        name=(name.strip() or "Passkey")[:64],
        transports=",".join(str(t) for t in transports)[:128] or None,
    )
    db.add(cred)
    await audit(db, principal, "auth.mfa.enroll", "success", method="passkey", name=cred.name)
    return cred


async def passkey_authentication_options(
    db: AsyncSession, settings: Settings, principal: Principal
) -> dict[str, Any]:
    creds = await _credentials(db, principal.employee.id)
    if not creds:
        raise MfaError("No passkey is registered for this account.")
    options = generate_authentication_options(
        rp_id=settings.webauthn_rp_id,
        allow_credentials=[_descriptor(c) for c in creds],
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    _store_challenge(principal, options.challenge)
    await db.commit()
    result: dict[str, Any] = json.loads(options_to_json(options))
    return result


async def check_passkey(
    db: AsyncSession, settings: Settings, principal: Principal, credential: dict[str, Any]
) -> bool:
    """Verifies an assertion from one of this employee's own credentials (never another
    employee's). Does not commit."""
    challenge = _take_challenge(principal)
    try:
        raw_id = base64url_to_bytes(str(credential.get("rawId") or credential.get("id") or ""))
    except (ValueError, TypeError):
        return False
    cred = (
        await db.execute(
            select(WebAuthnCredential).where(
                WebAuthnCredential.employee_id == principal.employee.id,
                WebAuthnCredential.credential_id == raw_id,
            )
        )
    ).scalar_one_or_none()
    if cred is None:
        return False
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=settings.webauthn_rp_id,
            expected_origin=settings.webauthn_origins,
            credential_public_key=cred.public_key,
            credential_current_sign_count=cred.sign_count,
        )
    except (WebAuthnException, ValueError, KeyError, TypeError):
        # Includes a non-increasing signature counter (possible cloned authenticator).
        return False
    cred.sign_count = verified.new_sign_count
    cred.last_used_at = _now()
    return True


async def list_passkeys(db: AsyncSession, employee_id: UUID) -> list[WebAuthnCredential]:
    return await _credentials(db, employee_id)


# ---- Removal (re-authentication required) -------------------------------------------


async def remove_method(
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    *,
    password: str,
    totp_app: bool = False,
    passkey_id: UUID | None = None,
) -> None:
    """Removes the authenticator app or one passkey after re-checking the password.
    Refuses to remove the last method while policy requires MFA. Commits."""
    emp = principal.employee
    if not await check_current_password(db, settings, emp, password):
        await audit(db, principal, "auth.mfa.remove", "denied", reason="bad_password")
        await db.commit()
        raise MfaError("Password is incorrect.")
    if totp_app:
        row = await db.get(MfaTotp, emp.id)
        if row is None or row.confirmed_at is None:
            raise MfaError("No authenticator app is set up.")
        await db.delete(row)
        what = {"method": "totp"}
    else:
        cred = (
            await db.execute(
                select(WebAuthnCredential).where(
                    WebAuthnCredential.id == passkey_id, WebAuthnCredential.employee_id == emp.id
                )
            )
        ).scalar_one_or_none()
        if cred is None:  # also covers another employee's id: no IDOR, no existence leak
            raise MfaError("Passkey not found.")
        await db.delete(cred)
        what = {"method": "passkey", "name": cred.name}
    await db.flush()
    if not await has_mfa_method(db, emp.id):
        # The organization's policy or any of the employee's roles (KI-150).
        if await mfa_required_for(db, settings, emp.id):
            await db.rollback()
            raise MfaError("You can't remove your last sign-in method while MFA is required.")
        await db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.employee_id == emp.id))
    await audit(db, principal, "auth.mfa.remove", "success", **what)
    await db.commit()
