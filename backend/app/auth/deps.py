"""FastAPI dependencies for authentication and CSRF (SEC §2, §9)."""

import ipaddress
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import Principal, is_fully_authenticated, resolve_session
from app.auth.tokens import csrf_matches
from app.core.config import Settings
from app.core.db import get_session
from app.modules.settings import service as policy_settings

_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


DbDep = Annotated[AsyncSession, Depends(get_session)]


async def get_app_settings(request: Request, db: DbDep) -> Settings:
    """Config with the policies set on the Settings page applied (16c, D-121). Read on
    every request, so a change applies at once in every API process."""
    base: Settings = request.app.state.settings
    return await policy_settings.effective(db, base)


SettingsDep = Annotated[Settings, Depends(get_app_settings)]


def get_config(request: Request) -> Settings:
    """The configuration alone, without Settings-page policies: their defaults."""
    config: Settings = request.app.state.settings
    return config


ConfigDep = Annotated[Settings, Depends(get_config)]


def client_ip(request: Request) -> str | None:
    """The direct peer address, only if it parses as an IP (stored in an INET column).
    Proxy headers aren't trusted until Traefik's forwarded-IP handling is set up (Phase 14)."""
    host = request.client.host if request.client else None
    if not host:
        return None
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def _origin_of(url: str) -> str:
    parts = urlsplit(url.strip())
    return f"{parts.scheme}://{parts.netloc}".lower()


def reject_cross_site(request: Request) -> None:
    """Blocks requests a browser marks as cross-site (login CSRF, SEC §9): Fetch Metadata
    first; browsers without it still send Origin on writes, which must be DataCore's own
    (outside dev, where the app is reached under several local addresses; 14e)."""
    site = request.headers.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cross-site request rejected.")
    origin = request.headers.get("origin")
    settings = getattr(request.app.state, "settings", None)
    if origin is None or settings is None or settings.env == "dev":
        return
    allowed = {_origin_of(settings.public_base_url)} | {
        _origin_of(o) for o in settings.webauthn_origins
    }
    if origin.strip().lower() not in allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cross-site request rejected.")


async def get_any_principal(request: Request, db: DbDep, settings: SettingsDep) -> Principal:
    """Any live session, including ones still awaiting MFA. Use only for /me, logout and
    the MFA endpoints, which check the session state themselves."""
    token = request.cookies.get(settings.session_cookie_name)
    principal = await resolve_session(db, settings, token) if token else None
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required.")
    if request.method in _UNSAFE:
        reject_cross_site(request)
        if not csrf_matches(
            settings.secret_key.get_secret_value(),
            principal.session.token_hash,
            request.headers.get("x-csrf-token"),
        ):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid.")
    return principal


AnyPrincipalDep = Annotated[Principal, Depends(get_any_principal)]


async def get_principal(principal: AnyPrincipalDep, settings: SettingsDep) -> Principal:
    """A fully authenticated session. Default for every protected route."""
    if not is_fully_authenticated(settings, principal.session):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "mfa_required", "message": "Multi-factor authentication required."},
        )
    return principal


PrincipalDep = Annotated[Principal, Depends(get_principal)]
