"""Redis key expiry for retention (Phase 11b, D-086, D-088).

- `coverage`: how many keys have a TTL, grouped by prefix (the text up to the first
  separator). Reads at most KEY_CAP matching keys with bounded `SCAN`, never `KEYS`.
- `bulk_ttl`: gives keys matching a prefix pattern that have no TTL an expiry. At most
  KEY_CAP keys per run. Uses `EXPIRE … NX` (Redis 7+), so a key that got a TTL meanwhile is
  never changed; older servers are refused rather than risk overwriting one.
- `bulk_delete` (Phase 13c, D-099): deletes keys matching a prefix pattern with `UNLINK`,
  after a dry run. Refuses when the scan didn't cover the whole keyspace (more than KEY_CAP
  keys, or the scan budget ran out) or more keys match than the approved `max_keys`, so it
  never deletes an unknown part of a larger set. Never `KEYS`, `FLUSHDB` or `FLUSHALL`."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.redis_catalog import connect, show

KEY_CAP = 10_000
SCAN_COUNT = 1000
SCAN_CALLS = 2000  # bounds the work when few keys match
BATCH = 500
SAMPLES = 5
TTL_MIN = 60
TTL_MAX = 3650 * 86400
MATCH_MAX = 256
_SEPARATOR = re.compile(r"^[:._/|#-]$")


def _check_match(match: str, need_prefix: bool) -> str:
    if not match or len(match) > MATCH_MAX:
        raise ProbeError(f"The pattern must be 1 to {MATCH_MAX} characters.")
    if need_prefix and match[0] in "*?[\\":
        raise ProbeError("The pattern must start with a fixed prefix, such as session:*.")
    return match


def _scan(c: Any, match: str) -> tuple[list[bytes], bool]:
    """Up to KEY_CAP keys; True when the scan stopped before covering the keyspace."""
    found: list[bytes] = []
    seen: set[bytes] = set()
    cursor, calls = 0, 0
    while True:
        cursor, batch = c.scan(cursor=cursor, match=match, count=SCAN_COUNT)
        calls += 1
        for k in batch:
            if k not in seen:  # SCAN may return a key twice
                seen.add(k)
                found.append(k)
        if cursor == 0:
            return found[:KEY_CAP], len(found) > KEY_CAP
        if len(found) >= KEY_CAP or calls >= SCAN_CALLS:
            return found[:KEY_CAP], True


def _ttls(c: Any, keys: list[bytes]) -> Iterator[tuple[bytes, int]]:
    for i in range(0, len(keys), BATCH):
        chunk = keys[i : i + BATCH]
        pipe = c.pipeline(transaction=False)
        for k in chunk:
            pipe.pttl(k)
        yield from zip(chunk, pipe.execute(), strict=True)


def _run(t: Target, db: int, fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    import redis

    try:
        with connect(t, db) as c:
            return fn(c)
    except redis.ResponseError as exc:
        msg = str(exc)
        if "NOPERM" in msg or "no permissions" in msg.lower():
            raise ProbeError(
                scrub(f"This endpoint's login isn't allowed to do that: {msg}", t.password)
            ) from None
        raise ProbeError(scrub(f"Redis refused the command: {msg}", t.password)) from None
    except redis.RedisError as exc:
        raise ProbeError(scrub(f"Redis connection failed: {exc}", t.password)) from None


def coverage(t: Target, db: int, match: str = "*", separator: str = ":") -> dict[str, Any]:
    _check_match(match, need_prefix=False)
    if not _SEPARATOR.match(separator):
        raise ProbeError("The separator must be one of : . _ / | # -")
    sep = separator.encode()

    def go(c: Any) -> dict[str, Any]:
        keys, truncated = _scan(c, match)
        groups: dict[bytes, dict[str, Any]] = {}
        for k, pttl in _ttls(c, keys):
            if pttl == -2:
                continue  # expired or deleted since SCAN
            prefix = k.split(sep, 1)[0] + sep if sep in k else b""
            g = groups.setdefault(
                prefix,
                {"keys": 0, "with_ttl": 0, "without_ttl": 0, "min_ttl_s": None,
                 "max_ttl_s": None, "samples_without": []},
            )  # fmt: skip
            g["keys"] += 1
            if pttl == -1:
                g["without_ttl"] += 1
                if len(g["samples_without"]) < SAMPLES:
                    g["samples_without"].append(show(k, 256))
            else:
                s = pttl // 1000
                g["with_ttl"] += 1
                g["min_ttl_s"] = s if g["min_ttl_s"] is None else min(g["min_ttl_s"], s)
                g["max_ttl_s"] = s if g["max_ttl_s"] is None else max(g["max_ttl_s"], s)
        rows = [
            {"prefix": show(p, 256) if p else None, **g}
            for p, g in sorted(groups.items(), key=lambda x: (-x[1]["keys"], x[0]))
        ]
        return {
            "groups": rows,
            "scanned": len(keys),
            "truncated": truncated,
            "dbsize": c.dbsize(),
            "key_cap": KEY_CAP,
        }

    return _run(t, db, go)


def bulk_ttl(t: Target, db: int, match: str, ttl_seconds: int, dry_run: bool) -> dict[str, Any]:
    _check_match(match, need_prefix=True)
    if not TTL_MIN <= ttl_seconds <= TTL_MAX:
        raise ProbeError(f"The TTL must be between {TTL_MIN} seconds and 3650 days.")

    def go(c: Any) -> dict[str, Any]:
        keys, truncated = _scan(c, match)
        without = [k for k, pttl in _ttls(c, keys) if pttl == -1]
        out: dict[str, Any] = {
            "matched": len(keys),
            "without_ttl": len(without),
            "truncated": truncated,
            "key_cap": KEY_CAP,
            "samples": [show(k, 256) for k in without[: SAMPLES * 4]],
            "applied": 0,
            "skipped": 0,
            "dry_run": dry_run,
        }
        if dry_run or not without:
            return out
        info = c.info("server")
        version = tuple(int(x) for x in str(info.get("redis_version", "0")).split(".")[:2])
        if version < (7, 0):
            raise ProbeError("Bulk TTL needs Redis 7 or later (EXPIRE NX).")
        if c.info("replication").get("role") in ("slave", "replica"):
            raise ProbeError("This endpoint is a replica: make key changes on the primary.")
        for i in range(0, len(without), BATCH):
            pipe = c.pipeline(transaction=False)
            for k in without[i : i + BATCH]:
                pipe.execute_command("EXPIRE", k, ttl_seconds, "NX")
            for r in pipe.execute():
                out["applied" if r == 1 else "skipped"] += 1  # 0: has a TTL now, or gone
        return out

    return _run(t, db, go)


def bulk_delete(
    t: Target, db: int, match: str, max_keys: int | None, dry_run: bool
) -> dict[str, Any]:
    _check_match(match, need_prefix=True)
    if max_keys is not None and not 1 <= max_keys <= KEY_CAP:
        raise ProbeError(f"The key limit must be between 1 and {KEY_CAP:,}.")

    def go(c: Any) -> dict[str, Any]:
        keys, truncated = _scan(c, match)
        out: dict[str, Any] = {
            "matched": len(keys),
            "truncated": truncated,
            "key_cap": KEY_CAP,
            "samples": [show(k, 256) for k in keys[: SAMPLES * 4]],
            "deleted": 0,
            "dry_run": dry_run,
        }
        if dry_run or not keys:
            return out
        if truncated:
            raise ProbeError(
                f"More keys match than one run covers ({KEY_CAP:,}), or the scan was cut short:"
                " use a narrower pattern."
            )
        if max_keys is None:
            raise ProbeError("Set the most keys this may delete.")
        if len(keys) > max_keys:
            raise ProbeError(
                f"{len(keys):,} keys match, more than the limit of {max_keys:,}. Nothing was"
                " deleted: preview again and request it with a new limit."
            )
        if c.info("replication").get("role") in ("slave", "replica"):
            raise ProbeError("This endpoint is a replica: make key changes on the primary.")
        for i in range(0, len(keys), BATCH):
            pipe = c.pipeline(transaction=False)
            for k in keys[i : i + BATCH]:
                pipe.unlink(k)
            out["deleted"] += sum(int(r) for r in pipe.execute())  # 0: already gone
        return out

    return _run(t, db, go)
