"""Prometheus mapping and figures, Grafana links, DataCore /metrics (Phase 12b)."""
# ruff: noqa: E501  (long literal rows in test setup)

import json
import threading
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import ProbeError
from app.api.monitoring_api import grafana_url_ok
from app.core import config, rpc
from app.core.config import Settings
from app.integrations import prometheus, secrets
from app.integrations.prometheus import Client, Mapping, query_for
from app.modules.audit.models import AuditEvent
from app.workers.monitoring_tasks import LabelsTask, PrometheusReadTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host
from tests.integration.test_environments import _cluster, _endpoint, _env
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_monitoring import _grant
from tests.integration.test_transfers import _msg, _ok

pytestmark = pytest.mark.integration
PROM_REF = {"project": "datacore", "environment": "dev", "path": "/prom", "key": "TOKEN"}


class Stub:
    """A stand-in Prometheus HTTP API that records what DataCore asks."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                pass

            def do_GET(self) -> None:
                u = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(u.query)
                stub.requests.append(
                    {"path": u.path, "q": q, "auth": self.headers.get("Authorization")}
                )
                if self.headers.get("Authorization") != stub.expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return
                query = q.get("query", [""])[0]
                if u.path == "/api/v1/label/host/values":
                    data: Any = ["gear5", "tsukuyomi", 'bad"value']
                elif u.path == "/api/v1/label/name/values":
                    data = ["postgres17-staging", "redis-server"]
                elif u.path == "/api/v1/query_range":
                    data = {
                        "resultType": "matrix",
                        "result": [
                            {"metric": {}, "values": [[1, "10"], [61, "12.5"], [121, "NaN"]]}
                        ],
                    }
                else:
                    value = {
                        "node_cpu": "37.5",
                        "MemAvailable": "61.2",
                        "filesystem": "80",
                        "node_load1": "1.25",
                        "container_cpu": "0.5",
                        "working_set": "1048576",
                        "up{": "1",
                    }
                    hit = next((v for k, v in value.items() if k in query), None)
                    data = {
                        "resultType": "vector",
                        "result": [] if hit is None else [{"metric": {}, "value": [1, hit]}],
                    }
                body = json.dumps({"status": "success", "data": data}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.expected_auth: str | None = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def queries(self) -> list[str]:
        return [r["q"].get("query", [""])[0] for r in self.requests]


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Stub, dict[str, Any]]]:
    s = Stub()
    s.expected_auth = "Basic " + __import__("base64").b64encode(b"datacore:tok-123").decode()
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/prom/TOKEN": "tok-123"}))
    overrides = {
        "secret_provider": "dev_file",
        "dev_secrets_file": str(f),
        "prometheus_url": s.url,
        "prometheus_username": "datacore",
        "prometheus_secret_ref": json.dumps(PROM_REF),
        "grafana_url": "https://grafana.example.com/g",
    }
    settings = config.get_settings().model_copy(update=overrides)
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(secrets, "_provider", None)
    tasks = {
        "datacore.monitoring.prometheus": PrometheusReadTask,
        "datacore.monitoring.labels": LabelsTask,
    }

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield s, overrides
    s.server.shutdown()
    secrets._provider = None


def test_prometheus_api(engine: Any, stub: tuple[Stub, dict[str, Any]]) -> None:  # noqa: F811
    s, overrides = stub
    _, admin = make(engine, "admin")
    _, org_viewer = make(engine, "viewer")
    scoped_id, scoped = make(engine)
    with Browser(**overrides) as b, Browser(**overrides) as o, Browser(**overrides) as v:
        signed_in(b, admin)
        env, other = _env(b), _env(b)
        ep = _endpoint(b, _cluster(b, env["id"], "postgresql")["id"])
        ep2 = _endpoint(b, _cluster(b, other["id"], "redis")["id"], port=6379)
        _grant(engine, scoped_id, "viewer", other["id"])
        base = f"/api/monitoring/endpoints/{ep['id']}"
        cfg = _ok(b.get("/api/monitoring/config"))
        assert cfg == {
            "prometheus": True,
            "grafana_url": "https://grafana.example.com/g",
            "can_manage": True,
        }

        res = b.get(f"{base}/prometheus")
        assert res.status_code == 400 and "isn't mapped" in _msg(res)

        hosts = _ok(b.get("/api/monitoring/prometheus/labels"))["hosts"]
        assert hosts == ["gear5", "tsukuyomi"]  # a value DataCore can't quote safely is dropped
        assert s.requests[-1]["q"]["match[]"] == ["node_load1"]
        assert _ok(b.get("/api/monitoring/prometheus/labels?host=tsukuyomi"))["containers"] == [
            "postgres17-staging",
            "redis-server",
        ]
        assert s.requests[-1]["q"]["match[]"] == [
            'container_memory_working_set_bytes{host="tsukuyomi"}'
        ]
        assert b.get('/api/monitoring/prometheus/labels?host=a"b').status_code == 422

        assert b.post(f"{base}/target", {"host": 'x"}) or vector(1'}).status_code == 422
        assert (
            b.post(f"{base}/target", {"host": "tsukuyomi", "container": "a b"}).status_code == 422
        )
        assert (
            b.post(
                f"{base}/target", {"host": "tsukuyomi", "container": "postgres17-staging"}
            ).status_code
            == 204
        )
        row = next(r for r in _ok(b.get("/api/monitoring/endpoints")) if r["id"] == ep["id"])
        assert row["prom_host"] == "tsukuyomi" and row["prom_container"] == "postgres17-staging"

        now = _ok(b.get(f"{base}/prometheus"))
        assert now["host"] == "tsukuyomi" and now["exporter_up"] is True
        assert now["figures"] == {
            "cpu_percent": 37.5, "memory_percent": 61.2, "disk_percent": 80.0, "load1": 1.25,
            "container_cpu_cores": 0.5, "container_memory_bytes": 1048576.0,
        }  # fmt: skip
        qs = s.queries()
        assert any('node_cpu_seconds_total{host="tsukuyomi",mode="idle"}' in q for q in qs)
        assert any(
            'container_memory_working_set_bytes{host="tsukuyomi",name="postgres17-staging"}' in q
            for q in qs
        )
        assert any(q == 'max(up{host="tsukuyomi",job="integrations/postgres"})' for q in qs)
        assert all(r["auth"] == s.expected_auth for r in s.requests)

        rng = _ok(b.get(f"{base}/prometheus/range?measure=cpu_percent&hours=6"))
        assert rng["points"] == [
            {"at": 1.0, "value": 10.0},
            {"at": 61.0, "value": 12.5},
            {"at": 121.0, "value": None},
        ]
        step = int(s.requests[-1]["q"]["step"][0])
        assert step == 6 * 3600 // prometheus.RANGE_POINTS
        assert b.get(f"{base}/prometheus/range?measure=rate(up)&hours=6").status_code == 400
        assert b.get(f"{base}/prometheus/range?measure=cpu_percent&hours=49").status_code == 422

        # Org-wide viewer reads but can't map or list labels; a viewer elsewhere sees nothing.
        signed_in(o, org_viewer)
        assert _ok(o.get(f"{base}/prometheus"))["figures"]["load1"] == 1.25
        assert o.post(f"{base}/target", {"host": "gear5"}).status_code == 403
        assert o.get("/api/monitoring/prometheus/labels").status_code == 403
        assert o.post(f"{base}/target/delete").status_code == 403
        signed_in(v, scoped)
        assert v.get(f"{base}/prometheus").status_code == 404
        assert (
            v.get(f"/api/monitoring/endpoints/{ep2['id']}/prometheus").status_code == 400
        )  # in scope, not mapped

        # Wrong login: a clear refusal, never the token.
        s.expected_auth = "Basic nope"
        res = b.get(f"{base}/prometheus")
        assert (
            res.status_code == 400
            and "refused DataCore's login" in _msg(res)
            and "tok-123" not in res.text
        )
        s.expected_auth = None

        assert b.post(f"{base}/target/delete").status_code == 204
        assert b.post(f"{base}/target/delete").status_code == 404

    with Session(engine) as db:
        actions = list(
            db.scalars(
                select(AuditEvent.action)
                .where(
                    AuditEvent.target == f"endpoint:{ep['id']}",
                    AuditEvent.action.like("monitoring.%"),
                )
                .order_by(AuditEvent.id)
            )
        )
    assert actions == ["monitoring.target.set", "monitoring.target.clear"]


def test_not_configured(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser(prometheus_url=None, grafana_url=None) as b:
        signed_in(b, admin)
        ep = _endpoint(b, _cluster(b, _env(b)["id"], "postgresql")["id"])
        assert _ok(b.get("/api/monitoring/config"))["prometheus"] is False
        res = b.get(f"/api/monitoring/endpoints/{ep['id']}/prometheus")
        assert res.status_code == 400 and "isn't configured" in _msg(res)
        res = b.post(
            "/api/monitoring/grafana-links",
            {"title": "x", "url": "https://g/x", "endpoint_id": ep["id"]},
        )
        assert res.status_code == 400 and "isn't configured" in _msg(res)


def test_grafana_links(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    scoped_id, scoped = make(engine)
    g = "https://grafana.example.com/g"
    with Browser(grafana_url=g) as b, Browser(grafana_url=g) as v:
        signed_in(b, admin)
        env, other = _env(b), _env(b)
        ep = _endpoint(b, _cluster(b, env["id"], "postgresql")["id"])
        ep2 = _endpoint(b, _cluster(b, other["id"], "postgresql")["id"])
        _grant(engine, scoped_id, "viewer", other["id"])
        url = "/api/monitoring/grafana-links"
        for bad in ("https://evil.example.com/g/d/1", "http://grafana.example.com/g/d/1",
                    "https://grafana.example.com/other/d/1", "https://grafana.example.com/gx",
                    "https://user:pw@grafana.example.com/g/d/1", "javascript:alert(1)"):  # fmt: skip
            res = b.post(url, {"title": "x", "url": bad, "endpoint_id": ep["id"]})
            assert res.status_code == 400 and "must start with" in _msg(res), bad
        res = b.post(url, {"title": "x", "url": f"{g}/d/1"})
        assert res.status_code == 400 and "Choose an environment or an endpoint" in _msg(res)
        assert (
            b.post(
                url, {"title": "x", "url": f"{g}/d/1", "endpoint_id": str(uuid.uuid4())}
            ).status_code
            == 404
        )
        l1 = _ok(
            b.post(
                url,
                {
                    "title": "PG overview",
                    "url": f"{g}/d/pg?var-host=tsukuyomi",
                    "endpoint_id": ep["id"],
                },
            ),
            201,
        )["id"]
        l2 = _ok(
            b.post(url, {"title": "Env board", "url": f"{g}/d/env", "environment_id": other["id"]}),
            201,
        )["id"]
        l3 = _ok(
            b.post(url, {"title": "Other PG", "url": f"{g}/d/pg2", "endpoint_id": ep2["id"]}), 201
        )["id"]
        mine = {x["id"] for x in _ok(b.get(url))}
        assert {l1, l2, l3} <= mine

        signed_in(v, scoped)
        seen = {x["id"] for x in _ok(v.get(url))}
        assert l1 not in seen and {l2, l3} <= seen
        assert v.post(f"{url}/{l2}/delete").status_code == 403
        assert (
            v.post(url, {"title": "x", "url": f"{g}/d/1", "endpoint_id": ep2["id"]}).status_code
            == 403
        )

        assert b.post(f"{url}/{l1}/delete").status_code == 204
        assert b.post(f"{url}/{l1}/delete").status_code == 404
    with Session(engine) as db:
        actions = set(
            db.scalars(select(AuditEvent.action).where(AuditEvent.target == f"grafana_link:{l1}"))
        )
    assert actions == {"monitoring.grafana.add", "monitoring.grafana.remove"}


def test_metrics_endpoint(engine: Any) -> None:  # noqa: F811
    with Browser(metrics_enabled=False) as b:
        assert b.get("/metrics").status_code == 404
    with Browser(metrics_enabled=True, metrics_token=SecretStr("m-tok")) as b:
        assert b.get("/api/health/live").status_code == 200
        assert b.get("/metrics").status_code == 401
        assert b.c.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        r = b.c.get("/metrics", headers={"Authorization": "Bearer m-tok"})
        assert r.status_code == 200
        assert (
            'datacore_http_requests_total{method="GET",route="/api/health/live",status="200"}'
            in r.text
        )
        assert "m-tok" not in r.text


def test_real_prometheus() -> None:
    """The client against a real Prometheus v2.55.1 that scrapes itself."""
    s = config.get_settings().model_copy(
        update={"prometheus_url": f"http://{host('prom')}:9090", "prometheus_secret_ref": None}
    )
    c = Client(s)
    up = None
    for _ in range(60):  # the first scrape lands within its 15 s interval
        up = c.instant('max(up{job="prometheus"})')
        if up is not None:
            break
        time.sleep(1)
    assert up == 1.0
    assert c.label_values("job", "up") == ["prometheus"]
    end = time.time()
    pts = c.series('max(up{job="prometheus"})', end - 600, end)
    assert pts and pts[-1][1] == 1.0
    with pytest.raises(ProbeError, match="couldn't run"):
        c.instant("max(")
    bad = Client(s.model_copy(update={"prometheus_url": f"http://{host('prom')}:9"}))
    with pytest.raises(ProbeError, match="unreachable"):
        bad.instant("up")
    if TPW:
        assert TPW not in s.model_dump_json()


def test_units() -> None:
    s = Settings(prometheus_url="http://p:9090/", grafana_url="https://g.example.com/g/")
    assert s.prometheus_url == "http://p:9090" and s.grafana_url == "https://g.example.com/g"
    for bad in ("ftp://p", "http://u:p@p", "http://p/?x=1", "p:9090"):
        with pytest.raises(ValueError):
            Settings(prometheus_url=bad)
    m = Mapping("gear5", None)
    assert query_for(s, "load1", m) == 'max(node_load1{host="gear5"})'
    assert (
        query_for(s, "exporter_up", m, "redpanda")
        == 'max(up{host="gear5",job="integrations/kafka"})'
    )
    with pytest.raises(ProbeError, match="No container"):
        query_for(s, "container_cpu_cores", m)
    with pytest.raises(ProbeError, match="Unknown measure"):
        query_for(s, "sum(up)", m)
    with pytest.raises(ProbeError, match="characters"):
        query_for(s, "load1", Mapping('x"} or vector(1) #', None))
    custom = Settings(prometheus_host_label="instance", prometheus_container_label="container")
    assert (
        query_for(custom, "container_memory_bytes", Mapping("h1", "c1"))
        == 'sum(container_memory_working_set_bytes{instance="h1",container="c1"})'
    )
    assert grafana_url_ok("https://g.example.com", "https://g.example.com/d/1")
    assert grafana_url_ok("https://g.example.com/g", "https://G.example.com/g/d/1?var=x")
    assert not grafana_url_ok("https://g.example.com/g", "https://g.example.com.evil.io/g/d/1")
    assert not grafana_url_ok("https://g.example.com/g", "//g.example.com/g/d/1")
