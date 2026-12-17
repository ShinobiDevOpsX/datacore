"""Fixed-window rate limiter backed by Redis. Fails closed: if Redis is unavailable the
caller is told to back off, never silently allowed through."""

from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError


class _Counter(Protocol):
    """Subset of the Redis API the limiter uses (lets tests pass an in-memory fake)."""

    async def incr(self, name: str) -> int: ...
    async def expire(self, name: str, time: int, nx: bool = ...) -> bool: ...


class RateLimitUnavailable(Exception):
    pass


class RateLimiter:
    def __init__(self, client: Redis | _Counter, prefix: str = "dc:rl") -> None:
        self.client = client
        self.prefix = prefix

    async def hit(self, bucket: str, key: str, limit: int, window_seconds: int) -> bool:
        """Records one attempt; returns True while the caller is within the limit."""
        name = f"{self.prefix}:{bucket}:{key}"
        try:
            count = await self.client.incr(name)
            if count == 1:
                await self.client.expire(name, window_seconds, nx=True)
        except RedisError as exc:
            raise RateLimitUnavailable from exc
        return count <= limit


def redis_client(url: str) -> Redis:
    return Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
