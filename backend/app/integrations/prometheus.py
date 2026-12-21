"""Read-only Prometheus client with fixed queries (Phase 12b, D-093). Workers only.

Label values come from DataCore's own records (an admin's mapping), are checked against a
strict pattern and quoted, so nothing a user types becomes PromQL. Responses are capped."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from app.adapters.base import ProbeError, scrub
from app.core.config import Settings
from app.core.http import USER_AGENT

VALUE = re.compile(r"^[A-Za-z0-9_.:@/-]{1,128}$")
MAX_BYTES = 2 * 1024 * 1024
RANGE_POINTS = 120
EXPORTER_JOB = {
    "postgresql": "integrations/postgres",
    "clickhouse": "integrations/clickhouse",
    "redis": "integrations/redis",
    "kafka": "integrations/kafka",
    "redpanda": "integrations/kafka",
}

# measure -> (needs a container, PromQL template). {h} is the host matcher, {c} the
# container matcher; both are built by _matcher from checked values.
MEASURES: dict[str, tuple[bool, str]] = {
    "cpu_percent": (False, '100 * (1 - avg(rate(node_cpu_seconds_total{{{h},mode="idle"}}[5m])))'),
    "memory_percent": (
        False,
        "100 * (1 - sum(node_memory_MemAvailable_bytes{{{h}}})"
        " / sum(node_memory_MemTotal_bytes{{{h}}}))",
    ),
    "disk_percent": (
        False,
        '100 * max(1 - node_filesystem_avail_bytes{{{h},fstype!~"tmpfs|overlay|squashfs|ramfs"}}'
        ' / node_filesystem_size_bytes{{{h},fstype!~"tmpfs|overlay|squashfs|ramfs"}})',
    ),
    "load1": (False, "max(node_load1{{{h}}})"),
    "container_cpu_cores": (True, "sum(rate(container_cpu_usage_seconds_total{{{h},{c}}}[5m]))"),
    "container_memory_bytes": (True, "sum(container_memory_working_set_bytes{{{h},{c}}})"),
}


@dataclass(frozen=True)
class Mapping:
    host: str
    container: str | None


def check_value(value: str, what: str) -> str:
    if not VALUE.match(value):
        raise ProbeError(f"The {what} has characters DataCore doesn't allow in a Prometheus label.")
    return value


def _matcher(label: str, value: str) -> str:
    return f'{label}="{check_value(value, "label value")}"'


def query_for(settings: Settings, measure: str, m: Mapping, engine: str | None = None) -> str:
    h = _matcher(settings.prometheus_host_label, m.host)
    if measure == "exporter_up":
        job = EXPORTER_JOB.get(engine or "")
        if job is None:
            raise ProbeError("No exporter for this engine.")
        return f'max(up{{{h},job="{job}"}})'
    try:
        needs_container, template = MEASURES[measure]
    except KeyError:
        raise ProbeError("Unknown measure.") from None
    if needs_container and not m.container:
        raise ProbeError("No container is mapped for this endpoint.")
    c = _matcher(settings.prometheus_container_label, m.container) if m.container else ""
    return template.format(h=h, c=c)


class Client:
    def __init__(self, settings: Settings) -> None:
        if not settings.prometheus_url:
            raise ProbeError("Prometheus isn't configured (DATACORE_PROMETHEUS_URL).")
        self.base = settings.prometheus_url
        self.timeout = settings.prometheus_timeout_seconds
        self.auth: str | None = None
        self.secret: str | None = None
        if settings.prometheus_secret_ref:
            from app.integrations.secrets import SecretRef, provider

            ref = SecretRef.from_json(json.loads(settings.prometheus_secret_ref))
            self.secret = provider(settings).get(ref)
            if settings.prometheus_username:
                pair = f"{settings.prometheus_username}:{self.secret}".encode()
                self.auth = "Basic " + base64.b64encode(pair).decode()
            else:
                self.auth = f"Bearer {self.secret}"

    def get(self, path: str, params: list[tuple[str, str]]) -> Any:
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(  # noqa: S310
            url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
        )
        if self.auth:
            req.add_header("Authorization", self.auth)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                raw = resp.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ProbeError("Prometheus refused DataCore's login.") from None
            if exc.code in (400, 422):
                raise ProbeError("Prometheus couldn't run the query.") from None
            raise ProbeError(f"Prometheus answered HTTP {exc.code}.") from None
        except (urllib.error.URLError, OSError) as exc:
            raise ProbeError(scrub(f"Prometheus unreachable: {exc}", self.secret)) from None
        if len(raw) > MAX_BYTES:
            raise ProbeError("Prometheus returned more data than DataCore reads.")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ProbeError("Prometheus returned something that isn't JSON.") from None
        if not isinstance(body, dict) or body.get("status") != "success":
            raise ProbeError("Prometheus couldn't run the query.")
        return body.get("data")

    def instant(self, query: str) -> float | None:
        data = self.get("/api/v1/query", [("query", query)])
        result = (data or {}).get("result") or []
        if not result:
            return None
        return _number(result[0].get("value", [None, None])[1])

    def series(self, query: str, start: float, end: float) -> list[tuple[float, float | None]]:
        step = max(60, int((end - start) / RANGE_POINTS))
        data = self.get(
            "/api/v1/query_range",
            [("query", query), ("start", str(start)), ("end", str(end)), ("step", str(step))],
        )
        result = (data or {}).get("result") or []
        if not result:
            return []
        return [(float(t), _number(v)) for t, v in result[0].get("values", [])]

    def label_values(self, label: str, match: str) -> list[str]:
        data = self.get(f"/api/v1/label/{label}/values", [("match[]", match)])
        return sorted(v for v in (data or []) if isinstance(v, str) and VALUE.match(v))[:500]


def _number(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f or f in (float("inf"), float("-inf")) else round(f, 4)
