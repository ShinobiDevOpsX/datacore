"""KI-139 (D-133): each environment has a secret location, and endpoint secret references
must sit inside it. Someone who manages one environment's endpoints can't point them at
another environment's credentials, and the worker checks again before fetching a secret."""

import uuid
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.adapters.base import ProbeError
from app.core import config
from app.modules.environments.connectivity import build_target, load_endpoint
from app.modules.environments.service import clean_secret_scope, secret_ref_inside
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_environments import _cluster, _endpoint, _env, _ok
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_monitoring import _grant

pytestmark = pytest.mark.integration

STAGING = {"project": "datacore", "environment": "dev", "path": "/staging"}
PROD = {"project": "datacore", "environment": "prod", "path": "/"}


def _ref(scope: dict[str, str], path: str) -> dict[str, str]:
    return {
        "project": scope["project"],
        "environment": scope["environment"],
        "path": path,
        "key": "PW",
    }


def _refused(r: Any, text: str) -> None:
    assert r.status_code == 400, r.text
    assert text in r.json()["error"]["message"], r.text


def test_endpoint_secrets_stay_in_their_environment(engine: Any) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        stg = _env(b, secret_scope=STAGING)
        prod = _env(b, secret_scope=PROD, is_production=True)
        bare = _env(b, secret_scope=None)
        assert stg["secret_scope"] == STAGING and stg["can_set_secret_scope"] is True
        cluster = _cluster(b, stg["id"])["id"]
        ep = _endpoint(b, cluster, secret_ref=_ref(STAGING, "/staging/pg"))

        # Outside the location, or in another environment's: refused when saving.
        r = b.post(
            f"/api/clusters/{cluster}/endpoints",
            {
                "name": "x",
                "host": "db.internal.example",
                "port": 5432,
                "secret_ref": _ref(PROD, "/pg"),
            },
        )
        _refused(r, "must be in Infisical project datacore, environment dev, under /staging")
        _refused(
            b.patch(f"/api/endpoints/{ep['id']}", {"secret_ref": _ref(STAGING, "/stagingx/pg")}),
            "under /staging",
        )
        # No location set: no secret references at all, until an org admin sets one.
        bare_cluster = _cluster(b, bare["id"])["id"]
        _refused(
            b.post(
                f"/api/clusters/{bare_cluster}/endpoints",
                {
                    "name": "y",
                    "host": "db.internal.example",
                    "port": 5432,
                    "secret_ref": _ref(PROD, "/pg"),
                },
            ),
            "secret location first",
        )
        _endpoint(b, bare_cluster, secret_ref=None, username=None)  # no secret: fine

        # Narrowing the location past an endpoint that uses it is refused, naming it.
        _refused(
            b.patch(
                f"/api/environments/{stg['id']}", {"secret_scope": {**STAGING, "path": "/other"}}
            ),
            "endpoint(s) use secrets outside that location",
        )

    # An admin limited to Staging can manage its endpoints but can't borrow production's
    # secrets or move Staging's secret location.
    scoped_id, scoped = make(engine)
    _grant(engine, scoped_id, "admin", stg["id"])
    with Browser() as b:
        signed_in(b, scoped)
        env = _ok(b.get(f"/api/environments/{stg['id']}"))
        assert env["secret_scope"] == STAGING and env["can_set_secret_scope"] is False
        _refused(
            b.patch(
                f"/api/endpoints/{ep['id']}",
                {"host": "prod-db.internal.example", "secret_ref": _ref(PROD, "/postgres")},
            ),
            "must be in Infisical project datacore, environment dev",
        )
        r = b.patch(f"/api/environments/{stg['id']}", {"secret_scope": PROD})
        assert r.status_code == 403, r.text
        _ok(b.patch(f"/api/endpoints/{ep['id']}", {"secret_ref": _ref(STAGING, "/staging/pg2")}))
        assert b.get(f"/api/environments/{prod['id']}").status_code == 404

    # The worker checks again before fetching: a reference outside the location (here, the
    # location changed underneath it) is refused without touching the secret provider.
    settings = config.get_settings().model_copy(
        update={"endpoint_allowed_networks": ["10.0.0.0/24"]}
    )
    with Session(engine) as s:
        loaded = load_endpoint(s, uuid.UUID(ep["id"]), lock=False)
        assert loaded is not None
        e, c, environment = loaded
        e.host = "10.0.0.5"
        environment.secret_scope = PROD
        with pytest.raises(ProbeError, match="isn't inside its environment's secret location"):
            build_target(settings, e, c)
        s.rollback()


def test_units() -> None:
    assert clean_secret_scope({"project": "p", "environment": "dev", "path": "/a/"}) == {
        "project": "p",
        "environment": "dev",
        "path": "/a",
    }
    for bad in (
        {"project": "p", "environment": "dev"},
        {"project": "p", "environment": "dev", "path": "/../x"},
        {"project": "p q", "environment": "dev", "path": "/"},
    ):
        with pytest.raises(Exception, match="Secret location"):
            clean_secret_scope(bad)
    scope = {"project": "p", "environment": "dev", "path": "/a"}
    assert secret_ref_inside(scope, None)
    assert secret_ref_inside(scope, _ref(scope, "/a"))
    assert secret_ref_inside(scope, _ref(scope, "/a/b"))
    assert not secret_ref_inside(scope, _ref(scope, "/ab"))
    assert not secret_ref_inside(scope, {**_ref(scope, "/a"), "environment": "prod"})
    assert not secret_ref_inside(None, _ref(scope, "/a"))
    assert secret_ref_inside({**scope, "path": "/"}, _ref(scope, "/anything"))
