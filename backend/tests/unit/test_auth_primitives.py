import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.auth.passwords import (
    MAX_LENGTH,
    PasswordPolicyError,
    check_policy,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.tokens import csrf_matches, csrf_token_for, hash_token, new_session_token
from app.core.ratelimit import RateLimiter, RateLimitUnavailable
from app.modules.employees.service import normalize_email

GOOD = "correct horse battery staple"


def test_hash_is_argon2id_and_verifies() -> None:
    h = hash_password(GOOD)
    assert h.startswith("$argon2id$")
    assert "m=65536,t=3,p=2" in h
    assert verify_password(h, GOOD)
    assert not verify_password(h, GOOD + "x")
    assert not needs_rehash(h)


def test_hashes_are_salted() -> None:
    assert hash_password(GOOD) != hash_password(GOOD)


def test_verify_never_succeeds_without_hash() -> None:
    assert not verify_password(None, GOOD)
    assert not verify_password("not-a-hash", GOOD)


def test_overlong_password_never_verifies() -> None:
    long_pw = "a1b2c3d4e5" * 20
    assert not verify_password(hash_password(long_pw[:MAX_LENGTH]), long_pw)


@pytest.mark.parametrize(
    "pw",
    [
        "short1!",
        "x" * (MAX_LENGTH + 1),
        " leading space pass",
        "aaaaaaaaaaaaaaaa",
        "alice-secret-pass",
    ],
)
def test_policy_rejects(pw: str) -> None:
    with pytest.raises(PasswordPolicyError):
        check_policy(pw, email="alice@example.com")


def test_policy_accepts_passphrase() -> None:
    check_policy(GOOD, email="alice@example.com")


def test_session_tokens_unique_and_hashed() -> None:
    a, b = new_session_token(), new_session_token()
    assert a != b and len(a) >= 43
    assert hash_token(a) != a and len(hash_token(a)) == 64


def test_csrf_bound_to_session_and_key() -> None:
    key, s1, s2 = "k" * 40, hash_token("one"), hash_token("two")
    t = csrf_token_for(key, s1)
    assert csrf_matches(key, s1, t)
    assert not csrf_matches(key, s2, t)
    assert not csrf_matches("j" * 40, s1, t)
    assert not csrf_matches(key, s1, None)
    assert not csrf_matches(key, s1, "")


class FakeCounter:
    def __init__(self) -> None:
        self.data: dict[str, int] = {}
        self.ttl: dict[str, int] = {}

    async def incr(self, name: str) -> int:
        self.data[name] = self.data.get(name, 0) + 1
        return self.data[name]

    async def expire(self, name: str, time: int, nx: bool = False) -> bool:
        self.ttl.setdefault(name, time)
        return True


class BrokenCounter(FakeCounter):
    async def incr(self, name: str) -> int:
        raise RedisConnectionError("down")


async def test_rate_limiter_allows_until_limit() -> None:
    fake = FakeCounter()
    rl = RateLimiter(fake)
    results = [await rl.hit("login", "1.2.3.4", 3, 60) for _ in range(5)]
    assert results == [True, True, True, False, False]
    assert fake.ttl == {"dc:rl:login:1.2.3.4": 60}


async def test_rate_limiter_fails_closed() -> None:
    with pytest.raises(RateLimitUnavailable):
        await RateLimiter(BrokenCounter()).hit("login", "x", 3, 60)


@pytest.mark.parametrize(
    ("raw", "norm"), [("  Alice@Example.COM ", "alice@example.com"), ("a.b@c.io", "a.b@c.io")]
)
def test_normalize_email(raw: str, norm: str) -> None:
    assert normalize_email(raw) == norm


@pytest.mark.parametrize("bad", ["", "no-at", "@x.com", "a@nodot", "a b@c.com"])
def test_normalize_email_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        normalize_email(bad)
