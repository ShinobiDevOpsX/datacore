"""Secret resolution for managed-database credentials (SEC §4, ARCHITECTURE §7).

`api/worker → authorize() → endpoint.secret_ref → provider → adapter connection → discard`

Only workers call this. Values live in memory for at most `secret_cache_seconds` (D-044)
and are never logged, audited or returned to the API. Errors carry safe messages only."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings
from app.core.http import USER_AGENT


class SecretUnavailable(Exception):
    """`message` is safe to show and store (never contains a value)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class SecretRef:
    project: str
    environment: str
    path: str
    key: str

    @staticmethod
    def from_json(data: dict[str, Any]) -> SecretRef:
        return SecretRef(data["project"], data["environment"], data["path"], data["key"])

    def label(self) -> str:
        """`project/environment/path/KEY`, the dev-file key and a safe display form."""
        folder = self.path.rstrip("/")
        return f"{self.project}/{self.environment}{folder}/{self.key}"


class SecretProvider(Protocol):
    def get(self, ref: SecretRef) -> str: ...


class NoProvider:
    def get(self, ref: SecretRef) -> str:
        raise SecretUnavailable("No secret provider is configured, so the password can't be read.")


class DevFileProvider:
    """Local development and tests only (D-040): a gitignored JSON object mapping
    `project/environment/path/KEY` to values. Refused in prod by Settings."""

    def __init__(self, path: str | None) -> None:
        self.path = path

    def get(self, ref: SecretRef) -> str:
        if not self.path:
            raise SecretUnavailable("DATACORE_DEV_SECRETS_FILE is not set.")
        try:
            data = json.loads(Path(self.path).read_text())
        except (OSError, ValueError):
            raise SecretUnavailable("The dev secrets file can't be read.") from None
        value = data.get(ref.label()) if isinstance(data, dict) else None
        if not isinstance(value, str):
            raise SecretUnavailable(f"Secret {ref.label()} was not found.")
        return value


class InfisicalProvider:
    """Infisical over its REST API with a Universal Auth machine identity (D-041).

    `ref.project` is the project ID (or its slug); `ref.environment` the environment slug."""

    def __init__(self, url: str, client_id: str, client_secret: str, timeout: float) -> None:
        self.url = url.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret
        self.timeout = timeout
        self._token: str | None = None
        self._token_expires = 0.0
        self._lock = threading.Lock()

    def _request(self, req: urllib.request.Request) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                body: dict[str, Any] = json.loads(resp.read())
                return body
        except urllib.error.HTTPError as exc:
            raise SecretUnavailable(f"Infisical refused the request (HTTP {exc.code}).") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise SecretUnavailable("Infisical couldn't be reached.") from None

    def _access_token(self) -> str:
        with self._lock:
            if self._token and time.monotonic() < self._token_expires:
                return self._token
            body = json.dumps(
                {"clientId": self._client_id, "clientSecret": self._client_secret}
            ).encode()
            req = urllib.request.Request(  # noqa: S310 (operator-configured https URL)
                f"{self.url}/api/v1/auth/universal-auth/login",
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                method="POST",
            )
            data = self._request(req)
            token = data.get("accessToken")
            if not isinstance(token, str):
                raise SecretUnavailable("Infisical login returned no token.")
            ttl = float(data.get("expiresIn") or 300)
            self._token, self._token_expires = token, time.monotonic() + max(ttl - 30, 30)
            return token

    def get(self, ref: SecretRef) -> str:
        params = {"environment": ref.environment, "secretPath": ref.path or "/"}
        try:
            uuid.UUID(ref.project)
            params["workspaceId"] = ref.project
        except ValueError:
            params["workspaceSlug"] = ref.project
        url = (
            f"{self.url}/api/v3/secrets/raw/{urllib.parse.quote(ref.key, safe='')}?"
            + urllib.parse.urlencode(params)
        )
        req = urllib.request.Request(  # noqa: S310
            url,
            headers={"Authorization": f"Bearer {self._access_token()}", "User-Agent": USER_AGENT},
        )
        try:
            data = self._request(req)
        except SecretUnavailable as exc:
            if "HTTP 404" in exc.message:
                raise SecretUnavailable(f"Secret {ref.label()} was not found.") from None
            raise
        value = (data.get("secret") or {}).get("secretValue")
        if not isinstance(value, str):
            raise SecretUnavailable(f"Secret {ref.label()} was not found.")
        return value


class CachedProvider:
    """Short in-memory TTL cache in front of a provider (D-044)."""

    def __init__(self, inner: SecretProvider, ttl: float) -> None:
        self.inner, self.ttl = inner, ttl
        self._cache: dict[SecretRef, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def get(self, ref: SecretRef) -> str:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(ref)
            if hit and hit[0] > now:
                return hit[1]
        value = self.inner.get(ref)
        if self.ttl > 0:
            with self._lock:
                self._cache[ref] = (now + self.ttl, value)
        return value

    def forget(self, ref: SecretRef) -> None:
        with self._lock:
            self._cache.pop(ref, None)


def build_provider(settings: Settings) -> SecretProvider:
    inner: SecretProvider
    mode = settings.secret_provider
    if mode == "dev_file":
        inner = DevFileProvider(settings.dev_secrets_file)
    elif mode == "infisical":
        if not (
            settings.infisical_url
            and settings.infisical_client_id
            and settings.infisical_client_secret
        ):
            inner = NoProvider()
        else:
            inner = InfisicalProvider(
                settings.infisical_url,
                settings.infisical_client_id,
                settings.infisical_client_secret.get_secret_value(),
                settings.connect_timeout_seconds,
            )
    else:
        inner = NoProvider()
    return CachedProvider(inner, settings.secret_cache_seconds)


_provider: SecretProvider | None = None
_provider_lock = threading.Lock()


def provider(settings: Settings) -> SecretProvider:
    """Process-wide provider (one cache per worker process)."""
    global _provider
    with _provider_lock:
        if _provider is None:
            _provider = build_provider(settings)
        return _provider
