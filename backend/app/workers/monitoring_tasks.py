"""Prometheus reads for the monitoring dashboard (Phase 12b, D-093), interactive queue.

- `datacore.monitoring.prometheus` (`monitoring.read` on the endpoint): current server and
  container figures for the endpoint's mapped host, or one measure over time. The mapping
  is read here from DataCore's database, never taken from the request.
- `datacore.monitoring.labels` (`monitoring.manage`, organization-wide): host names, or a
  host's container names, for the admin's mapping form."""

from __future__ import annotations

import time
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from app.modules.access.authz import ScopePath
from app.workers.base import JobPayload
from app.workers.celery_app import celery_app
from app.workers.sql_tasks import _Replying

NOW_MEASURES = ("cpu_percent", "memory_percent", "disk_percent", "load1")
CONTAINER_MEASURES = ("container_cpu_cores", "container_memory_bytes")


class PrometheusPayload(JobPayload):
    endpoint_id: UUID
    op: Literal["now", "range"]
    measure: str = Field(default="", max_length=32)
    hours: int = Field(default=24, ge=1, le=48)


class LabelsPayload(JobPayload):
    host: str | None = Field(default=None, max_length=128)


def _mapping(endpoint_id: UUID) -> tuple[Any, str]:
    from app.adapters.base import ProbeError
    from app.core.db import sync_sessions
    from app.integrations.prometheus import Mapping
    from app.modules.environments.connectivity import load_endpoint
    from app.modules.monitoring.models import MonitoringTarget

    with sync_sessions()() as session:
        loaded = load_endpoint(session, endpoint_id, lock=False)
        if loaded is None:
            raise PermissionError("endpoint not found")
        _e, c, _env = loaded
        t = session.get(MonitoringTarget, endpoint_id)
        if t is None:
            raise ProbeError("This endpoint isn't mapped to a Prometheus host yet.")
        return Mapping(t.host, t.container), c.engine


class PrometheusReadTask(_Replying):
    name = "datacore.monitoring.prometheus"
    payload_model = PrometheusPayload
    required_permission = "monitoring.read"

    def endpoint_of(self, payload: JobPayload) -> UUID:
        assert isinstance(payload, PrometheusPayload)
        return payload.endpoint_id

    def execute(self, payload: JobPayload) -> Any:
        from app.core.config import get_settings
        from app.integrations.prometheus import Client, query_for

        assert isinstance(payload, PrometheusPayload)
        settings = get_settings()
        m, engine = _mapping(payload.endpoint_id)
        client = Client(settings)
        if payload.op == "range":
            end = time.time()
            q = query_for(settings, payload.measure, m, engine)
            points = client.series(q, end - payload.hours * 3600, end)
            return {"points": [{"at": t, "value": v} for t, v in points]}
        keys = NOW_MEASURES + (CONTAINER_MEASURES if m.container else ())
        figures = {k: client.instant(query_for(settings, k, m, engine)) for k in keys}
        up = client.instant(query_for(settings, "exporter_up", m, engine))
        return {
            "host": m.host,
            "container": m.container,
            "figures": figures,
            "exporter_up": None if up is None else up >= 1,
        }


class LabelsTask(_Replying):
    name = "datacore.monitoring.labels"
    payload_model = LabelsPayload
    required_permission = "monitoring.manage"

    def scope_for(self, payload: JobPayload) -> ScopePath:
        from app.modules.access.service import ORG_SCOPE

        return ORG_SCOPE

    def execute(self, payload: JobPayload) -> Any:
        from app.core.config import get_settings
        from app.integrations.prometheus import Client, check_value

        assert isinstance(payload, LabelsPayload)
        settings = get_settings()
        client = Client(settings)
        host_label = settings.prometheus_host_label
        if payload.host is None:
            return {"hosts": client.label_values(host_label, "node_load1")}
        host = check_value(payload.host, "host")
        match = f'container_memory_working_set_bytes{{{host_label}="{host}"}}'
        return {"containers": client.label_values(settings.prometheus_container_label, match)}


prometheus_read = celery_app.register_task(PrometheusReadTask())
labels = celery_app.register_task(LabelsTask())
