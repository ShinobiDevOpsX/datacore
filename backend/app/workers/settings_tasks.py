"""Settings page (Phase 16a, D-115), interactive queue, `settings.read` organization-wide.

The secret provider, the allowed endpoint networks and the routes to Prometheus and Grafana
belong to the workers (D-043, D-093), so the API asks a worker what *it* is configured with
and has it run the integration tests.

- `datacore.settings.describe`: the workers' integration settings. Secret values are never
  returned, only whether each is set.
- `datacore.settings.test`: one integration test. Infisical: sign in only (no secret is
  read). Development secrets file: readable JSON, number of entries. Prometheus: one
  constant query. Grafana: its unauthenticated health endpoint."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Literal

from app.modules.access.authz import ScopePath
from app.workers.base import JobPayload
from app.workers.celery_app import celery_app
from app.workers.sql_tasks import _Replying

GRAFANA_TIMEOUT = 5.0
GRAFANA_MAX_BYTES = 65_536


class CheckPayload(JobPayload):
    integration: Literal["secrets", "prometheus", "grafana"]


class _OrgReplying(_Replying):
    abstract = True
    required_permission = "settings.read"

    def scope_for(self, payload: JobPayload) -> ScopePath:
        from app.modules.access.service import ORG_SCOPE

        return ORG_SCOPE


def describe_worker(settings: Any) -> dict[str, Any]:
    prom_auth = "none"
    if settings.prometheus_secret_ref:
        prom_auth = "basic" if settings.prometheus_username else "bearer"
    return {
        "secret_provider": settings.secret_provider,
        "infisical_url": settings.infisical_url,
        "infisical_client_id_set": bool(settings.infisical_client_id),
        "infisical_client_secret_set": settings.infisical_client_secret is not None,
        "secret_cache_seconds": settings.secret_cache_seconds,
        "allowed_networks": list(settings.endpoint_allowed_networks),
        "connect_timeout_seconds": settings.connect_timeout_seconds,
        "health_interval_seconds": settings.health_interval_seconds,
        "prometheus_url": settings.prometheus_url,
        "prometheus_auth": prom_auth,
        "grafana_url": settings.grafana_url,
    }


class DescribeTask(_OrgReplying):
    name = "datacore.settings.describe"

    def execute(self, payload: JobPayload) -> Any:
        from app.core.config import get_settings

        return describe_worker(get_settings())


def _test_secrets(settings: Any) -> tuple[bool, str]:
    from app.integrations.secrets import InfisicalProvider, SecretUnavailable

    mode = settings.secret_provider
    if mode == "infisical":
        if not (
            settings.infisical_url
            and settings.infisical_client_id
            and settings.infisical_client_secret
        ):
            return False, "Infisical is selected but its address or machine identity is missing."
        p = InfisicalProvider(
            settings.infisical_url,
            settings.infisical_client_id,
            settings.infisical_client_secret.get_secret_value(),
            settings.connect_timeout_seconds,
        )
        try:
            p._access_token()  # sign-in only; no secret is read
        except SecretUnavailable as exc:
            return False, exc.message
        return True, "Signed in to Infisical with the machine identity."
    if mode == "dev_file":
        path = settings.dev_secrets_file
        if not path:
            return False, "The development secrets file isn't set."
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return False, "The development secrets file doesn't exist yet."
        except (OSError, ValueError):
            return False, "The development secrets file can't be read as JSON."
        if not isinstance(data, dict):
            return False, "The development secrets file must hold a JSON object."
        return True, f"Development secrets file readable: {len(data)} entries."
    return False, "No secret provider is set up, so endpoint passwords can't be read."


def _test_prometheus(settings: Any) -> tuple[bool, str]:
    from app.adapters.base import ProbeError
    from app.integrations.prometheus import Client

    if not settings.prometheus_url:
        return False, "Prometheus isn't set up (DATACORE_PROMETHEUS_URL)."
    try:
        targets = Client(settings).instant("count(up)")
    except ProbeError as exc:
        return False, exc.message
    if targets is None:
        return True, "Prometheus answered, but it has no scrape targets."
    return True, f"Prometheus answered: {int(targets)} scrape targets."


def _test_grafana(settings: Any) -> tuple[bool, str]:
    if not settings.grafana_url:
        return False, "Grafana isn't set up (DATACORE_GRAFANA_URL)."
    url = settings.grafana_url.rstrip("/") + "/api/health"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=GRAFANA_TIMEOUT) as resp:  # noqa: S310
            raw = resp.read(GRAFANA_MAX_BYTES)
    except urllib.error.HTTPError as exc:
        return False, f"Grafana answered HTTP {exc.code}."
    except (urllib.error.URLError, OSError, ValueError):
        return False, "Grafana couldn't be reached from the workers."
    try:
        body = json.loads(raw)
    except ValueError:
        return False, "Grafana's health check didn't return JSON."
    version = body.get("version") if isinstance(body, dict) else None
    if isinstance(body, dict) and body.get("database") not in (None, "ok"):
        return False, "Grafana is up, but reports its database isn't OK."
    suffix = f" (version {version})" if isinstance(version, str) and len(version) < 40 else ""
    return True, f"Grafana is reachable{suffix}."


class CheckTask(_OrgReplying):
    name = "datacore.settings.test"
    payload_model = CheckPayload

    def execute(self, payload: JobPayload) -> Any:
        from app.core.config import get_settings

        assert isinstance(payload, CheckPayload)
        settings = get_settings()
        runner = {
            "secrets": _test_secrets,
            "prometheus": _test_prometheus,
            "grafana": _test_grafana,
        }[payload.integration]
        passed, message = runner(settings)
        return {"passed": passed, "message": message}


describe = celery_app.register_task(DescribeTask())
check = celery_app.register_task(CheckTask())
