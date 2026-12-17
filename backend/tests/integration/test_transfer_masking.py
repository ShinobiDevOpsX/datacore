"""Transfer masking, renames and casts (Phase 9b) on disposable PostgreSQL and ClickHouse."""
# ruff: noqa: S608, E501  (long SQL against random disposable test databases)

import uuid
from datetime import date, timedelta
from typing import Any

import clickhouse_connect
import psycopg
import pytest

from app.adapters import masking
from app.adapters.transfer_engine import PgEngine, plan_table
from app.modules.transfers.plan import ColumnRule, TableSpec
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import (  # noqa: F401
    DST_DB,
    SRC_DB,
    _endpoints,
    _msg,
    _pg,
    _plan,
    _preview,
    _start,
    _wait,
    pg_data,
    worker,
)

pytestmark = pytest.mark.integration

RULES = [
    {"column": "email", "mask": "email"},
    {"column": "phone", "mask": "partial", "keep_end": 4},
    {"column": "full_name", "mask": "hash", "target": "name_hash"},
    {"column": "dob", "mask": "date_shift", "shift_days": 10},
    {"column": "ssn", "mask": "fixed", "value": "XXX-XX-XXXX"},
    {"column": "password", "mask": "null"},
    {"column": "note", "target": "remarks"},
    {"column": "created", "cast": "date"},
]


@pytest.fixture
def people(pg_data: None) -> None:  # noqa: F811
    with _pg("pg14", SRC_DB) as c:
        c.execute(
            "CREATE TABLE people (id int PRIMARY KEY, email text, phone varchar(15),"
            " full_name text NOT NULL, dob date, ssn varchar(11), note text, password text NOT NULL,"
            " created timestamptz, meta jsonb)"
        )
        c.execute(
            "INSERT INTO people SELECT g, 'user' || (g % 50) || '@corp.example', '+91987650' || lpad(g::text, 4, '0'),"
            " 'Person ' || g, date '1990-01-01' + g, '123-45-' || lpad(g::text, 4, '0'), 'note ' || g,"
            " 'pw' || g, timestamptz '2026-03-01 10:00+00' + g * interval '1 hour', jsonb_build_object('g', g)"
            " FROM generate_series(1, 400) g"
        )
        c.execute("UPDATE people SET email = NULL WHERE id = 7")


def test_postgres_masking(engine: Any, worker: None, people: None) -> None:  # noqa: F811
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        p = _preview(b, _plan(src, dst, [{"name": "people"}]))
        t = p["tables"][0]
        assert p["startable"]  # outside production, unmasked columns are warnings
        flagged = {c["name"]: c for c in t["source_columns"] if c["sensitive"]}
        assert {"email", "phone", "full_name", "dob", "ssn", "password"} <= set(flagged)
        assert flagged["email"]["suggested_mask"] == "email"
        assert flagged["dob"]["suggested_mask"] == "date_shift"
        assert any("email looks like email" in w for w in t["warnings"])

        plan = _plan(src, dst, [{"name": "people", "rules": RULES}], batch_size=100)
        p = _preview(b, plan)
        t = p["tables"][0]
        assert p["startable"], t
        assert not any("looks like" in w for w in t["warnings"])
        assert "name_hash" in t["targets"] and "remarks" in t["targets"]
        done = _wait(b, _start(b, plan)["id"])
        assert done["state"] == "succeeded" and done["validation"] == "passed", done

        with _pg("pg14", SRC_DB) as s, _pg("pg17", DST_DB) as d:
            src_rows = {
                r[0]: r
                for r in s.execute(
                    "SELECT id, email, phone, full_name, dob, ssn, note, password FROM people"
                )
            }
            rows = d.execute(
                "SELECT id, email, phone, name_hash, dob, ssn, remarks, password, created FROM people ORDER BY id"
            ).fetchall()
            types = dict(
                d.execute(
                    "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'people'"
                ).fetchall()
            )
        assert len(rows) == 400 and types["created"] == "date" and "full_name" not in types
        by_email: dict[str, set[str]] = {}
        shifted = 0
        for id_, email, phone, name_hash, dob, ssn, remarks, password, created in rows:
            orig = src_rows[id_]
            if id_ == 7:
                assert email is None  # NULL stays NULL
            else:
                assert email.endswith("@example.invalid") and "corp" not in email
                by_email.setdefault(orig[1], set()).add(email)
            assert phone == "*" * (len(orig[2]) - 4) + orig[2][-4:]
            assert len(name_hash) == 32 and "Person" not in name_hash
            assert abs((dob - orig[4]).days) <= 10
            shifted += dob != orig[4]
            assert ssn == "XXX-XX-XXXX" and password is None and remarks == orig[6]
            assert isinstance(created, date)
        assert all(len(v) == 1 for v in by_email.values())  # deterministic per input
        assert len({next(iter(v)) for v in by_email.values()}) == len(by_email)
        assert shifted > 300

        # Deterministic across transfers too: replacing gives the same masked values.
        again = _plan(
            src, dst, [{"name": "people", "rules": RULES, "mode": "replace"}], content="data"
        )
        done = _wait(b, _start(b, again)["id"])
        assert done["state"] == "succeeded", done
        with _pg("pg17", DST_DB) as d:
            assert d.execute(
                "SELECT id, email, name_hash, dob FROM people ORDER BY id"
            ).fetchall() == [(r[0], r[1], r[3], r[4]) for r in rows]

        # Rules that can't work are reported before anything runs.
        bad = _plan(
            src,
            dst,
            [
                {
                    "name": "people",
                    "mode": "append",
                    "rules": [
                        {"column": "id", "mask": "hash"},
                        {"column": "password", "mask": "null"},
                        {"column": "email", "mask": "date_shift"},
                        {"column": "note", "target": "email"},
                    ],
                }
            ],
            content="data",
        )
        issues = " ".join(_preview(b, bad)["tables"][0]["issues"])
        assert "needs a text column" in issues and "needs a date" in issues
        assert "Two columns would be written to email" in issues
        res = b.post(
            "/api/transfers/preview",
            _plan(
                src,
                dst,
                [{"name": "people", "rules": [{"column": "id", "cast": "int; DROP TABLE x"}]}],
            ),
        )
        assert res.status_code == 422
        res = b.post(
            "/api/transfers/preview",
            _plan(
                src,
                dst,
                [
                    {
                        "name": "people",
                        "columns": ["id"],
                        "rules": [{"column": "email", "mask": "hash"}],
                    }
                ],
            ),
        )
        assert res.status_code == 422


def test_masking_required_from_production(worker: None, people: None) -> None:  # noqa: F811
    """Production data going to a lower environment needs approval (13c) and masking:
    unmasked sensitive columns block."""
    with (
        psycopg.connect(host=host("pg14"), user="probe", password=TPW, dbname=SRC_DB) as s,
        psycopg.connect(host=host("pg17"), user="probe", password=TPW, dbname=DST_DB) as d,
    ):
        s.read_only = True
        eng = PgEngine(s, d, 1000, 60)
        spec = TableSpec(schema_name="public", name="people")
        tp, _, _ = plan_table(
            eng, spec, "both", same_table=False, require_masking=True, counts=False
        )
        assert any("Masking is required" in i for i in tp.issues)
        rules = [ColumnRule.model_validate(r) for r in RULES] + [
            ColumnRule(column=c, mask="null")
            for c in ("password",)
            if c not in {r["column"] for r in RULES}
        ]
        masked = TableSpec(schema_name="public", name="people", rules=rules)
        tp, _, _ = plan_table(
            eng, masked, "both", same_table=False, require_masking=True, counts=False
        )
        assert not any("Masking is required" in i for i in tp.issues), tp.issues


def test_clickhouse_masking(engine: Any, worker: None) -> None:  # noqa: F811
    sdb, ddb = f"dc9ms_{uuid.uuid4().hex[:6]}", f"dc9mt_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    try:
        ch.command(f"CREATE DATABASE {sdb}")
        ch.command(f"CREATE DATABASE {ddb}")
        ch.command(
            f"CREATE TABLE {sdb}.users (id UInt32, email String, phone String, ip String,"
            " d DateTime) ENGINE = MergeTree ORDER BY id"
        )
        ch.command(
            f"INSERT INTO {sdb}.users SELECT number, concat('u', toString(number % 30), '@corp.example'),"
            " concat('98765', leftPad(toString(number), 5, '0')), '10.0.0.1',"
            " toDateTime('2026-01-01 00:00:00') + number FROM numbers(1000)"
        )
        ch.command(f"CREATE TABLE {sdb}.logs (msg String, email String) ENGINE = Log")
        ch.command(
            f"INSERT INTO {sdb}.logs SELECT toString(number), 'x@corp.example' FROM numbers(250)"
        )
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            _, ep = _endpoints(b, "clickhouse")
            rules = [
                {"column": "email", "mask": "email"},
                {"column": "phone", "mask": "partial", "keep_start": 2, "target": "phone_masked"},
                {"column": "ip", "mask": "null"},
                {"column": "d", "mask": "date_shift", "shift_days": 3},
            ]
            tables = [
                {"name": "users", "rules": rules},
                {"name": "logs", "rules": [{"column": "email", "mask": "hash"}]},
            ]
            plan = _plan(ep, ep, tables, source_database=sdb, target_database=ddb, batch_size=100)
            p = _preview(b, plan)
            assert p["startable"], p["tables"]
            done = _wait(b, _start(b, plan)["id"])
            assert done["state"] == "succeeded" and done["validation"] == "passed", done
            rows = ch.query(
                f"SELECT id, email, phone_masked, ip, d FROM {ddb}.users ORDER BY id"
            ).result_rows
            assert len(rows) == 1000
            assert all(r[1].endswith("@example.invalid") and r[3] is None for r in rows)
            assert all(r[2].startswith("98") and set(r[2][2:]) == {"*"} for r in rows)
            types = dict(
                ch.query(
                    f"SELECT name, type FROM system.columns WHERE database = '{ddb}' AND table = 'users'"
                ).result_rows
            )
            assert types["ip"] == "Nullable(String)" and "phone" not in types
            logs = ch.query(f"SELECT DISTINCT email FROM {ddb}.logs").result_rows
            assert len(logs) == 1 and len(logs[0][0]) == 32

            key = _plan(
                ep,
                ep,
                [{"name": "users", "rules": [{"column": "id", "target": "uid"}]}],
                source_database=sdb,
                target_database=f"{ddb}x",
            )
            assert "has no database" in " ".join(_preview(b, key)["tables"][0]["issues"])
            ch.command(f"CREATE DATABASE {ddb}x")
            assert "key columns can't be renamed" in " ".join(
                _preview(b, key)["tables"][0]["issues"]
            )
            null_key = _plan(
                ep,
                ep,
                [{"name": "users", "rules": [{"column": "id", "mask": "null"}]}],
                source_database=sdb,
                target_database=f"{ddb}x",
            )
            assert "can't be masked to NULL" in " ".join(
                _preview(b, null_key)["tables"][0]["issues"]
            )
            assert _msg is not None
    finally:
        for db in (sdb, ddb, f"{ddb}x"):
            ch.command(f"DROP DATABASE IF EXISTS {db}")
        ch.close()


def test_units() -> None:
    m = masking.Masker(b"k" * 32)
    r = ColumnRule
    assert m.apply(r(column="a", mask="hash"), "x", None) == m.apply(
        r(column="b", mask="hash"), "x", None
    )
    assert (
        m.apply(r(column="a", mask="hash"), "x", 8)
        == m.apply(r(column="a", mask="hash"), "x", None)[:8]
    )
    assert masking.Masker(b"j" * 32).apply(r(column="a", mask="hash"), "x", None) != m.apply(
        r(column="a", mask="hash"), "x", None
    )
    assert m.apply(r(column="a", mask="email"), "A@B.com", None) == m.apply(
        r(column="a", mask="email"), "a@b.com", None
    )
    assert (
        m.apply(r(column="a", mask="partial", keep_start=1, keep_end=2), "abcdef", None) == "a***ef"
    )
    assert m.apply(r(column="a", mask="partial", keep_end=4), "abc", None) == "***"
    assert m.apply(r(column="a", mask="fixed", value="Z"), None, None) is None
    d = m.apply(r(column="a", mask="date_shift", shift_days=5), date(2026, 1, 1), None)
    assert abs(d - date(2026, 1, 1)) <= timedelta(days=5)
    assert masking.sensitive("customer_email")[1] == "email"  # type: ignore[index]
    assert masking.sensitive("user_password")[0] == "secret"  # type: ignore[index]
    assert masking.sensitive("pincode") is not None and masking.sensitive("pin") is not None
    assert masking.sensitive("order_total") is None and masking.sensitive("opinion") is None
    assert masking.type_kind("clickhouse", "LowCardinality(Nullable(String))") == "text"
    assert masking.type_kind("postgresql", "character varying(20)") == "text"
    assert masking.type_kind("postgresql", "timestamp with time zone") == "date"
    assert masking.max_length("postgresql", "character varying(20)") == 20
    with pytest.raises(ValueError):
        ColumnRule(column="a", mask="fixed")
    with pytest.raises(ValueError):
        ColumnRule(column="a", cast="text'); DROP TABLE x; --")
