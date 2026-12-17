"""Central authorization: default-deny, scope-inherited grants, explicit deny wins (SEC §3,
ARCHITECTURE §5). Every API route and worker task calls `authorize()`.

Phase 1 has no grant storage yet (Phase 2), so callers pass grants explicitly and the
system denies everything by default."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Literal
from uuid import UUID


class ScopeLevel(IntEnum):
    ORGANIZATION = 0
    ENVIRONMENT = 1
    CLUSTER = 2
    CONNECTION = 3
    DATABASE = 4
    SCHEMA = 5
    TABLE = 6
    RESOURCE = 7


@dataclass(frozen=True)
class ScopePath:
    """Ordered path from Organization down, e.g. ((ORGANIZATION, org_id), (ENVIRONMENT, env_id)).

    Always built server-side from IDs looked up in the database, never from client-sent
    scope strings (IDOR protection, THREAT_MODEL T5)."""

    parts: tuple[tuple[ScopeLevel, str], ...]

    def __post_init__(self) -> None:
        if not self.parts or self.parts[0][0] != ScopeLevel.ORGANIZATION:
            raise ValueError("scope must start at ORGANIZATION")
        levels = [lvl for lvl, _ in self.parts]
        if levels != sorted(levels) or len(set(levels)) != len(levels):
            raise ValueError("scope levels must be strictly increasing")
        if any(not ident for _, ident in self.parts):
            raise ValueError("scope identifiers must be non-empty")

    def covers(self, other: ScopePath) -> bool:
        """True if self is equal to or an ancestor of other."""
        return len(self.parts) <= len(other.parts) and other.parts[: len(self.parts)] == self.parts


@dataclass(frozen=True)
class Actor:
    id: UUID | None
    kind: Literal["employee", "system", "anonymous"]

    @staticmethod
    def anonymous() -> Actor:
        return Actor(id=None, kind="anonymous")


@dataclass(frozen=True)
class Grant:
    permission: str  # e.g. "environment.read"; "*" is never accepted
    scope: ScopePath
    effect: Literal["allow", "deny"] = "allow"

    def __post_init__(self) -> None:
        if not self.permission or "*" in self.permission:
            raise ValueError("wildcard permissions are not allowed")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: Literal["allowed", "no_grant", "explicit_deny", "anonymous"]
    matched: tuple[Grant, ...] = field(default_factory=tuple)


class PermissionDenied(Exception):
    def __init__(self, permission: str, reason: str) -> None:
        super().__init__(f"permission denied: {permission} ({reason})")
        self.permission = permission
        self.reason = reason


def evaluate(actor: Actor, permission: str, scope: ScopePath, grants: Iterable[Grant]) -> Decision:
    if actor.kind == "anonymous" or (actor.id is None and actor.kind != "system"):
        return Decision(False, "anonymous")
    relevant = tuple(g for g in grants if g.permission == permission and g.scope.covers(scope))
    denies = tuple(g for g in relevant if g.effect == "deny")
    if denies:
        return Decision(False, "explicit_deny", denies)
    allows = tuple(g for g in relevant if g.effect == "allow")
    if allows:
        return Decision(True, "allowed", allows)
    return Decision(False, "no_grant")


def authorize(actor: Actor, permission: str, scope: ScopePath, grants: Iterable[Grant]) -> Decision:
    decision = evaluate(actor, permission, scope, grants)
    if not decision.allowed:
        raise PermissionDenied(permission, decision.reason)
    return decision
