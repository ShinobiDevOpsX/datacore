"""Production bootstrap and settings policy (Phase 14a). No network beyond loopback."""

import json
import stat
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from app.core import bootstrap as b
from app.core.config import Settings

SECRETS = {
    "DATACORE_SECRET_KEY": "s" * 40,
    "DATACORE_OWNER_DATABASE_URL": "postgresql+psycopg://datacore:ownerpw@db/datacore",
    "DATACORE_REDIS_URL": "redis://default:Abcdefghijklmnopqrstuvwx-1@redis:6379/0",
}


@pytest.fixture
def infisical() -> Iterator[tuple[str, list[str]]]:
    asked: list[str] = []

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
            if body.get("clientSecret") != "the-client-secret":
                return self._send(401, {})
            self._send(200, {"accessToken": "tok", "expiresIn": 600})

        def do_GET(self) -> None:
            u = urlparse(self.path)
            q = parse_qs(u.query)
            assert self.headers["Authorization"] == "Bearer tok"
            assert q["environment"] == ["prod"] and q["secretPath"] == ["/datacore"]
            name = unquote(u.path.rsplit("/", 1)[1])
            asked.append(name)
            if name not in SECRETS:
                return self._send(404, {})
            self._send(200, {"secret": {"secretValue": SECRETS[name]}})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()


def _env(tmp_path: Path, url: str, keys: str, **extra: str) -> dict[str, str]:
    secret = tmp_path / "client_secret"
    secret.write_text("the-client-secret\n")
    return {
        "DATACORE_INFISICAL_URL": url,
        "DATACORE_INFISICAL_CLIENT_ID": "cid",
        "DATACORE_INFISICAL_CLIENT_SECRET_FILE": str(secret),
        "DATACORE_BOOTSTRAP_PROJECT": "datacore",
        "DATACORE_BOOTSTRAP_ENVIRONMENT": "prod",
        "DATACORE_BOOTSTRAP_PATH": "/datacore",
        "DATACORE_BOOTSTRAP_KEYS": keys,
        **extra,
    }


def test_parse_keys() -> None:
    keys = b.parse_keys("A, B=C ,?D,")
    assert [(k.name, k.target, k.optional) for k in keys] == [
        ("A", "A", False),
        ("B", "C", False),
        ("D", "D", True),
    ]
    for bad in ("", "a-lower", "A=b c", "A,B=A", "=A"):
        with pytest.raises(b.BootstrapError):
            b.parse_keys(bad)


def test_fetch_maps_and_skips_optional(tmp_path: Path, infisical: tuple[str, list[str]]) -> None:
    url, asked = infisical
    env = _env(
        tmp_path,
        url,
        "DATACORE_SECRET_KEY,DATACORE_OWNER_DATABASE_URL=DATACORE_DATABASE_URL,?DATACORE_SMTP_PASSWORD",
    )
    found, client_secret = b.fetch(env, sleep=0)
    assert found == {
        "DATACORE_SECRET_KEY": SECRETS["DATACORE_SECRET_KEY"],
        "DATACORE_DATABASE_URL": SECRETS["DATACORE_OWNER_DATABASE_URL"],
    }
    assert client_secret == "the-client-secret"
    # Only the listed secrets are read.
    assert asked == ["DATACORE_SECRET_KEY", "DATACORE_OWNER_DATABASE_URL", "DATACORE_SMTP_PASSWORD"]


def test_fetch_refuses_missing_and_bad_setup(
    tmp_path: Path,
    infisical: tuple[str, list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, _ = infisical
    with pytest.raises(b.BootstrapError, match="DATACORE_DATA_KEY was not found"):
        b.fetch(_env(tmp_path, url, "DATACORE_SECRET_KEY,DATACORE_DATA_KEY"), sleep=0)
    env = _env(tmp_path, url, "DATACORE_SECRET_KEY")
    Path(env["DATACORE_INFISICAL_CLIENT_SECRET_FILE"]).write_text("wrong")
    with pytest.raises(b.BootstrapError, match="refused"):
        b.fetch(env, sleep=0)
    env["DATACORE_INFISICAL_CLIENT_SECRET_FILE"] = str(tmp_path / "missing")
    with pytest.raises(b.BootstrapError, match="can't be read"):
        b.fetch(env, sleep=0)
    with pytest.raises(b.BootstrapError, match="DATACORE_BOOTSTRAP_PROJECT"):
        b.fetch({**_env(tmp_path, url, "X"), "DATACORE_BOOTSTRAP_PROJECT": ""}, sleep=0)
    # main reports problems without values and exits with EX_CONFIG.
    for name, value in _env(tmp_path, url, "DATACORE_DATA_KEY").items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DATACORE_BOOTSTRAP_SECRETS", "infisical")
    assert b.main(["--", "true"]) == b.EX_CONFIG
    err = capsys.readouterr().err
    assert "DATACORE_DATA_KEY was not found" in err and "the-client-secret" not in err


def test_child_env_gives_client_secret_only_to_secret_readers() -> None:
    found = {"DATACORE_SECRET_KEY": "v"}
    api = b.child_env({"DATACORE_INFISICAL_CLIENT_SECRET": "stale"}, found, "cs")
    assert api["DATACORE_SECRET_KEY"] == "v" and "DATACORE_INFISICAL_CLIENT_SECRET" not in api
    worker = b.child_env({"DATACORE_SECRET_PROVIDER": "infisical"}, found, "cs")
    assert worker["DATACORE_INFISICAL_CLIENT_SECRET"] == "cs"


def _proc(root: Path, pid: int, ppid: int, cmd: bytes, env: bytes = b"") -> None:
    d = root / str(pid)
    d.mkdir()
    (d / "cmdline").write_bytes(cmd)
    (d / "stat").write_text(f"{pid} (x y) S {ppid} 1 1")
    (d / "environ").write_bytes(env)


def test_main_process_env(tmp_path: Path) -> None:
    # With an init as PID 1, the main process is its (oldest) child; exec'd checks are not.
    _proc(tmp_path, 1, 0, b"/sbin/docker-init\0--\0python")
    _proc(tmp_path, 7, 1, b"celery\0worker", b"DATACORE_REDIS_URL=redis://x\0A=b=c\0")
    _proc(tmp_path, 40, 0, b"sh\0-c\0check")
    assert b.main_process_env(str(tmp_path)) == {"DATACORE_REDIS_URL": "redis://x", "A": "b=c"}
    plain = tmp_path / "plain"
    plain.mkdir()
    _proc(plain, 1, 0, b"uvicorn\0app", b"K=v\0")
    assert b.main_process_env(str(plain)) == {"K": "v"}
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    _proc(lonely, 1, 0, b"/sbin/docker-init")
    with pytest.raises(b.BootstrapError, match="isn't running"):
        b.main_process_env(str(lonely))


def test_redis_conf(tmp_path: Path) -> None:
    path = tmp_path / "redis.conf"
    b.write_redis_conf(str(path), SECRETS["DATACORE_REDIS_URL"])
    assert path.read_text() == "requirepass Abcdefghijklmnopqrstuvwx-1\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    for weak in (
        "redis://default:short@r/0",
        "redis://r/0",
        "redis://default:has%20space%22aaaaaaaaaaaaaaaaaaaa@r/0",
    ):
        with pytest.raises(b.BootstrapError, match="24\\+ characters"):
            b.redis_conf(weak)


def test_secret_files(tmp_path: Path) -> None:
    assert b.parse_files(" A=/run/x/a ,B=/b,") == [("A", "/run/x/a"), ("B", "/b")]
    for bad in ("A=relative", "a=/x", "A=/run/../etc/x", "A"):
        with pytest.raises(b.BootstrapError):
            b.parse_files(bad)
    path = tmp_path / "token"
    b.write_secret_file(str(path), "tok-123")
    assert path.read_text() == "tok-123" and stat.S_IMODE(path.stat().st_mode) == 0o440
    # A recreated writer replaces its own read-only file (redeploys, 14d).
    b.write_secret_file(str(path), "tok-456")
    assert path.read_text() == "tok-456" and stat.S_IMODE(path.stat().st_mode) == 0o440
    assert [p.name for p in tmp_path.iterdir()] == ["token"]
    with pytest.raises(b.BootstrapError, match="Can't write"):
        b.write_secret_file(str(tmp_path / "missing" / "x"), "v")


BASE: dict[str, Any] = {
    "database_url": "postgresql://x",
    "redis_url": "redis://x",
    "secret_key": "k" * 32,
    "data_key": "d" * 32,
}
PROD: dict[str, Any] = {
    **BASE,
    "env": "prod",
    "public_base_url": "https://datacore.example.com",
    "webauthn_rp_id": "datacore.example.com",
    "webauthn_origins": ["https://datacore.example.com"],
    "smtp_host": "smtp.example.com",
}


def test_production_settings_refuse_dev_defaults() -> None:
    assert Settings(**PROD).env == "prod"
    with pytest.raises(ValueError) as exc:
        Settings(**BASE, env="prod")
    message = str(exc.value)
    for name in (
        "DATACORE_PUBLIC_BASE_URL",
        "DATACORE_WEBAUTHN_RP_ID",
        "DATACORE_WEBAUTHN_ORIGINS",
        "DATACORE_SMTP_HOST",
    ):
        assert name in message
    for change, name in (
        ({"session_cookie_secure": False}, "SESSION_COOKIE_SECURE"),
        ({"metrics_enabled": True}, "METRICS_TOKEN"),
        ({"webauthn_origins": ["http://datacore.example.com"]}, "WEBAUTHN_ORIGINS"),
        ({"public_base_url": "https://app.localhost"}, "PUBLIC_BASE_URL"),
    ):
        with pytest.raises(ValueError, match=name):
            Settings(**{**PROD, **change})
    assert Settings(**{**PROD, "metrics_enabled": True, "metrics_token": "t" * 32}).metrics_enabled
    # Development and staging keep their defaults.
    assert Settings(**BASE, env="staging").env == "staging"
