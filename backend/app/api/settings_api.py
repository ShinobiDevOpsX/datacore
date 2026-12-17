"""Settings page (Phase 16a, D-115): integration status and tests, effective policies and
the audit log size. Needs `settings.read` organization-wide. Policies are editable with
`settings.manage` (16c, D-121; rules in modules.settings.service), the two-factor switch
only through an approved organization-wide request.

Integration addresses and credentials stay in configuration (never editable here). Secret
values are never returned: only whether each is set. The workers' side (secret provider,
allowed networks, Prometheus, Grafana) is read from a worker, because those settings live
there, and its tests run there."""

import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from app.api.auth import LimiterDep
from app.api.engines import ask_worker
from app.auth.deps import ConfigDep, DbDep, PrincipalDep, SettingsDep
from app.core.config import Settings
from app.core.logging import request_id_var
from app.core.mail import mail_configured, send_mail
from app.core.ratelimit import RateLimitUnavailable
from app.modules.access import service as access
from app.modules.access.authz import Actor, evaluate
from app.modules.approvals.models import ApprovalRequest
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import AuditInput, arecord_event
from app.modules.settings import service as policy_settings

router = APIRouter(prefix="/settings", tags=["settings"])
log = logging.getLogger("datacore.settings")

PERMISSION = "settings.read"
DESCRIBE_WAIT = 5.0
TEST_WAIT = 20.0
TESTS_PER_WINDOW = 10
TEST_WINDOW_SECONDS = 60
Integration = Literal["secrets", "smtp", "prometheus", "grafana"]


class Policy(BaseModel):
    key: str
    label: str
    value: str
    group: str
    # "ui": set on this page, overriding the config value.
    source: Literal["config", "ui"] = "config"
    env_var: str
    # Editable at once with settings.manage; the raw value and bounds drive the form.
    editable: bool = False
    raw: int | bool | None = None
    minimum: int | None = None
    maximum: int | None = None
    unit: str | None = None
    # Changes only through an approved request (the two-factor switch).
    needs_approval: bool = False
    updated_at: datetime | None = None


class MfaRequest(BaseModel):
    id: UUID
    required: bool
    state: str
    approvals: int
    needed: int


class AuditSize(BaseModel):
    events: int
    bytes: int
    oldest: str | None


class SettingsOut(BaseModel):
    environment: str
    public_base_url: str
    api: dict[str, Any]
    # None when no worker answered in time; worker_error says why.
    worker: dict[str, Any] | None
    worker_error: str | None
    policies: list[Policy]
    audit: AuditSize
    can_manage: bool
    # The caller's own open requests to change the two-factor switch.
    mfa_requests: list[MfaRequest]


class TestOut(BaseModel):
    integration: Integration
    passed: bool
    message: str


def _yes(v: bool) -> str:
    return "Yes" if v else "No"


def policies(s: Settings) -> list[Policy]:
    rows: list[tuple[str, str, str, str]] = [
        (
            "Sessions",
            "session_idle_minutes",
            "Sign out after inactivity",
            f"{s.session_idle_minutes} minutes",
        ),
        (
            "Sessions",
            "session_absolute_hours",
            "Maximum session length",
            f"{s.session_absolute_hours} hours",
        ),
        (
            "Sessions",
            "session_cookie_secure",
            "Session cookie HTTPS-only",
            _yes(s.session_cookie_secure),
        ),
        ("Two-factor", "mfa_required", "Two-factor required for everyone", _yes(s.mfa_required)),
        (
            "Two-factor",
            "mfa_pending_minutes",
            "Time to finish the second step",
            f"{s.mfa_pending_minutes} minutes",
        ),
        (
            "Two-factor",
            "mfa_max_failures_per_session",
            "Wrong codes before the sign-in is dropped",
            str(s.mfa_max_failures_per_session),
        ),
        (
            "Sign-in protection",
            "lockout_threshold",
            "Failed sign-ins before lockout",
            str(s.lockout_threshold),
        ),
        ("Sign-in protection", "lockout_minutes", "Lockout length", f"{s.lockout_minutes} minutes"),
        (
            "Sign-in protection",
            "login_rate_per_ip",
            "Sign-in attempts per address",
            f"{s.login_rate_per_ip} per {s.login_rate_window_seconds // 60} minutes",
        ),
        (
            "Sign-in protection",
            "login_rate_per_account",
            "Sign-in attempts per account",
            f"{s.login_rate_per_account} per {s.login_rate_window_seconds // 60} minutes",
        ),
        (
            "Invitations and resets",
            "invite_valid_hours",
            "Invitation link valid for",
            f"{s.invite_valid_hours} hours",
        ),
        (
            "Invitations and resets",
            "reset_valid_minutes",
            "Password reset link valid for",
            f"{s.reset_valid_minutes} minutes",
        ),
        (
            "SQL workspace",
            "query_timeout_seconds",
            "Query timeout",
            f"{s.query_timeout_seconds} seconds",
        ),
        (
            "SQL workspace",
            "default_result_limit",
            "Default row limit",
            f"{s.default_result_limit} rows",
        ),
        (
            "SQL workspace",
            "sql_history_days",
            "Query history kept for",
            f"{s.sql_history_days} days",
        ),
        (
            "Requests",
            "max_request_bytes",
            "Largest request body",
            f"{s.max_request_bytes // 1024} KB",
        ),
    ]
    out = []
    for g, k, label, v in rows:
        bound = policy_settings.EDITABLE.get(k)
        out.append(
            Policy(
                group=g,
                key=k,
                label=label,
                value=v,
                env_var=f"DATACORE_{k.upper()}",
                editable=bound is not None,
                raw=getattr(s, k) if k in policy_settings.KEYS else None,
                minimum=bound.minimum if bound else None,
                maximum=bound.maximum if bound else None,
                unit=bound.unit if bound else None,
                needs_approval=k == policy_settings.MFA_KEY,
            )
        )
    return out


def describe_api(s: Settings) -> dict[str, Any]:
    return {
        "smtp_host": s.smtp_host,
        "smtp_port": s.smtp_port if s.smtp_host else None,
        "smtp_starttls": s.smtp_starttls,
        "smtp_login_set": bool(s.smtp_username and s.smtp_password),
        "mail_from": s.mail_from,
        "metrics_enabled": s.metrics_enabled,
        "metrics_token_set": s.metrics_token is not None,
        "prometheus_url": s.prometheus_url,
        "grafana_url": s.grafana_url,
        # SSO is deferred (2d, D-022); shown so the page lists every integration.
        "entra_sso": "not_built",
    }


async def audit_size(db: Any) -> AuditSize:
    estimate = await db.scalar(
        text("SELECT reltuples::bigint FROM pg_class WHERE oid = 'audit_event'::regclass")
    )
    # reltuples is -1 until the table is first analyzed; count exactly then.
    events = (
        int(estimate)
        if estimate is not None and estimate >= 0
        else int(await db.scalar(select(func.count()).select_from(AuditEvent)) or 0)
    )
    size = await db.scalar(text("SELECT pg_total_relation_size('audit_event')"))
    oldest = await db.scalar(select(func.min(AuditEvent.occurred_at)))
    return AuditSize(
        events=events, bytes=int(size or 0), oldest=oldest.isoformat() if oldest else None
    )


def _payload(actor: Actor, **extra: Any) -> dict[str, Any]:
    return {
        "job_id": str(uuid4()),
        "actor_id": str(actor.id),
        "actor_kind": actor.kind,
        "request_id": request_id_var.get(),
        **extra,
    }


@router.get("", response_model=SettingsOut)
async def get_settings_page(
    db: DbDep, principal: PrincipalDep, settings: SettingsDep
) -> SettingsOut:
    actor = principal.actor
    await access.check(db, actor, PERMISSION)
    worker: dict[str, Any] | None = None
    worker_error: str | None = None
    try:
        worker = await ask_worker(
            settings, "datacore.settings.describe", _payload(actor), PERMISSION, DESCRIBE_WAIT
        )
    except HTTPException as exc:
        worker_error = (
            "No worker answered in time."
            if exc.status_code == status.HTTP_504_GATEWAY_TIMEOUT
            else "The worker couldn't report its settings."
        )
    return SettingsOut(
        environment=settings.env,
        public_base_url=settings.public_base_url,
        api=describe_api(settings),
        worker=worker,
        worker_error=worker_error,
        policies=await _policies(db, settings),
        audit=await audit_size(db),
        can_manage=await _can_manage(db, actor),
        mfa_requests=await _mfa_requests(db, actor),
    )


async def _policies(db: Any, settings: Settings) -> list[Policy]:
    changed = await policy_settings.overridden(db)
    rows = policies(settings)
    for p in rows:
        if p.key in changed:
            p.source, p.updated_at = "ui", changed[p.key]["updated_at"]
    return rows


async def _can_manage(db: Any, actor: Actor) -> bool:
    grants = await access.load_grants(db, actor.id) if actor.id else []
    return evaluate(actor, policy_settings.MANAGE, access.ORG_SCOPE, grants).allowed


async def _mfa_requests(db: Any, actor: Actor) -> list[MfaRequest]:
    from app.modules.approvals.service import _approvals, expire_stale

    await expire_stale(db)
    await db.commit()
    reqs = (
        await db.scalars(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.kind == policy_settings.MFA_KIND,
                ApprovalRequest.requested_by == actor.id,
                ApprovalRequest.state.in_(("pending", "approved")),
            )
            .order_by(ApprovalRequest.requested_at.desc())
        )
    ).all()
    return [
        MfaRequest(
            id=r.id,
            required=bool(r.plan.get("value")),
            state=r.state,
            approvals=await _approvals(db, r.id),
            needed=r.required,
        )
        for r in reqs
    ]


class PolicyIn(BaseModel):
    # None resets to the config value.
    value: int | None


class MfaRequestIn(BaseModel):
    required: bool
    reason: str = Field(min_length=5, max_length=1000)


class MfaApplyIn(BaseModel):
    request_id: UUID
    required: bool


def _refused(exc: policy_settings.PolicyError) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, {"code": "refused", "message": exc.message})


@router.put("/policies/{key}", response_model=Policy)
async def set_policy(
    key: str, body: PolicyIn, db: DbDep, principal: PrincipalDep, config: ConfigDep
) -> Policy:
    try:
        await policy_settings.set_policy(db, principal.actor, config, key, body.value)
    except policy_settings.PolicyError as exc:
        raise _refused(exc) from None
    fresh = await policy_settings.effective(db, config)
    return next(p for p in await _policies(db, fresh) if p.key == key)


@router.post("/two-factor/request", response_model=MfaRequest, status_code=201)
async def request_two_factor_change(
    body: MfaRequestIn, db: DbDep, principal: PrincipalDep, config: ConfigDep
) -> MfaRequest:
    try:
        req = await policy_settings.request_mfa_change(
            db, principal.actor, config, body.required, body.reason
        )
    except policy_settings.PolicyError as exc:
        raise _refused(exc) from None
    return MfaRequest(
        id=req.id, required=body.required, state=req.state, approvals=0, needed=req.required
    )


@router.post("/two-factor/apply")
async def apply_two_factor_change(
    body: MfaApplyIn, db: DbDep, principal: PrincipalDep, config: ConfigDep
) -> dict[str, bool]:
    try:
        before, after = await policy_settings.apply_mfa_change(
            db, principal.actor, config, body.request_id, body.required
        )
    except policy_settings.PolicyError as exc:
        raise _refused(exc) from None
    return {"before": before, "after": after}


@router.post("/test/{integration}", response_model=TestOut)
async def test_integration(
    integration: Integration,
    db: DbDep,
    principal: PrincipalDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> TestOut:
    actor = principal.actor
    await access.check(db, actor, PERMISSION)
    try:
        within = await limiter.hit(
            "settings-test", str(actor.id), TESTS_PER_WINDOW, TEST_WINDOW_SECONDS
        )
    except RateLimitUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Try again later.") from None
    if not within:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many tests. Wait a minute.")

    if integration == "smtp":
        if not mail_configured(settings):
            passed, message = False, "No mail server is set up (DATACORE_SMTP_HOST)."
        else:
            # Only ever to the signed-in admin's own address.
            passed = await send_mail(
                settings,
                principal.employee.email,
                "DataCore test email",
                "This is a test email from the DataCore Settings page. No action is needed.",
            )
            message = (
                f"Test email handed to the mail server for {principal.employee.email}."
                if passed
                else "The mail server didn't accept the test email. Check the API log."
            )
    else:
        result = await ask_worker(
            settings,
            "datacore.settings.test",
            _payload(actor, integration=integration),
            PERMISSION,
            TEST_WAIT,
        )
        passed, message = bool(result.get("passed")), str(result.get("message", ""))[:300]

    await arecord_event(
        db,
        AuditInput(
            actor=actor,
            action="settings.test",
            outcome="success" if passed else "failure",
            target=f"integration:{integration}",
            detail={"message": message},
        ),
    )
    await db.commit()
    return TestOut(integration=integration, passed=passed, message=message)
