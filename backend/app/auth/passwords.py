"""Argon2id password hashing and policy (SEC §2)."""

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# OWASP-recommended Argon2id parameters, tuned for the API's 512 MiB container limit.
_hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2, type=Type.ID)

MIN_LENGTH = 12
MAX_LENGTH = 128  # bounds hashing cost; well above passphrase lengths

# A precomputed hash verified when the account doesn't exist, so response time doesn't
# reveal whether an email is registered.
_DUMMY_HASH = _hasher.hash("datacore-timing-equalizer-not-a-real-password")


class PasswordPolicyError(ValueError):
    pass


def check_policy(password: str, *, email: str | None = None) -> None:
    if len(password) < MIN_LENGTH:
        raise PasswordPolicyError(f"Password must be at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        raise PasswordPolicyError(f"Password must be at most {MAX_LENGTH} characters.")
    if password.strip() != password or not password.strip():
        raise PasswordPolicyError("Password must not start or end with whitespace.")
    if email and email.split("@")[0].lower() in password.lower():
        raise PasswordPolicyError("Password must not contain your email name.")
    if len(set(password)) < 5:
        raise PasswordPolicyError("Password is too repetitive.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant-work verification; always runs one Argon2 verify."""
    if len(password) > MAX_LENGTH:
        password = password[:MAX_LENGTH]  # still spend the time, never succeed
        stored_hash = None
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)
