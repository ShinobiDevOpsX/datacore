"""Worker-side connection checks (Phase 3b, D-043). Never imported by the API process.

One check: re-validate the endpoint is usable → fetch the password from the secret
provider → require the host to resolve inside the allowlist → probe → store health.
The password exists only in this call's memory (and the provider's short TTL cache)."""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session, object_session

from app.adapters.base import ProbeError, Target, allowed_address
from app.adapters.probes import probe
from app.core.config import Settings
from app.integrations.secrets import SecretProvider, SecretRef, SecretUnavailable, provider
from app.modules.access.authz import Actor
from app.modules.audit.service import AuditInput, record_event
from app.modules.environments.models import Cluster, Endpoint, Environment
from app.modules.environments.service import effective_status, secret_ref_inside

log = logging.getLogger("datacore.connectivity")


@dataclass(frozen=True)
class CheckOutcome:
    endpoint_id: UUID
    health: str  # healthy | unhealthy | skipped
    version: str | None
    detail: str


def load_endpoint(
    session: Session, endpoint_id: UUID, *, lock: bool = True
) -> tuple[Endpoint, Cluster, Environment] | None:
    e = session.get(Endpoint, endpoint_id, with_for_update=lock)
    c = session.get(Cluster, e.cluster_id) if e else None
    env = session.get(Environment, c.environment_id) if c else None
    if e is None or c is None or env is None:
        return None
    return e, c, env


def build_target(
    settings: Settings,
    e: Endpoint,
    c: Cluster,
    *,
    manage: bool = False,
    env: Environment | None = None,
) -> tuple[Target, SecretRef | None, SecretProvider]:
    """Allowlist first, then the secret: a refused target never causes a secret fetch.
    Shared by connection tests and every engine adapter (workers only). `manage` uses the
    endpoint's management login instead of its read-only one (D-053)."""
    if manage and (e.manage_username is None or e.manage_secret_ref is None):
        raise ProbeError("This endpoint has no management login, so it is read-only.")
    address = allowed_address(e.host, e.port, settings.endpoint_allowed_networks)
    if e.admin_port:
        # The Admin API is on the same host, so the same resolution applies.
        allowed_address(e.host, e.admin_port, settings.endpoint_allowed_networks)
    raw_ref = e.manage_secret_ref if manage else e.secret_ref
    if raw_ref is not None:
        # Checked again here, before any secret fetch: the reference must sit inside the
        # endpoint's own environment's secret location (KI-139).
        if env is None:
            session = object_session(c)
            env = session.get(Environment, c.environment_id) if session else None
        if (
            env is None
            or env.id != c.environment_id
            or not secret_ref_inside(env.secret_scope, raw_ref)
        ):
            raise ProbeError(
                "This endpoint's secret isn't inside its environment's secret location."
                " An admin must set the location or fix the reference."
            )
    ref = SecretRef.from_json(raw_ref) if raw_ref else None
    secrets = provider(settings)
    password = secrets.get(ref) if ref else None
    target = Target(
        engine=c.engine,
        host=e.host,
        port=e.port,
        tls_mode=e.tls_mode,
        timeout=settings.connect_timeout_seconds,
        address=dial_address(c.engine, e.tls_mode, e.host, address),
        username=e.manage_username if manage else e.username,
        password=password,
        database=e.database,
        admin_port=e.admin_port,
        superusers=tuple(e.superusers) if e.superusers is not None else None,
        sasl_mechanism=e.sasl_mechanism,
        allowed_networks=tuple(settings.endpoint_allowed_networks),
    )
    return target, ref, secrets


def forget_secret(secrets: SecretProvider, ref: SecretRef | None) -> None:
    """After a failed connection, so a rotated password is picked up on the next try."""
    if ref is not None and hasattr(secrets, "forget"):
        secrets.forget(ref)


def _probe(settings: Settings, e: Endpoint, c: Cluster) -> tuple[str | None, str]:
    target, ref, secrets = build_target(settings, e, c)
    try:
        result = probe(target)
    except ProbeError:
        forget_secret(secrets, ref)
        raise
    return result.version, result.detail


def dial_address(engine: str, tls_mode: str, host: str, checked: str) -> str:
    """Dial the allowlist-checked address, never a second DNS lookup (KI-029). Kafka clients
    verify the broker name and resolve it themselves, so verify-full keeps the name there."""
    if tls_mode == "verify-full" and engine in ("kafka", "redpanda"):
        return host
    return checked


def check_endpoint(
    session: Session, settings: Settings, endpoint_id: UUID, actor: Actor, *, manual: bool
) -> CheckOutcome:
    """Runs one check and commits the result. `manual` checks are always audited; scheduled
    ones only when the health status changes (keeps the audit log meaningful)."""
    loaded = load_endpoint(session, endpoint_id)
    if loaded is None:
        return CheckOutcome(endpoint_id, "skipped", None, "Endpoint not found.")
    e, c, env = loaded
    if effective_status(env.status, c.status, e.status) != "active":
        session.rollback()
        return CheckOutcome(e.id, "skipped", None, "Endpoint is disabled or archived.")

    try:
        version, detail = _probe(settings, e, c)
        health = "healthy"
    except (SecretUnavailable, ProbeError) as exc:
        version, detail, health = None, exc.message, "unhealthy"
    except Exception:  # driver bug or unexpected failure: never leak internals
        log.exception("probe_crashed", extra={"endpoint_id": str(e.id), "engine": c.engine})
        version, detail, health = None, "The connection test failed unexpectedly.", "unhealthy"

    previous = e.health_status
    e.health_status, e.health_detail = health, detail[:500]
    e.health_checked_at = datetime.now(UTC)
    if health == "healthy":
        e.engine_version = version
    if manual or previous != health:
        record_event(
            session,
            AuditInput(
                actor=actor,
                action="endpoint.test" if manual else "endpoint.health_changed",
                outcome="success" if health == "healthy" else "failure",
                target=f"endpoint:{e.id}",
                environment_id=env.id,
                before={"health_status": previous},
                after={"health_status": health, "engine_version": e.engine_version},
                detail={"message": e.health_detail},
            ),
        )
    session.commit()
    log.info(
        "endpoint_checked",
        extra={"endpoint_id": str(e.id), "engine": c.engine, "health": health},
    )
    return CheckOutcome(e.id, health, e.engine_version, e.health_detail or "")


def active_endpoint_ids(session: Session) -> list[UUID]:
    rows = (
        session.query(Endpoint.id)
        .join(Cluster, Cluster.id == Endpoint.cluster_id)
        .join(Environment, Environment.id == Cluster.environment_id)
        .filter(
            Endpoint.status == "active", Cluster.status == "active", Environment.status == "active"
        )
    )
    return [r[0] for r in rows.all()]


@dataclass(frozen=True)
class ReachRow:
    environment: str
    cluster: str
    endpoint: str
    engine: str
    target: str  # host:port as configured
    tls_mode: str
    network: str  # ok | not allowed | unreachable
    health: str  # healthy | unhealthy | skipped
    detail: str


def network_step(host: str, port: int, networks: list[str], timeout: float) -> tuple[str, str]:
    """Allowlist and a plain TCP connect to the checked address: no login, no secret."""
    try:
        address = allowed_address(host, port, networks)
    except ProbeError as exc:
        return "not allowed", exc.message
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return "ok", f"TCP connect to {address}:{port} succeeded."
    except OSError as exc:
        reason = "timed out" if isinstance(exc, TimeoutError) else type(exc).__name__
        return "unreachable", f"TCP connect to {address}:{port} failed ({reason})."


def reachability_report(session: Session, settings: Settings, actor: Actor) -> list[ReachRow]:
    """Deployment check (14b): every active endpoint, network first, then the normal audited
    connection test (login and TLS) when the network step passes. Run in a worker."""
    rows: list[ReachRow] = []
    for endpoint_id in active_endpoint_ids(session):
        loaded = load_endpoint(session, endpoint_id, lock=False)
        if loaded is None:
            continue
        e, c, env = loaded
        base = (env.name, c.name, e.name, c.engine, f"{e.host}:{e.port}", e.tls_mode)
        session.rollback()
        network, detail = network_step(
            e.host, e.port, settings.endpoint_allowed_networks, settings.connect_timeout_seconds
        )
        if network != "ok":
            rows.append(ReachRow(*base, network, "skipped", detail))
            continue
        out = check_endpoint(session, settings, endpoint_id, actor, manual=True)
        rows.append(ReachRow(*base, network, out.health, out.detail))
    return rows


FIGURES_KEEP_HOURS = 48


def collect_figures(session: Session, settings: Settings, endpoint_id: UUID) -> bool:
    """After a healthy scheduled check: store a few figures for the dashboard (D-091).
    A failure is stored as a short scrubbed message; nothing is retried."""
    from app.adapters.monitoring import figures
    from app.modules.monitoring.models import EndpointMetric

    loaded = load_endpoint(session, endpoint_id, lock=False)
    if loaded is None:
        return False
    e, c, _env = loaded
    data: dict[str, object] = {}
    error = None
    try:
        target, ref, secrets = build_target(settings, e, c)
        try:
            data = figures(target)
        except ProbeError:
            forget_secret(secrets, ref)
            raise
    except (SecretUnavailable, ProbeError) as exc:
        error = exc.message[:500]
    except Exception:
        log.exception("figures_crashed", extra={"endpoint_id": str(e.id), "engine": c.engine})
        error = "Reading figures failed unexpectedly."
    session.add(EndpointMetric(endpoint_id=e.id, figures=data, error=error))
    session.commit()
    return error is None


def purge_figures(session: Session) -> int:
    from sqlalchemy import delete, text

    from app.modules.monitoring.models import EndpointMetric

    res = session.execute(
        delete(EndpointMetric).where(
            EndpointMetric.collected_at < text(f"now() - interval '{FIGURES_KEEP_HOURS} hours'")
        )
    )
    session.commit()
    return res.rowcount or 0  # type: ignore[attr-defined]
