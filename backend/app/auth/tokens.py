"""Session token and CSRF token primitives."""

import hashlib
import hmac
import secrets


def new_session_token() -> str:
    return secrets.token_urlsafe(32)  # 256 bits


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token_for(secret_key: str, session_token_hash: str) -> str:
    """Synchronizer token bound to one session, derived so it needn't be stored."""
    mac = hmac.new(secret_key.encode(), b"csrf:" + session_token_hash.encode(), hashlib.sha256)
    return mac.hexdigest()


def csrf_matches(secret_key: str, session_token_hash: str, presented: str | None) -> bool:
    if not presented:
        return False
    return hmac.compare_digest(csrf_token_for(secret_key, session_token_hash), presented)
