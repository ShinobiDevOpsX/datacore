"""Backup/restore guards that need no database (Phase 14c). The full cycle runs in
deployment/scripts/prod-smoke.sh against a disposable PostgreSQL 17."""

import json
import os
import time
from pathlib import Path

import pytest

from app.ops import backup as ops

RECIPIENT = "age1" + "q" * 58


def test_conn_from_url_keeps_password_out_of_args() -> None:
    c = ops.Conn.from_url("postgresql+psycopg://datacore_app:p%40ss@db:6432/datacore")
    assert (c.host, c.port, c.user, c.password, c.dbname) == (
        "db",
        6432,
        "datacore_app",
        "p@ss",
        "datacore",
    )
    env = c.tool_env()
    assert env["PGPASSWORD"] == "p@ss" and env["PGDATABASE"] == "datacore"
    assert ops.Conn.from_url("postgresql://u:p@h/x", dbname="other").dbname == "other"
    with pytest.raises(ops.OpsError):
        ops.Conn.from_url("postgresql:///nohost")


def test_backup_refuses_bad_setup(tmp_path: Path) -> None:
    env = {"DATACORE_DATABASE_URL": "postgresql://u:p@h/d"}
    with pytest.raises(ops.OpsError, match="age public key"):
        ops.backup({**env, "DATACORE_BACKUP_AGE_RECIPIENT": "not-a-key"}, tmp_path, 7)
    with pytest.raises(ops.OpsError, match="doesn't exist"):
        ops.backup({**env, "DATACORE_BACKUP_AGE_RECIPIENT": RECIPIENT}, tmp_path / "missing", 7)


def _backup_files(tmp_path: Path, digest: str = "0" * 64) -> Path:
    f = tmp_path / "datacore-20261216T010203Z.dump.age"
    f.write_bytes(b"encrypted")
    real = ops.sha256_file(f)
    (tmp_path / (f.name + ".sha256")).write_text(
        f"{real if digest == 'real' else digest}  {f.name}\n"
    )
    (tmp_path / "datacore-20261216T010203Z.json").write_text(json.dumps({"sha256": real}))
    return f


def test_restore_refuses_before_touching_a_database(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    key = tmp_path / "key"
    key.write_text("AGE-SECRET-KEY-1...")
    f = _backup_files(tmp_path)
    with pytest.raises(ops.OpsError, match="lowercase"):
        ops.restore(env, f, key, "Bad-Name", "Bad-Name")
    with pytest.raises(ops.OpsError, match="Type the target"):
        ops.restore(env, f, key, "datacore_restore", "datacore")
    with pytest.raises(ops.OpsError, match="not a DataCore backup"):
        ops.restore(env, tmp_path / "other.sql", key, "datacore_restore", "datacore_restore")
    with pytest.raises(ops.OpsError, match="Checksum mismatch"):
        ops.restore(env, f, key, "datacore_restore", "datacore_restore")
    f = _backup_files(tmp_path, "real")
    with pytest.raises(ops.OpsError, match="identity"):
        ops.restore(env, f, tmp_path / "nokey", "datacore_restore", "datacore_restore")
    # Everything checks out up to the database: the owner login is required next.
    with pytest.raises(ops.OpsError, match="DATACORE_OWNER_DATABASE_URL"):
        ops.restore(env, f, key, "datacore_restore", "datacore_restore")


def test_prune_only_touches_old_backups(tmp_path: Path) -> None:
    old = _backup_files(tmp_path, "real")
    new = tmp_path / "datacore-20261220T000000Z.dump.age"
    new.write_bytes(b"x")
    other = tmp_path / "notes.txt"
    other.write_text("keep")
    week_ago = time.time() - 8 * 86400
    for p in (old, other):
        os.utime(p, (week_ago, week_ago))
    assert ops.prune(tmp_path, 7) == [old.name]
    assert sorted(p.name for p in tmp_path.iterdir()) == [new.name, "notes.txt"]
