"""Metadata database engines: async for the API, sync for workers and migrations."""

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

_CONNECT_ARGS = {"connect_timeout": 5, "application_name": "datacore"}


@lru_cache
def async_engine() -> AsyncEngine:
    settings = get_settings()
    if settings.env == "test":
        # Tests run each client on its own event loop; pooled connections can't cross loops.
        return create_async_engine(
            settings.database_dsn(), poolclass=NullPool, connect_args=_CONNECT_ARGS
        )
    return create_async_engine(
        settings.database_dsn(),
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=10,
        connect_args=_CONNECT_ARGS,
    )


@lru_cache
def sync_engine() -> Engine:
    return create_engine(
        get_settings().database_dsn(), pool_pre_ping=True, pool_size=5, connect_args=_CONNECT_ARGS
    )


@lru_cache
def _async_sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(async_engine(), expire_on_commit=False)


@lru_cache
def sync_sessions() -> sessionmaker[Session]:
    return sessionmaker(sync_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with _async_sessions()() as session:
        yield session
