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


def test_users_made_before_ki142_can_be_repaired() -> None:
    """A user made only of DataCore categories but without the safety rules isn't locked:
    its rules can be saved again (KI-142)."""
    from app.adapters.redis_admin import _acl_view, needs_safer_rules

    old = {"flags": ["on"], "categories": ["-@all", "+@read"], "commands": [], "keys": ["~a:*"]}
    assert protected_reason("dc_app", old, set()) is None
    assert needs_safer_rules(_acl_view(old))
    safe = {**old, "categories": ["-@all", "+@read", "-@admin", "-@dangerous"]}
    assert not needs_safer_rules(_acl_view(safe))
    custom = {**old, "categories": ["+@slow"], "commands": ["+get"]}
    assert protected_reason("ops", custom, set()) == "administrative rights"
