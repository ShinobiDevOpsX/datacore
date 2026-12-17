"""Encrypted backup and verified restore of DataCore's metadata database (Phase 14c, D-106).

Runs in the `backup` image (backend + pg_dump/pg_restore 17 + age) through the bootstrap:

    python -m app.ops.backup backup  --out /backups
    python -m app.ops.backup restore /backups/datacore-<stamp>.dump.age --identity /run/age/key \
        --target-db datacore_restore --confirm datacore_restore

Backup reads with the app role (DATACORE_DATABASE_URL), never the owner. The dump and the
manifest's row counts and audit head come from one exported snapshot, so they agree. The
dump is encrypted to an age public key (DATACORE_BACKUP_AGE_RECIPIENT); the private key
stays offline. Restore needs that key, an empty target database and the owner login
(DATACORE_OWNER_DATABASE_URL); it re-applies the app role's grants, then checks the audit
hash chain, the row counts and the audit head against the manifest. No value of a secret is
ever printed; passwords reach pg_dump/pg_restore through PGPASSWORD, never argv.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import sql

PREFIX = "datacore-"
DUMP_SUFFIX = ".dump.age"
NAME_RE = re.compile(r"^datacore-\d{8}T\d{6}Z\.dump\.age$")
DB_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
RECIPIENT_RE = re.compile(r"^age1[0-9a-z]{58}$")
# Absolute paths: the version-17 client tools from the backup image, never $PATH lookups.
PG_BIN = "/usr/lib/postgresql/17/bin"
AGE = "/usr/bin/age"


class OpsError(Exception):
    pass


@dataclass(frozen=True)
class Conn:
    host: str
    port: int
    user: str
    password: str
    dbname: str

    @staticmethod
    def from_url(url: str, dbname: str | None = None) -> Conn:
        parts = urlsplit(url)
        if not parts.hostname or not parts.username:
            raise OpsError("The database URL has no host or user.")
        return Conn(
            parts.hostname,
            parts.port or 5432,
            unquote(parts.username),
            unquote(parts.password or ""),
            dbname or parts.path.lstrip("/") or "postgres",
        )

    def connect(self, **kw: Any) -> psycopg.Connection[Any]:
        return psycopg.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            dbname=self.dbname,
            application_name="datacore-backup",
            connect_timeout=10,
            **kw,
        )

    def tool_env(self) -> dict[str, str]:
        """For pg_dump/pg_restore: the password in the environment, never on the command line."""
        return {
            **os.environ,
            "PGHOST": self.host,
            "PGPORT": str(self.port),
            "PGUSER": self.user,
            "PGPASSWORD": self.password,
            "PGDATABASE": self.dbname,
            "PGAPPNAME": "datacore-backup",
            "PGCONNECT_TIMEOUT": "10",
        }


def _url(env: dict[str, str], name: str) -> str:
    value = env.get(name, "")
    if not value:
        raise OpsError(f"{name} is not set.")
    return value


def facts(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    """Row counts of every public table, the audit head and the schema version."""
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
    ]
    counts: dict[str, int] = {}
    for t in tables:
        row = conn.execute(
            sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(t))
        ).fetchone()
        counts[t] = int(row[0]) if row else 0
    head = None
    if "audit_event" in counts:
        r = conn.execute("SELECT id, hash FROM audit_event ORDER BY id DESC LIMIT 1").fetchone()
        head = {"id": int(r[0]), "hash": str(r[1])} if r else None
    version = None
    if "alembic_version" in counts:
        r = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        version = str(r[0]) if r else None
    return {"schema_version": version, "row_counts": counts, "audit_head": head}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def prune(out: Path, keep_days: int, now: float | None = None) -> list[str]:
    """Deletes local backups (and their .sha256/.json) older than keep_days. Only files
    named like DataCore backups are touched."""
    cutoff = (now or time.time()) - keep_days * 86400
    removed: list[str] = []
    for f in out.iterdir():
        if NAME_RE.match(f.name) and f.stat().st_mtime < cutoff:
            for extra in (
                f,
                f.with_name(f.name + ".sha256"),
                f.with_name(f.name[: -len(DUMP_SUFFIX)] + ".json"),
            ):
                if extra.exists():
                    extra.unlink()
            removed.append(f.name)
    return removed


def backup(env: dict[str, str], out: Path, keep_days: int) -> Path:
    recipient = env.get("DATACORE_BACKUP_AGE_RECIPIENT", "").strip()
    if not RECIPIENT_RE.match(recipient):
        raise OpsError("DATACORE_BACKUP_AGE_RECIPIENT must be an age public key (age1...).")
    if not out.is_dir():
        raise OpsError(f"The backup folder {out} doesn't exist.")
    src = Conn.from_url(_url(env, "DATACORE_DATABASE_URL"))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    final = out / f"{PREFIX}{stamp}{DUMP_SUFFIX}"
    tmp = out / f".{final.name}.partial"
    with src.connect(autocommit=False) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        snap = conn.execute("SELECT pg_export_snapshot()").fetchone()
        if not snap:
            raise OpsError("Couldn't take a database snapshot.")
        manifest: dict[str, Any] = {
            "format": "datacore-backup/1",
            "created_at": datetime.now(UTC).isoformat(),
            "database": src.dbname,
            "recipient": recipient,
            **facts(conn),
        }
        # pg_dump reads the same snapshot while this transaction stays open.
        with tmp.open("wb") as sink:
            dump = subprocess.Popen(  # noqa: S603 (fixed binaries, list args)
                [
                    f"{PG_BIN}/pg_dump",
                    "--format=custom",
                    "--compress=6",
                    f"--snapshot={snap[0]}",
                    "--no-password",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=src.tool_env(),
            )
            enc = subprocess.run(  # noqa: S603
                [AGE, "--encrypt", "--recipient", recipient],
                stdin=dump.stdout,
                stdout=sink,
                stderr=subprocess.PIPE,
                check=False,
            )
            if dump.stdout:
                dump.stdout.close()
            dump_err = dump.stderr.read().decode(errors="replace") if dump.stderr else ""
            dump_rc = dump.wait()
    if dump_rc != 0 or enc.returncode != 0:
        tmp.unlink(missing_ok=True)
        detail = (dump_err or enc.stderr.decode(errors="replace")).strip().splitlines()[-1:]
        raise OpsError("Backup failed: " + (detail[0] if detail else "pg_dump or age failed."))
    tmp.rename(final)
    digest = sha256_file(final)
    manifest.update(file=final.name, bytes=final.stat().st_size, sha256=digest)
    final.with_name(final.name + ".sha256").write_text(f"{digest}  {final.name}\n")
    final.with_name(final.name[: -len(DUMP_SUFFIX)] + ".json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )
    for name in prune(out, keep_days):
        print(f"backup: removed local copy older than {keep_days} days: {name}", file=sys.stderr)
    return final


def restore(
    env: dict[str, str], file: Path, identity: Path, target_db: str, confirm: str
) -> dict[str, Any]:
    if not DB_RE.match(target_db):
        raise OpsError("The target database name must be lowercase letters, digits and _.")
    if confirm != target_db:
        raise OpsError("Type the target database name in --confirm to restore into it.")
    if not NAME_RE.match(file.name) or not file.is_file():
        raise OpsError(f"{file} is not a DataCore backup file.")
    sums = file.with_name(file.name + ".sha256")
    manifest_path = file.with_name(file.name[: -len(DUMP_SUFFIX)] + ".json")
    if not sums.is_file() or not manifest_path.is_file():
        raise OpsError("The .sha256 and .json files must sit next to the backup.")
    expected = sums.read_text().split()[0]
    if sha256_file(file) != expected:
        raise OpsError("Checksum mismatch: the backup file is damaged or was changed.")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("sha256") != expected:
        raise OpsError("The manifest doesn't belong to this backup file.")
    if not identity.is_file():
        raise OpsError("The age identity (private key) file can't be read.")

    owner = Conn.from_url(_url(env, "DATACORE_OWNER_DATABASE_URL"), dbname=target_db)
    with owner.connect(autocommit=True) as conn:
        n = conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()
        if n and n[0]:
            raise OpsError(
                f"Database {target_db} isn't empty: restore only into a new, empty database."
            )

    dec = subprocess.Popen(  # noqa: S603 (fixed binaries, list args)
        [AGE, "--decrypt", "--identity", str(identity), str(file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    res = subprocess.run(  # noqa: S603
        [
            f"{PG_BIN}/pg_restore",
            "--no-owner",
            "--no-privileges",
            "--single-transaction",
            "--exit-on-error",
            "--no-password",
            f"--dbname={target_db}",
        ],
        stdin=dec.stdout,
        capture_output=True,
        env=owner.tool_env(),
        check=False,
    )
    if dec.stdout:
        dec.stdout.close()
    dec_err = dec.stderr.read().decode(errors="replace") if dec.stderr else ""
    if dec.wait() != 0:
        raise OpsError("Decryption failed: wrong key or damaged file. " + dec_err.strip()[:200])
    if res.returncode != 0:
        tail = res.stderr.decode(errors="replace").strip().splitlines()[-1:]
        raise OpsError("pg_restore failed: " + (tail[0] if tail else "unknown error"))

    # Re-apply the app role's grants (and its password) on the restored database.
    from app.core.db_role import ensure_app_role

    app = urlsplit(_url(env, "DATACORE_APP_DATABASE_URL"))
    with owner.connect() as conn:
        ensure_app_role(conn, unquote(app.username or ""), unquote(app.password or ""))

    with owner.connect(autocommit=True) as conn:
        got = facts(conn)
    broken = _verify_chain(owner)
    problems = []
    if broken is not None:
        problems.append(f"audit hash chain broken at event {broken}")
    for key in ("schema_version", "row_counts", "audit_head"):
        if got[key] != manifest.get(key):
            problems.append(f"{key} differs from the manifest")
    report = {
        "target_db": target_db,
        "backup": file.name,
        "created_at": manifest.get("created_at"),
        "schema_version": got["schema_version"],
        "tables": len(got["row_counts"]),
        "audit_events": got["row_counts"].get("audit_event", 0),
        "problems": problems,
    }
    if problems:
        raise OpsError("Restored, but verification failed: " + "; ".join(problems))
    return report


def _verify_chain(c: Conn) -> int | None:
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from sqlalchemy.orm import Session

    from app.modules.audit.service import verify_chain

    url = URL.create("postgresql+psycopg", c.user, c.password, c.host, c.port, c.dbname)
    engine = create_engine(url)
    try:
        with Session(engine) as s:
            return verify_chain(s)
    finally:
        engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.ops.backup")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup", help="Encrypted dump of the metadata database")
    b.add_argument("--out", default="/backups", type=Path)
    b.add_argument(
        "--keep-days", default=int(os.environ.get("DATACORE_BACKUP_KEEP_DAYS", "7")), type=int
    )
    r = sub.add_parser("restore", help="Restore a backup into a new, empty database and verify it")
    r.add_argument("file", type=Path)
    r.add_argument("--identity", required=True, type=Path)
    r.add_argument("--target-db", required=True)
    r.add_argument("--confirm", required=True)
    args = p.parse_args(argv)
    env = dict(os.environ)
    try:
        if args.cmd == "backup":
            path = backup(env, args.out, max(1, args.keep_days))
            print(f"backup: wrote {path.name} ({path.stat().st_size} bytes) and its .sha256/.json")
        else:
            report = restore(env, args.file, args.identity, args.target_db, args.confirm)
            print("restore: verified " + json.dumps(report))
    except OpsError as exc:
        print(f"{args.cmd}: {exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"{args.cmd}: database error ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
