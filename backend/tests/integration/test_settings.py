"""Settings page (Phase 16a, D-115): view-only status, integration tests in the worker,
admin-only, never a secret value."""

import base64
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import settings_api
from app.core import config, rpc
from app.integrations import secrets
from app.modules.audit.models import AuditEvent
from app.workers.settings_tasks import CheckTask, DescribeTask
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _ok
from tests.integration.test_mfa_flow import Browser

pytestmark = pytest.mark.integration

PROM_REF = {"project": "datacore", "environment": "dev", "path": "/prom", "key": "TOKEN"}
SMTP_SECRET = "smtp-pass-should-never-show"
INFISICAL_SECRET = "infisical-secret-should-never-show"
DEV_SECRET = "dev-file-value-should-never-show"


class Prometheus:
    """Answers `count(up)` with 3 targets when DataCore sends the expected login."""

    def __init__(self, expected_auth: str) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.headers.get("Authorization") != expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return
                data = {"resultType": "vector", "result": [{"metric": {}, "value": [1, "3"]}]}
                body = json.dumps({"status": "success", "data": data}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Grafana:
    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path != "/g/api/health":
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps({"database": "ok", "version": "12.1.0"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/g"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    prom = Prometheus("Basic " + base64.b64encode(b"datacore:tok-123").decode())
    graf = Grafana()
    f = tmp_path / "dev-secrets.json"
    f.write_text(json.dumps({"datacore/dev/prom/TOKEN": "tok-123", "x/y/z/K": DEV_SECRET}))
    overrides: dict[str, Any] = {
        "secret_provider": "dev_file",
        "dev_secrets_file": str(f),
        "endpoint_allowed_networks": ["10.0.0.0/8"],
        "prometheus_url": prom.url,
        "prometheus_username": "datacore",
        "prometheus_secret_ref": json.dumps(PROM_REF),
        "grafana_url": graf.url,
        "smtp_host": "mail.invalid",
        "smtp_username": "mailer",
        "smtp_password": SecretStr(SMTP_SECRET),
        "infisical_client_secret": SecretStr(INFISICAL_SECRET),
    }
    worker_settings = config.get_settings().model_copy(update=overrides)
    monkeypatch.setattr(config, "get_settings", lambda: worker_settings)
    monkeypatch.setattr(secrets, "_provider", None)
    tasks = {"datacore.settings.describe": DescribeTask, "datacore.settings.test": CheckTask}

    def dispatch(task: str, payload: dict[str, Any]) -> None:
        threading.Thread(target=tasks[task]().run, args=(payload,), daemon=True).start()

    monkeypatch.setattr(rpc, "dispatch", dispatch)
    yield overrides
    prom.server.shutdown()
    graf.server.shutdown()
    secrets._provider = None


def test_settings_page_shows_status_without_secrets(
    engine: Any,  # noqa: F811
    stack: dict[str, Any],
) -> None:
    _, admin = make(engine, "admin")
    _, viewer = make(engine, "viewer")
    with Browser(**stack) as b, Browser(**stack) as v:
        signed_in(b, admin)
        page = _ok(b.get("/api/settings"))
        raw = json.dumps(page)
        for secret in (SMTP_SECRET, INFISICAL_SECRET, DEV_SECRET, "tok-123"):
            assert secret not in raw
        assert page["worker_error"] is None
        w = page["worker"]
        assert w["secret_provider"] == "dev_file"
        assert w["allowed_networks"] == ["10.0.0.0/8"]
        assert w["prometheus_auth"] == "basic"
        assert w["infisical_client_secret_set"] is True
        assert page["api"]["smtp_host"] == "mail.invalid"
        assert page["api"]["smtp_login_set"] is True
        assert page["api"]["entra_sso"] == "not_built"
        keys = {p["key"] for p in page["policies"]}
        assert {"session_idle_minutes", "mfa_required", "lockout_threshold"} <= keys
        assert all(p["source"] == "config" for p in page["policies"])
        assert page["audit"]["events"] >= 1 and page["audit"]["bytes"] > 0

        # A viewer (no settings.read) is refused, and so is a signed-out request.
        signed_in(v, viewer)
        assert v.get("/api/settings").status_code == 403
        assert v.post("/api/settings/test/grafana").status_code == 403
    with Browser(**stack) as anon:
        assert anon.get("/api/settings").status_code == 401


def test_integration_tests_run_in_the_worker_and_are_audited(
    engine: Any,  # noqa: F811
    stack: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_id, admin = make(engine, "admin")
    sent: list[str] = []

    async def fake_send(_s: Any, to: str, _subj: str, _body: str) -> bool:
        sent.append(to)
        return True

    monkeypatch.setattr(settings_api, "send_mail", fake_send)
    with Browser(**stack) as b:
        signed_in(b, admin)
        out = {
            name: _ok(b.post(f"/api/settings/test/{name}"))
            for name in ("secrets", "prometheus", "grafana", "smtp")
        }
        assert out["secrets"]["passed"] and "2 entries" in out["secrets"]["message"]
        assert out["prometheus"]["passed"] and "3 scrape targets" in out["prometheus"]["message"]
        assert out["grafana"]["passed"] and "12.1.0" in out["grafana"]["message"]
        assert out["smtp"]["passed"] and sent == [admin]  # only to the admin's own address
        assert DEV_SECRET not in json.dumps(out)
        assert b.post("/api/settings/test/ldap").status_code == 422

    with Session(engine) as s:
        rows = s.execute(
            select(AuditEvent.target, AuditEvent.outcome).where(
                AuditEvent.action == "settings.test",
                AuditEvent.actor_id == admin_id,
            )
        ).all()
    assert sorted(t for t, _ in rows) == [
        "integration:grafana",
        "integration:prometheus",
        "integration:secrets",
        "integration:smtp",
    ]


def test_failed_tests_report_why(
    engine: Any,  # noqa: F811
    stack: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin = make(engine, "admin")
    broken = {
        **stack,
        "grafana_url": None,
        "smtp_host": None,
        "dev_secrets_file": "/nonexistent/dev-secrets.json",
    }
    worker_settings = config.get_settings().model_copy(update=broken)
    monkeypatch.setattr(config, "get_settings", lambda: worker_settings)
    with Browser(**broken) as b:
        signed_in(b, admin)
        g = _ok(b.post("/api/settings/test/grafana"))
        assert not g["passed"] and "isn't set up" in g["message"]
        m = _ok(b.post("/api/settings/test/smtp"))
        assert not m["passed"] and "No mail server" in m["message"]
        sec = _ok(b.post("/api/settings/test/secrets"))
        assert not sec["passed"] and "doesn't exist" in sec["message"]


def test_settings_page_survives_a_silent_worker(
    engine: Any,  # noqa: F811
    stack: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin = make(engine, "admin")
    monkeypatch.setattr(rpc, "dispatch", lambda *_: None)  # nobody answers
    # The real wait: a shorter one hid a Redis socket timeout that turned this into a 500.
    with Browser(**stack) as b:
        signed_in(b, admin)
        page = _ok(b.get("/api/settings"))
        assert page["worker"] is None and page["worker_error"] == "No worker answered in time."
        assert page["policies"]
