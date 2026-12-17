"""Health endpoints. Unauthenticated by design; they expose status names only,
never hosts, versions or error text."""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import async_engine

router = APIRouter(prefix="/health", tags=["health"])
log = logging.getLogger("datacore.health")

Status = Literal["ok", "fail"]


class Live(BaseModel):
    status: Literal["ok"] = "ok"


class Ready(BaseModel):
    status: Status
    checks: dict[str, Status]


async def _check_db() -> Status:
    async with async_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
    return "ok"


async def _check_redis() -> Status:
    client: Redis = Redis.from_url(get_settings().redis_dsn(), socket_connect_timeout=2)
    try:
        await client.ping()
    finally:
        await client.aclose()
    return "ok"


async def _run(name: str, check: object) -> Status:
    timeout = get_settings().health_check_timeout_seconds
    try:
        return await asyncio.wait_for(check(), timeout)  # type: ignore[operator]
    except Exception as exc:  # report only that it failed
        log.warning(
            "readiness_check_failed", extra={"check": name, "error_type": type(exc).__name__}
        )
        return "fail"


@router.get("/live", response_model=Live)
async def live() -> Live:
    return Live()


@router.get("/ready", response_model=Ready)
async def ready(response: Response) -> Ready:
    db, cache = await asyncio.gather(_run("database", _check_db), _run("redis", _check_redis))
    checks: dict[str, Status] = {"database": db, "redis": cache}
    status: Status = "ok" if all(v == "ok" for v in checks.values()) else "fail"
    if status != "ok":
        response.status_code = 503
    return Ready(status=status, checks=checks)
