"""Write-plan tokens (Phase 8b): a preview returns a token bound to the exact query text,
endpoint, database and actor, valid for 10 minutes. Executing needs that token and the
typed confirmation phrase; the API and the worker both verify it, so a confirmation can't
be reused for a different statement or endpoint."""

import hashlib
import hmac
import time
from uuid import UUID

from app.core.crypto import keyed_hash

TTL_SECONDS = 600


def _material(actor_id: UUID, endpoint_id: UUID, database: str | None, sql: str, exp: int) -> str:
    digest = hashlib.sha256(sql.encode()).hexdigest()
    return f"{actor_id}|{endpoint_id}|{database or ''}|{digest}|{exp}"


def issue(secret: str, actor_id: UUID, endpoint_id: UUID, database: str | None, sql: str) -> str:
    exp = int(time.time()) + TTL_SECONDS
    mac = keyed_hash(secret, "sql-write-plan", _material(actor_id, endpoint_id, database, sql, exp))
    return f"{exp}.{mac}"


def valid(
    secret: str, token: str, actor_id: UUID, endpoint_id: UUID, database: str | None, sql: str
) -> bool:
    exp_s, _, mac = token.partition(".")
    if not exp_s.isdigit() or int(exp_s) < time.time():
        return False
    want = keyed_hash(
        secret, "sql-write-plan", _material(actor_id, endpoint_id, database, sql, int(exp_s))
    )
    return hmac.compare_digest(want, mac)


def phrase(statement: str, destructive: bool, environment: str) -> str:
    """What the person types to confirm."""
    return f"{statement} in {environment}" if destructive else statement
