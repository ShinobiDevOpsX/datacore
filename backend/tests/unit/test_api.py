from collections.abc import Iterator

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.api import health
from app.core.config import Settings
from app.main import create_app
from app.modules.access.authz import PermissionDenied


def _settings(**kw: object) -> Settings:
    base: dict[str, object] = {
        "env": "test",
        "database_url": "postgresql+psycopg://t:t@127.0.0.1:1/t",
        "redis_url": "redis://127.0.0.1:1/0",
        "max_request_bytes": 64,
        "secret_key": "x" * 40,
        "data_key": "d" * 40,
    }
    base.update(kw)
    return Settings(**base)  # type: ignore[arg-type]


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(_settings())
    extra = APIRouter()

    @extra.post("/api/_echo")
    async def echo() -> dict[str, str]:
        return {"ok": "yes"}

    @extra.get("/api/_denied")
    async def denied() -> None:
        raise PermissionDenied("environment.read", "no_grant")

    @extra.get("/api/_boom")
    async def boom() -> None:
        raise RuntimeError("db password=hunter2 exploded")

    app.include_router(extra)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def test_live(client: TestClient) -> None:
    r = client.get("/api/health/live")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_security_headers_present(client: TestClient) -> None:
    h = client.get("/api/health/live").headers
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["cache-control"] == "no-store"
    assert "strict-transport-security" not in h  # off unless behind TLS


def test_request_id_generated_and_unsafe_inbound_replaced(client: TestClient) -> None:
    r = client.get("/api/health/live")
    assert len(r.headers["x-request-id"]) == 36
    r = client.get("/api/health/live", headers={"x-request-id": "bad id\r\ninjected"})
    assert "injected" not in r.headers["x-request-id"]
    r = client.get("/api/health/live", headers={"x-request-id": "abcdef12-3456"})
    assert r.headers["x-request-id"] == "abcdef12-3456"


def test_body_size_limit(client: TestClient) -> None:
    assert client.post("/api/_echo", content=b"x" * 10).status_code == 200
    r = client.post("/api/_echo", content=b"x" * 65)
    assert r.status_code == 413 and r.json()["error"]["code"] == "request_too_large"


def test_permission_denied_maps_to_generic_403(client: TestClient) -> None:
    r = client.get("/api/_denied")
    assert r.status_code == 403
    assert r.json()["error"] == {
        "code": "forbidden",
        "message": "Not permitted.",
        "request_id": r.headers["x-request-id"],
    }


def test_unhandled_error_is_generic_and_leaks_nothing(client: TestClient) -> None:
    r = client.get("/api/_boom")
    assert r.status_code == 500
    assert "hunter2" not in r.text and "RuntimeError" not in r.text
    assert r.json()["error"]["code"] == "internal_error"


def test_unknown_route_404_shape(client: TestClient) -> None:
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_docs_disabled_outside_dev(client: TestClient) -> None:
    assert client.get("/api/docs").status_code == 404
    assert client.get("/api/openapi.json").status_code == 404


def test_ready_reports_503_without_leaking_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail() -> str:
        raise ConnectionError("could not connect to 10.0.0.5:5432 password=x")

    async def ok() -> str:
        return "ok"

    monkeypatch.setattr(health, "_check_db", fail)
    monkeypatch.setattr(health, "_check_redis", ok)
    r = client.get("/api/health/ready")
    assert r.status_code == 503
    assert r.json() == {"status": "fail", "checks": {"database": "fail", "redis": "ok"}}
    assert "10.0.0.5" not in r.text


def test_ready_ok(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok() -> str:
        return "ok"

    monkeypatch.setattr(health, "_check_db", ok)
    monkeypatch.setattr(health, "_check_redis", ok)
    r = client.get("/api/health/ready")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_cors_disabled_by_default(client: TestClient) -> None:
    r = client.get("/api/health/live", headers={"origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
