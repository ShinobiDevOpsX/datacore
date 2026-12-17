"""Secret providers, allowlist and settings policy (Phase 3b). No network beyond loopback."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from app.adapters.base import ProbeError, allowed_address, scrub
from app.core.config import Settings
from app.integrations.secrets import (
    CachedProvider,
    DevFileProvider,
    InfisicalProvider,
    NoProvider,
    SecretRef,
    SecretUnavailable,
)

REF = SecretRef("datacore", "dev", "/pg/main", "PASSWORD")
BASE = {"database_url": "postgresql://x", "redis_url": "redis://x", "secret_key": "k" * 32}


def test_allowlist_refuses_by_default_and_outside_networks() -> None:
    with pytest.raises(ProbeError, match="No networks are allowed"):
        allowed_address("127.0.0.1", 5432, [])
    assert allowed_address("127.0.0.1", 5432, ["127.0.0.0/8"]) == "127.0.0.1"
    with pytest.raises(ProbeError, match="outside the allowed networks"):
        allowed_address("127.0.0.1", 5432, ["10.0.0.0/8"])
    with pytest.raises(ProbeError, match="could not be resolved"):
        allowed_address("no-such-host.invalid", 5432, ["0.0.0.0/0"])


def test_scrub_removes_secret_and_bounds_length() -> None:
    out = scrub("auth failed for pw s3cr3t-value\n" + "x" * 1000, "s3cr3t-value")
    assert "s3cr3t-value" not in out and "***" in out and len(out) <= 480


def test_dev_file_provider(tmp_path: Path) -> None:
    f = tmp_path / "secrets.json"
    f.write_text(json.dumps({"datacore/dev/pg/main/PASSWORD": "v1"}))
    assert REF.label() == "datacore/dev/pg/main/PASSWORD"
    assert DevFileProvider(str(f)).get(REF) == "v1"
    with pytest.raises(SecretUnavailable, match="was not found"):
        DevFileProvider(str(f)).get(SecretRef("datacore", "dev", "/", "OTHER"))
    with pytest.raises(SecretUnavailable, match="not set"):
        DevFileProvider(None).get(REF)
    with pytest.raises(SecretUnavailable):
        NoProvider().get(REF)


def test_cached_provider_ttl_and_forget() -> None:
    calls: list[SecretRef] = []

    class Inner:
        def get(self, ref: SecretRef) -> str:
            calls.append(ref)
            return f"v{len(calls)}"

    cache = CachedProvider(Inner(), ttl=60)
    assert cache.get(REF) == cache.get(REF) == "v1"
    cache.forget(REF)
    assert cache.get(REF) == "v2"
    assert CachedProvider(Inner(), ttl=0).get(REF) != CachedProvider(Inner(), ttl=0).get(REF)


@pytest.fixture
def fake_infisical() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"login": body})
            if body == {"clientId": "cid", "clientSecret": "csecret"}:
                self._send(200, {"accessToken": "tok", "expiresIn": 600})
            else:
                self._send(401, {"message": "bad"})

        def do_GET(self) -> None:
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            seen.append({"get": url.path, "q": q, "auth": self.headers.get("Authorization")})
            if self.headers.get("Authorization") != "Bearer tok":
                return self._send(401, {})
            if url.path.endswith("/PASSWORD") and q.get("secretPath") == "/pg/main":
                return self._send(200, {"secret": {"secretValue": "from-infisical"}})
            self._send(404, {})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()


def test_infisical_provider(fake_infisical: tuple[str, list[dict[str, Any]]]) -> None:
    url, seen = fake_infisical
    p = InfisicalProvider(url, "cid", "csecret", timeout=3)
    assert p.get(REF) == "from-infisical"
    assert p.get(REF) == "from-infisical"
    assert sum(1 for s in seen if "login" in s) == 1  # token reused
    get = next(s for s in seen if "get" in s)
    assert get["q"] == {"environment": "dev", "secretPath": "/pg/main", "workspaceSlug": "datacore"}
    pid = "6f1c2f0e-0000-4000-8000-000000000001"
    with pytest.raises(SecretUnavailable, match="was not found"):
        p.get(SecretRef(pid, "dev", "/other", "PASSWORD"))
    assert seen[-1]["q"]["workspaceId"] == pid
    with pytest.raises(SecretUnavailable, match="HTTP 401"):
        InfisicalProvider(url, "cid", "wrong", timeout=3).get(REF)
    with pytest.raises(SecretUnavailable, match="couldn't be reached"):
        InfisicalProvider("http://127.0.0.1:9", "cid", "csecret", timeout=1).get(REF)


def test_settings_policy() -> None:
    with pytest.raises(ValueError, match="dev_file"):
        Settings(**BASE, data_key="d" * 32, env="prod", secret_provider="dev_file")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Settings(**BASE, data_key="d" * 32, endpoint_allowed_networks=["not-a-cidr"])  # type: ignore[arg-type]
    ok = Settings(**BASE, data_key="d" * 32, endpoint_allowed_networks=["100.64.0.0/10"])  # type: ignore[arg-type]
    assert ok.secret_provider == "none"


def test_dial_address_uses_checked_ip_except_kafka_verify() -> None:
    from app.modules.environments.connectivity import dial_address

    # KI-029: no second DNS lookup, verify-full included.
    for engine in ("postgresql", "clickhouse", "redis"):
        for mode in ("disable", "require", "verify-full"):
            assert dial_address(engine, mode, "db.example", "100.64.0.5") == "100.64.0.5"
    assert dial_address("kafka", "verify-full", "k.example", "100.64.0.6") == "k.example"
    assert dial_address("redpanda", "require", "k.example", "100.64.0.6") == "100.64.0.6"


def test_redis_tls_names_host_but_dials_address(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.connection import SSLConnection

    from app.adapters.base import Target
    from app.adapters.redis_catalog import make_client

    seen: list[str] = []
    monkeypatch.setattr(
        SSLConnection, "_wrap_socket_with_ssl", lambda self, sock: seen.append(self.host)
    )
    t = Target("redis", "cache.example", 6380, "verify-full", 3.0, "100.64.0.7")
    client = make_client(t)
    conn = client.connection_pool.make_connection()
    assert conn.host == "100.64.0.7"
    conn._wrap_socket_with_ssl(None)
    assert seen == ["cache.example"] and conn.host == "100.64.0.7"
    assert conn.check_hostname is True
    client.close()
    plain = make_client(Target("redis", "cache.example", 6379, "disable", 3.0, "100.64.0.7"))
    assert not isinstance(plain.connection_pool.make_connection(), SSLConnection)
    plain.close()
