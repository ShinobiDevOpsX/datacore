"""Application settings. Values come from environment variables (injected from Infisical
outside dev). Secrets have no defaults (SEC §4)."""

import ipaddress
from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DATACORE_", extra="ignore")

    env: Literal["dev", "test", "staging", "prod"] = "dev"
    log_level: str = "INFO"

    # Secrets: required, never defaulted, never logged.
    database_url: SecretStr
    redis_url: SecretStr
    # Server-side key for deriving CSRF tokens. At least 32 characters.
    secret_key: SecretStr = Field(min_length=32)
    # Separate key for encrypting secrets the app must read back (TOTP seeds) and keying
    # recovery-code hashes. At least 32 characters. Rotating it invalidates enrolled TOTP.
    data_key: SecretStr = Field(min_length=32)

    cors_origins: list[str] = Field(default_factory=list)
    max_request_bytes: int = 1_048_576
    hsts_enabled: bool = False

    # SPEC §10 defaults (used from Phase 8 on).
    query_timeout_seconds: int = 30
    default_result_limit: int = 1000

    health_check_timeout_seconds: float = 2.0

    # Sessions (SEC §2). Policy UI arrives with Module 14; these are the defaults.
    session_idle_minutes: int = Field(default=30, ge=5, le=720)
    session_absolute_hours: int = Field(default=12, ge=1, le=72)
    session_cookie_secure: bool = True

    # Login abuse controls.
    login_rate_per_ip: int = 20  # attempts per window
    login_rate_per_account: int = 5
    login_rate_window_seconds: int = 300
    lockout_threshold: int = 10  # consecutive failures
    lockout_minutes: int = 15

    # MFA (SEC §2). Policy per role arrives in 2c; until then this applies to every local login.
    mfa_required: bool = True
    mfa_pending_minutes: int = Field(default=10, ge=2, le=30)
    mfa_rate_per_account: int = 10  # verification attempts per login_rate_window_seconds
    mfa_max_failures_per_session: int = 5
    # WebAuthn relying party. The RP ID must be a domain (not an IP): use http://localhost in dev.
    webauthn_rp_id: str = "localhost"
    webauthn_rp_name: str = "DataCore"
    webauthn_origins: list[str] = Field(default_factory=lambda: ["http://localhost:8080"])

    # Invitations and password reset.
    public_base_url: str = "http://localhost:8080"  # used to build links in emails
    invite_valid_hours: int = Field(default=72, ge=1, le=336)
    reset_valid_minutes: int = Field(default=60, ge=10, le=1440)
    # SMTP. When smtp_host is unset, links are shown once to the admin who created them.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_starttls: bool = True
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    mail_from: str = "DataCore <no-reply@localhost>"

    # Managed-database connectivity (Phase 3b). Only workers use these.
    # Where endpoint passwords come from: "infisical" (staging/prod), "dev_file" (local
    # development and tests only; refused in prod), or "none" (no credentials available).
    secret_provider: Literal["none", "dev_file", "infisical"] = "none"  # noqa: S105 (a mode name)
    dev_secrets_file: str | None = None
    infisical_url: str | None = None
    infisical_client_id: str | None = None
    infisical_client_secret: SecretStr | None = None
    secret_cache_seconds: int = Field(default=300, ge=0, le=3600)  # D-044
    # CIDRs connection targets must resolve into. Empty refuses every connection (D-042).
    endpoint_allowed_networks: list[str] = Field(default_factory=list)
    connect_timeout_seconds: float = Field(default=5.0, ge=1, le=30)
    health_interval_seconds: int = Field(default=300, ge=30, le=86400)
    # SQL workspace (Phase 8a, D-071).
    sql_history_days: int = Field(default=90, ge=1, le=3650)
    # Data transfers (Phase 9a): per-statement timeout on source and destination.
    transfer_statement_timeout_seconds: int = Field(default=1800, ge=60, le=86400)
    # Monitoring (Phase 12b, D-093). Prometheus is queried by workers only, with fixed
    # queries; the login is optional (username + secret, or a bearer token as the secret).
    prometheus_url: str | None = None
    prometheus_username: str | None = None
    prometheus_secret_ref: str | None = None  # JSON SecretRef, never the value
    prometheus_timeout_seconds: float = Field(default=5.0, ge=1, le=30)
    prometheus_host_label: str = Field(default="host", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    prometheus_container_label: str = Field(
        default="name", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
    )
    # Grafana panels on the Overview (Phase 21, D-149): the address browsers open Grafana
    # at. Panel links must start with it; the web proxy allows frames from its origin only.
    grafana_url: str | None = None
    # DataCore's own /metrics (outside /api, so the web proxy never forwards it).
    metrics_enabled: bool = False
    metrics_token: SecretStr | None = None

    @model_validator(mode="after")
    def _connectivity_policy(self) -> "Settings":
        if self.env == "prod" and self.secret_provider == "dev_file":  # noqa: S105
            raise ValueError("secret_provider=dev_file is not allowed in prod")
        if self.env == "prod":
            problems = _production_problems(self)
            if problems:
                raise ValueError("not allowed in prod: " + "; ".join(problems))
        for cidr in self.endpoint_allowed_networks:
            ipaddress.ip_network(cidr, strict=False)
        for field in ("prometheus_url", "grafana_url"):
            value = getattr(self, field)
            if value is not None:
                setattr(self, field, _base_url(value, field) if value.strip() else None)
        return self

    @property
    def session_cookie_name(self) -> str:
        # __Host- requires Secure, Path=/ and no Domain: the cookie can't be scoped wider.
        return "__Host-datacore_session" if self.session_cookie_secure else "datacore_session"

    def database_dsn(self) -> str:
        return _checked_url(self.database_url, PostgresDsn, "DATACORE_DATABASE_URL")

    def redis_dsn(self) -> str:
        return _checked_url(self.redis_url, RedisDsn, "DATACORE_REDIS_URL")


def _local(host: str | None) -> bool:
    host = (host or "").lower()
    return host in {"localhost", "127.0.0.1", "::1", ""} or host.endswith(".localhost")


def _production_problems(s: Settings) -> list[str]:
    """Development defaults a production deployment must not keep (Phase 14a, D-102)."""
    from urllib.parse import urlsplit

    out: list[str] = []
    base = urlsplit(s.public_base_url)
    if base.scheme != "https" or _local(base.hostname):
        out.append("DATACORE_PUBLIC_BASE_URL must be the https address of DataCore")
    if _local(s.webauthn_rp_id):
        out.append("DATACORE_WEBAUTHN_RP_ID must be the DataCore domain")
    for origin in s.webauthn_origins or [""]:
        o = urlsplit(origin)
        if o.scheme != "https" or _local(o.hostname):
            out.append("DATACORE_WEBAUTHN_ORIGINS must be https addresses of DataCore")
            break
    if not s.session_cookie_secure:
        out.append("DATACORE_SESSION_COOKIE_SECURE must stay true")
    if not s.smtp_host:
        # Without mail, invitation and reset links are shown to admins instead (KI-024).
        out.append("DATACORE_SMTP_HOST must name the mail relay")
    if s.metrics_enabled and s.metrics_token is None:
        out.append("DATACORE_METRICS_TOKEN is required when metrics are enabled")
    return out


def _base_url(value: str, field: str) -> str:
    """An http(s) address with no login, query or fragment, without a trailing slash."""
    from urllib.parse import urlsplit

    parts = urlsplit(value.strip())
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"{field} must be an http(s) address without a login, query or fragment")
    return value.strip().rstrip("/")


class SettingsError(RuntimeError):
    """Configuration error that names fields but never echoes their values."""


def _checked_url(secret: SecretStr, kind: type[PostgresDsn] | type[RedisDsn], name: str) -> str:
    url = secret.get_secret_value()
    try:
        kind(url)
    except ValidationError:
        raise SettingsError(f"invalid configuration: {name} (url_parsing)") from None
    return url


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        problems = ", ".join(
            # Whole-model checks (no field) carry our own messages, which never hold values.
            f"DATACORE_{'_'.join(str(p) for p in e['loc']).upper()} ({e['type']})"
            if e["loc"]
            else str(e["msg"]).removeprefix("Value error, ")
            for e in exc.errors(include_input=False, include_url=False)
        )
        raise SettingsError(f"invalid configuration: {problems}") from None


@lru_cache
def get_settings() -> Settings:
    return load_settings()
