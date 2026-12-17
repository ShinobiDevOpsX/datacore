"""The worker inspection is shared for WORKERS_TTL seconds (14e load test finding)."""

import asyncio
from typing import Any

from app.api import monitoring_api as m


def test_concurrent_and_repeated_callers_share_one_inspection(monkeypatch: Any) -> None:
    calls = []

    def fake() -> list[m.WorkerOut]:
        calls.append(1)
        return [m.WorkerOut(name="w1", queues=["celery"])]

    monkeypatch.setattr(m, "_inspect_workers", fake)
    monkeypatch.setattr(m, "_workers_cache", None)

    async def run() -> list[list[m.WorkerOut]]:
        first = await asyncio.gather(*(m._workers() for _ in range(5)))
        return [*first, await m._workers()]

    results = asyncio.run(run())
    assert len(calls) == 1
    assert all(r[0].name == "w1" for r in results)

    monkeypatch.setattr(m, "WORKERS_TTL", 0.0)  # expired: the next caller inspects again
    asyncio.run(m._workers())
    assert len(calls) == 2
