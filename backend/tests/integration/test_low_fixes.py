"""Low-severity audit fixes (D-139): resuming an approved transfer (KI-148), role-required
MFA when removing the last factor (KI-150), and attempts at the current password (KI-151)."""

import hashlib
import uuid
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.modules.environments.models import Cluster
from app.modules.transfers.models import Transfer
from tests.integration.test_access_flow import PASSWORD, engine, make, signed_in  # noqa: F401
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import _endpoints

pytestmark = pytest.mark.integration


def test_only_the_requester_resumes_an_approved_transfer(engine: Any) -> None:  # noqa: F811
    starter_id, _ = make(engine, "admin")
    _, other = make(engine, "admin")
    with Browser() as b:
        signed_in(b, other)
        src, dst = _endpoints(b, "postgresql")
        tid = uuid.uuid4()
        with Session(engine) as s:
            cluster = s.get(Cluster, uuid.UUID(src["cluster_id"]))
            assert cluster is not None
            env_id = cluster.environment_id
            s.add(
                Transfer(
                    id=tid, actor_id=uuid.UUID(starter_id), engine="postgresql",
                    source_endpoint_id=uuid.UUID(src["id"]),
                    target_endpoint_id=uuid.UUID(dst["id"]),
                    source_environment_id=env_id, target_environment_id=env_id,
                    content="data", plan={}, plan_sha256=hashlib.sha256(b"{}").hexdigest(),
                    state="cancelled", approval_id=uuid.uuid4(),
                )
            )  # fmt: skip
            s.commit()
        r = b.post(f"/api/transfers/{tid}/resume", {})
        assert r.status_code == 400 and "Only the person who started" in r.text, r.text


def test_role_mfa_applies_when_removing_the_last_factor(engine: Any) -> None:  # noqa: F811
    _, email = make(engine, "admin")  # the built-in Admin role requires MFA
    with Browser(mfa_required=False) as b:
        assert signed_in(b, email)  # enrolled an authenticator app
        r = b.post("/api/auth/mfa/totp/remove", {"password": PASSWORD})
        assert r.status_code == 400 and "last sign-in method" in r.text, r.text


def test_guessing_the_current_password_locks_the_account(engine: Any) -> None:  # noqa: F811
    _, email = make(engine)
    with Browser(lockout_threshold=3) as b:
        signed_in(b, email)
        for _ in range(3):
            r = b.post(
                "/api/auth/password/change",
                {"current_password": "not my password 123", "new_password": "N3w-long-pass!x"},
            )
            assert r.status_code == 400, r.text
        assert b.get("/api/auth/me").status_code == 401  # every session ended
        # Locked: even the right password is refused for now.
        login = b.c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
        assert login.status_code in (401, 423), login.text
