"""Request/reply between the API and workers for interactive reads (D-052).

Only workers connect to managed databases (D-043). For a page view the API queues a task
on the `interactive` queue and waits on a Redis list for the reply. Replies expire after
REPLY_TTL seconds and are never written to the metadata database."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

import redis
import redis.asyncio as aioredis

from app.core.config import Settings

REPLY_TTL = 60
QUEUE = "interactive"


class RpcTimeout(Exception):
    pass


def _key(request_id: UUID | str) -> str:
    return f"datacore:rpc:{request_id}"


def _send(task: str, payload: dict[str, Any]) -> None:
    from app.workers.celery_app import celery_app

    celery_app.send_task(task, args=[payload], queue=QUEUE, expires=REPLY_TTL)


# Replaced in tests to run the task in-process.
dispatch: Callable[[str, dict[str, Any]], None] = _send


async def call(
    settings: Settings, task: str, payload: dict[str, Any], wait_seconds: float
) -> dict[str, Any]:
    # The socket must outlast the blocking wait, or a silent worker surfaces as a Redis
    # read timeout (500) instead of RpcTimeout (504).
    client = aioredis.from_url(settings.redis_dsn(), socket_timeout=wait_seconds + 5)
    try:
        await asyncio.to_thread(dispatch, task, payload)
        item = await client.blpop([_key(payload["job_id"])], timeout=wait_seconds)
    finally:
        await client.aclose()
    if item is None:
        raise RpcTimeout
    result: dict[str, Any] = json.loads(item[1])
    return result


def reply(settings: Settings, request_id: UUID | str, body: dict[str, Any]) -> None:
    client = redis.Redis.from_url(settings.redis_dsn())
    try:
        key = _key(request_id)
        pipe = client.pipeline()
        pipe.rpush(key, json.dumps(body, default=str))
        pipe.expire(key, REPLY_TTL)
        pipe.execute()
    finally:
        client.close()
