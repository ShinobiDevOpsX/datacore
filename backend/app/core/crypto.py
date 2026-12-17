"""Application-level encryption for secrets DataCore must read back (SEC §4: never plaintext).

Keys are derived from DATACORE_DATA_KEY with HKDF, one per purpose, so a key used for one
kind of data can't decrypt another. Ciphertexts carry a version prefix for later rotation.
"""

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_VERSION = "v1"


class DecryptionError(Exception):
    pass


def derive_key(master: str, purpose: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=f"datacore:{purpose}".encode()
    ).derive(master.encode())


def encrypt(master: str, purpose: str, plaintext: bytes, *, aad: bytes) -> str:
    """AES-256-GCM. `aad` binds the ciphertext to its owner row (it can't be moved)."""
    nonce = os.urandom(12)
    ct = AESGCM(derive_key(master, purpose)).encrypt(nonce, plaintext, aad)
    return f"{_VERSION}:{base64.urlsafe_b64encode(nonce + ct).decode()}"


def decrypt(master: str, purpose: str, token: str, *, aad: bytes) -> bytes:
    version, _, body = token.partition(":")
    if version != _VERSION or not body:
        raise DecryptionError("unsupported ciphertext version")
    try:
        raw = base64.urlsafe_b64decode(body)
        return AESGCM(derive_key(master, purpose)).decrypt(raw[:12], raw[12:], aad)
    except Exception as exc:
        raise DecryptionError("decryption failed") from exc


def keyed_hash(master: str, purpose: str, value: str) -> str:
    """HMAC-SHA256 for lookup hashes of high-entropy one-time values (recovery codes)."""
    return hmac.new(derive_key(master, purpose), value.encode(), hashlib.sha256).hexdigest()
