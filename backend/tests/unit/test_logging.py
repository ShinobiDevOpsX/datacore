import json
import logging

import pytest

from app.core.config import Settings
from app.core.logging import REDACTED, JsonFormatter, redact, redact_text, request_id_var


@pytest.mark.parametrize(
    ("raw", "leak"),
    [
        ("postgresql+psycopg://admin:s3cr3t@db:5432/x", "s3cr3t"),
        ("redis://:hunter2@redis:6379/0", "hunter2"),
        ("password=topsecret host=db", "topsecret"),
        ("token: abc.def.ghi", "abc.def.ghi"),
        ('api_key="k-123"', "k-123"),
        ("Authorization: Bearer eyJhbGciOi.payload.sig", "eyJhbGciOi.payload.sig"),
    ],
)
def test_redact_text_removes_secrets(raw: str, leak: str) -> None:
    out = redact_text(raw)
    assert leak not in out and REDACTED in out


def test_redact_keys_recursively() -> None:
    data = {"user": "a", "Password": "x", "nested": [{"api_key": "y", "ok": 1}], "dsn": "z"}
    out = redact(data)
    assert out == {
        "user": "a",
        "Password": REDACTED,
        "nested": [{"api_key": REDACTED, "ok": 1}],
        "dsn": REDACTED,
    }


def test_json_formatter_redacts_and_includes_request_id() -> None:
    token = request_id_var.set("req-12345678")
    try:
        record = logging.makeLogRecord(
            {"msg": "connect postgresql://u:pw123@h/db", "levelname": "INFO", "name": "t"}
        )
        record.connection_string = "postgresql://u:pw123@h/db"
        out = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert "pw123" not in json.dumps(out)
    assert out["request_id"] == "req-12345678"
    assert out["extra"]["connection_string"] == REDACTED


def test_settings_never_reveal_secrets_in_repr() -> None:
    s = Settings(
        database_url="postgresql+psycopg://u:verysecret@h/db",
        redis_url="redis://h:6379/0",
        secret_key="k" * 40,
        data_key="d" * 40,
    )
    assert "verysecret" not in repr(s) and "verysecret" not in str(s.model_dump())


def test_settings_errors_never_echo_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import SettingsError, load_settings

    monkeypatch.setenv("DATACORE_DATABASE_URL", "postgresql+psycopg://u:leakme123@h/db")
    monkeypatch.delenv("DATACORE_REDIS_URL", raising=False)
    monkeypatch.setenv("DATACORE_MAX_REQUEST_BYTES", "not-a-number-leakme123")
    with pytest.raises(SettingsError) as info:
        load_settings()
    msg = str(info.value)
    assert "leakme123" not in msg
    assert "DATACORE_REDIS_URL (missing)" in msg and "DATACORE_MAX_REQUEST_BYTES" in msg
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_malformed_dsn_error_never_echoes_value() -> None:
    from app.core.config import SettingsError

    s = Settings(
        database_url="not a url leakme456",
        redis_url="redis://h:6379/0",
        secret_key="k" * 40,
        data_key="d" * 40,
    )
    with pytest.raises(SettingsError) as info:
        s.database_dsn()
    assert "leakme456" not in str(info.value) and "DATACORE_DATABASE_URL" in str(info.value)
