"""Phase 19a: the Redis Users tab's access levels, summary and delete request."""

import pytest

from app.adapters.base import ProbeError
from app.adapters.redis_admin import (
    LEVELS,
    PERMISSION,
    AclCreate,
    _acl_view,
    access_summary,
    validate,
)
from app.modules.approvals.plans import engine_kind


def _view(categories: list[str], **kw: list[str]) -> dict[str, list[str]]:
    return _acl_view({"flags": kw.get("flags", ["on"]), "categories": categories, **kw})


def _made(level: str, keys: list[str], channels: list[str] | None = None) -> dict[str, list[str]]:
    """The rules DataCore writes for a level, read back the way Redis reports them."""
    p = AclCreate(name="u", categories=list(LEVELS[level]), keys=keys, channels=channels or [])
    rules = p.rules()
    return _view(
        ["-@all", *(r for r in rules if r.startswith(("+@", "-@")))],
        keys=[r for r in rules if r.startswith("~")],
        channels=[r for r in rules if r.startswith("&")],
        commands=[],
    )


def test_levels_round_trip() -> None:
    ro = access_summary(_made("read_only", ["app:*"]))
    assert ro["level"] == "read_only" and ro["keys"] == ["app:*"] and ro["enabled"]
    assert ro["channels"] == []
    rw = access_summary(_made("read_write", ["*"]))
    assert rw["level"] == "read_write" and rw["keys"] == ["*"]
    p = AclCreate(
        name="u", categories=[*LEVELS["read_write"], "pubsub"], keys=["o:*"], channels=["o.*"]
    )
    pub = access_summary(
        _view(
            [r for r in p.rules() if r.startswith(("+@", "-@"))], keys=["~o:*"], channels=["&o.*"]
        )
    )
    assert pub["level"] == "read_write" and pub["channels"] == ["o.*"]


def test_levels_never_reach_admin() -> None:
    for level in LEVELS:
        assert access_summary(_made(level, ["*"]))["level"] != "admin"


def test_custom_none_admin_and_pubsub() -> None:
    custom = access_summary(
        _made("read_only", ["a:*"]) | {"categories": ["+@read", "+@hash", "-@admin", "-@dangerous"]}
    )
    assert custom["level"] == "custom" and custom["categories"] == ["hash", "read"]
    assert access_summary(_view(["-@all"], keys=[], channels=[]))["level"] == "none"
    assert access_summary(_view(["+@all"]))["level"] == "admin"
    # Made before KI-142 (no safety rules): shown by what it was given, flagged elsewhere.
    assert access_summary(_view(["-@all", "+@read", "+@connection"]))["level"] == "read_only"
    assert access_summary(_view(["+@read"], commands=["+get"]))["level"] == "admin"
    pub = access_summary(
        _view(
            ["+@read", "+@pubsub", "-@admin", "-@dangerous"],
            keys=["%R~Report:*"],
            channels=["&news.*"],
        )
    )
    assert pub["keys"] == ["Report:*"] and pub["channels"] == ["news.*"]
    off = access_summary(_view(["-@all"], flags=["off", "allkeys", "allchannels"]))
    assert off["keys"] == ["*"] and not off["enabled"]


def test_delete_needs_the_typed_name() -> None:
    assert validate("acl_delete_user", {"name": "dc_app", "confirm": "dc_app"})
    for confirm in ("", "dc_ap", "DC_APP"):
        with pytest.raises(ProbeError):
            validate("acl_delete_user", {"name": "dc_app", "confirm": confirm})
    assert PERMISSION["acl_delete_user"] == "redis.acl.manage"
    assert engine_kind("redis", "acl_delete_user", {}) == engine_kind(
        "redis", "acl_create_user", {}
    )
