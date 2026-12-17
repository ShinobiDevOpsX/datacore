from uuid import uuid4

import pytest

from app.modules.access.authz import (
    Actor,
    Grant,
    PermissionDenied,
    ScopeLevel,
    ScopePath,
    authorize,
    evaluate,
)

ORG = (ScopeLevel.ORGANIZATION, "org1")
PROD = (ScopeLevel.ENVIRONMENT, "env-prod")
UAT = (ScopeLevel.ENVIRONMENT, "env-uat")
CONN = (ScopeLevel.CONNECTION, "conn-1")

USER = Actor(id=uuid4(), kind="employee")


def path(*parts: tuple[ScopeLevel, str]) -> ScopePath:
    return ScopePath(parts)


def test_default_deny_with_no_grants() -> None:
    d = evaluate(USER, "environment.read", path(ORG, PROD), [])
    assert not d.allowed and d.reason == "no_grant"
    with pytest.raises(PermissionDenied):
        authorize(USER, "environment.read", path(ORG, PROD), [])


def test_anonymous_always_denied_even_with_grant() -> None:
    g = Grant("environment.read", path(ORG))
    assert (
        evaluate(Actor.anonymous(), "environment.read", path(ORG, PROD), [g]).reason == "anonymous"
    )


def test_grant_inherits_downward() -> None:
    g = Grant("environment.read", path(ORG, PROD))
    assert evaluate(USER, "environment.read", path(ORG, PROD, CONN), [g]).allowed


def test_grant_does_not_apply_upward() -> None:
    g = Grant("environment.read", path(ORG, PROD, CONN))
    assert not evaluate(USER, "environment.read", path(ORG, PROD), [g]).allowed


def test_no_cross_environment_access() -> None:
    g = Grant("environment.read", path(ORG, UAT))
    assert not evaluate(USER, "environment.read", path(ORG, PROD), [g]).allowed


def test_permission_must_match_exactly() -> None:
    g = Grant("environment.read", path(ORG))
    assert not evaluate(USER, "environment.write", path(ORG, PROD), [g]).allowed


def test_explicit_deny_overrides_inherited_allow() -> None:
    grants = [
        Grant("environment.read", path(ORG)),
        Grant("environment.read", path(ORG, PROD), effect="deny"),
    ]
    d = evaluate(USER, "environment.read", path(ORG, PROD, CONN), grants)
    assert not d.allowed and d.reason == "explicit_deny"
    assert evaluate(USER, "environment.read", path(ORG, UAT), grants).allowed


def test_wildcard_permissions_rejected() -> None:
    with pytest.raises(ValueError):
        Grant("*", path(ORG))
    with pytest.raises(ValueError):
        Grant("environment.*", path(ORG))


@pytest.mark.parametrize(
    "parts",
    [
        (PROD,),  # must start at organization
        (ORG, CONN, PROD),  # out of order
        (ORG, PROD, PROD),  # duplicate level
        (ORG, (ScopeLevel.ENVIRONMENT, "")),  # empty id
    ],
)
def test_invalid_scope_paths_rejected(parts: tuple[tuple[ScopeLevel, str], ...]) -> None:
    with pytest.raises(ValueError):
        ScopePath(parts)


def test_same_id_under_different_parent_is_distinct() -> None:
    # IDOR guard: a connection id reused under another environment is not covered.
    g = Grant("connection.read", path(ORG, UAT, CONN))
    assert not evaluate(USER, "connection.read", path(ORG, PROD, CONN), [g]).allowed
