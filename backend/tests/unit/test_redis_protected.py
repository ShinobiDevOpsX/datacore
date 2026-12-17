"""Which Redis ACL users DataCore won't change (D-128): the list and the guard agree."""

from app.adapters.redis_admin import protected_reason


def test_default_and_own_logins_are_protected() -> None:
    plain = {"flags": ["on"], "categories": ["+@read"], "commands": [], "keys": ["~app:*"]}
    assert protected_reason("default", plain, set()) is not None
    assert protected_reason("dc_manage", plain, {"dc_manage"}) is not None
    assert protected_reason("dc_app", plain, {"dc_manage"}) is None


def test_admin_rules_are_protected() -> None:
    for rules in (["+@all"], ["+@admin"], ["+@dangerous"]):
        user = {"flags": ["on"], "categories": rules, "commands": []}
        assert protected_reason("dc_root", user, set()) == "administrative rights"
    assert protected_reason("dc_root", {"flags": ["allcommands"]}, set()) is not None
    assert protected_reason("dc_root", {"commands": ["+flushall"]}, set()) is not None
