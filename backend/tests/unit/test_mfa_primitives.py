import base64

import pytest

from app.auth import totp
from app.core.crypto import DecryptionError, decrypt, encrypt, keyed_hash

# RFC 6238 Appendix B (SHA-1), truncated to 6 digits.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("t", "code"), [(59, "287082"), (1111111109, "081804"), (1234567890, "005924")]
)
def test_totp_rfc6238_vectors(t: int, code: str) -> None:
    assert totp.code_at(RFC_SECRET, totp.current_step(t)) == code


def test_totp_window_and_replay() -> None:
    now = 1_700_000_000.0
    step = totp.current_step(now)
    code = totp.code_at(RFC_SECRET, step)
    assert totp.verify(RFC_SECRET, code, last_step=None, now=now) == step
    assert totp.verify(RFC_SECRET, code, last_step=step, now=now) is None  # replay
    prev = totp.code_at(RFC_SECRET, step - 1)
    assert totp.verify(RFC_SECRET, prev, last_step=None, now=now) == step - 1  # drift
    old = totp.code_at(RFC_SECRET, step - 3)
    assert totp.verify(RFC_SECRET, old, last_step=None, now=now) is None


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", "12 34 5x"])
def test_totp_rejects_malformed(bad: str) -> None:
    assert totp.verify(RFC_SECRET, bad, last_step=None) is None


def test_totp_secret_and_uri() -> None:
    s = totp.generate_secret()
    assert len(s) == 32 and s != totp.generate_secret()
    uri = totp.provisioning_uri(s, "a@b.co", "DataCore")
    assert uri.startswith("otpauth://totp/DataCore%3Aa%40b.co?") and f"secret={s}" in uri


KEY = "m" * 40


def test_encrypt_roundtrip_and_binding() -> None:
    ct = encrypt(KEY, "p", b"seed", aad=b"owner-1")
    assert ct.startswith("v1:") and "seed" not in ct
    assert decrypt(KEY, "p", ct, aad=b"owner-1") == b"seed"
    assert encrypt(KEY, "p", b"seed", aad=b"owner-1") != ct  # random nonce
    for key, purpose, aad in [
        ("n" * 40, "p", b"owner-1"),
        (KEY, "q", b"owner-1"),
        (KEY, "p", b"x"),
    ]:
        with pytest.raises(DecryptionError):
            decrypt(key, purpose, ct, aad=aad)
    with pytest.raises(DecryptionError):
        decrypt(KEY, "p", "v0:" + ct[3:], aad=b"owner-1")


def test_keyed_hash_depends_on_key_and_purpose() -> None:
    h = keyed_hash(KEY, "r", "ABCDE12345")
    assert len(h) == 64
    assert h != keyed_hash("n" * 40, "r", "ABCDE12345")
    assert h != keyed_hash(KEY, "s", "ABCDE12345")
