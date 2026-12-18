"""Phase 20 fix-ups: KI-037, KI-051, KI-052, KI-060."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import redis

from app.adapters import postgres_admin, redis_admin
from app.adapters.base import ProbeError
from app.modules.approvals.plans import engine_kind
from app.workers import sql_tasks


def test_end_sessions_only_when_disabling() -> None:
    v = postgres_admin.validate
    assert v("set_login", {"name": "app", "enabled": False, "end_sessions": True})
    assert v("set_login", {"name": "app", "enabled": True})
    with pytest.raises(ProbeError, match="only ended when a login is disabled"):
        v("set_login", {"name": "app", "enabled": True, "end_sessions": True})


def test_redis_rotate_and_save_params() -> None:
    assert redis_admin.validate("acl_rotate_password", {"name": "a"}).disconnect is False
    assert redis_admin.validate("acl_rotate_password", {"name": "a", "disconnect": True})
    assert redis_admin.validate("acl_save", {}) is not None
    assert redis_admin.PERMISSION["acl_save"] == "redis.acl.manage"
    assert "acl_save" in redis_admin.NEEDS_MANAGE_LOGIN
    assert "acl_save" not in redis_admin.ALLOWED_ON_PRODUCTION
    assert engine_kind("redis", "acl_save", {}) == "access_change"


class _Client:
    def __init__(self, error: str) -> None:
        self.error = error

    def execute_command(self, *args: Any) -> Any:
        raise redis.ResponseError(self.error)


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (
            "ERR This Redis instance is not configured to use an ACL file. You may want",
            "redis.conf",
        ),
        ("NOPERM User dc has no permissions to run the 'acl|save' command", "acl|save"),
    ],
)
def test_acl_save_explains_refusals(error: str, says: str) -> None:
    with pytest.raises(ProbeError, match=says.replace("|", r"\|")):
        redis_admin._apply(_Client(error), None, "acl_save", redis_admin.AclSave())  # type: ignore[arg-type]


def test_stuck_sql_queries_are_marked_failed() -> None:
    class _Res:
        rowcount = 2

    class _Session:
        def __init__(self) -> None:
            self.stmt: Any = None
            self.committed = False

        def execute(self, stmt: Any) -> _Res:
            self.stmt = stmt
            return _Res()

        def commit(self) -> None:
            self.committed = True

    s = _Session()
    now = datetime.now(UTC)
    assert sql_tasks.mark_stuck(s, now) == 2 and s.committed
    sql = str(s.stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "state = 'running'" in sql and "SET state='failed'" in sql.replace(" = ", "=")
    assert str((now - timedelta(minutes=20)).year) in sql
