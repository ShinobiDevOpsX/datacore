"""Whole-database, incremental and cross-engine transfers (Phase 9c) on disposable databases."""
# ruff: noqa: S608, E501  (long SQL against random disposable test databases)

import uuid
from decimal import Decimal
from typing import Any

import clickhouse_connect
import pytest

from app.adapters import type_map
from tests.integration.test_access_flow import engine, make, signed_in  # noqa: F401
from tests.integration.test_connectivity import TPW, host
from tests.integration.test_mfa_flow import Browser
from tests.integration.test_transfers import (  # noqa: F401
    DST_DB,
    SRC_DB,
    _endpoints,
    _msg,
    _ok,
    _pg,
    _plan,
    _preview,
    _start,
    _wait,
    pg_data,
    worker,
)

pytestmark = pytest.mark.integration


def _start_previewed(b: Browser, plan: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Previews, then starts the plan the preview returned (whole-database plans)."""
    p = _preview(b, plan)
    assert p["startable"], [(t["table"], t["issues"]) for t in p["tables"] if t["issues"]]
    res = b.post(
        "/api/transfers",
        {"plan": p["plan"], "plan_token": p["plan_token"], "confirm": p["confirm_phrase"]},
    )
    assert res.status_code == 202, res.text
    return p, dict(res.json())


def test_whole_database(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    with _pg("pg14", SRC_DB) as c:
        c.execute("CREATE VIEW items_view AS SELECT id FROM items")
        c.execute("CREATE SCHEMA extra")
        c.execute("CREATE TABLE extra.notes (id int PRIMARY KEY, body text)")
        c.execute("INSERT INTO extra.notes SELECT g, 'n' || g FROM generate_series(1, 40) g")
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        whole = _plan(src, dst, [], all_tables=True, schemas=["public"])
        p = _preview(b, whole)
        assert [t["table"] for t in p["tables"]] == [
            "public.events",
            "public.items",
            "public.moods",
        ]
        assert not p["plan"]["all_tables"] and len(p["plan"]["tables"]) == 3
        moods = next(t for t in p["tables"] if t["table"] == "public.moods")
        assert not p["startable"] and any("Type mood" in i for i in moods["issues"])
        with _pg("pg17", DST_DB) as c:
            c.execute("CREATE TYPE mood AS ENUM ('ok', 'meh')")

        # Only the previewed (expanded) plan can start.
        p = _preview(b, whole)
        res = b.post("/api/transfers", {"plan": whole, "plan_token": p["plan_token"]})
        assert res.status_code == 400 and "plan the preview returned" in _msg(res)
        _, t = _start_previewed(b, whole)
        done = _wait(b, t["id"])
        assert done["state"] == "succeeded" and done["tables_total"] == 3, done
        with _pg("pg17", DST_DB) as c:
            assert c.execute("SELECT count(*) FROM items").fetchone() == (2500,)
            assert c.execute("SELECT count(*) FROM events").fetchone() == (1200,)
            assert c.execute("SELECT to_regclass('items_view')").fetchone() == (None,)

        # Every schema: the new one is listed too (and needs creating on the destination).
        p = _preview(b, _plan(src, dst, [], all_tables=True, all_mode="append"))
        assert "extra.notes" in [t["table"] for t in p["tables"]]
        assert all(t["mode"] == "append" for t in p["plan"]["tables"])
        res = b.post(
            "/api/transfers/preview", _plan(src, dst, [], all_tables=True, schemas=["nope"])
        )
        assert res.status_code == 400 and "no tables" in _msg(res)
        res = b.post(
            "/api/transfers/preview", _plan(src, dst, [{"name": "items"}], all_tables=True)
        )
        assert res.status_code == 422


def test_incremental(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    with _pg("pg14", SRC_DB) as c:
        c.execute("CREATE TABLE orders (id int PRIMARY KEY, updated timestamptz NOT NULL, v text)")
        c.execute("CREATE INDEX ON orders (updated)")
        c.execute(
            "INSERT INTO orders SELECT g, timestamptz '2026-03-01 10:00+00' + g * interval '1 min', 'v' || g"
            " FROM generate_series(1, 100) g"
        )
    _, admin = make(engine, "admin")
    with Browser() as b:
        signed_in(b, admin)
        src, dst = _endpoints(b, "postgresql")
        tables = [{"name": "orders", "watermark": "updated", "mode": "upsert"}, {"name": "events"}]
        p = _preview(b, _plan(src, dst, tables))
        orders = p["tables"][0]
        assert any("Incremental by updated" in w for w in orders["warnings"])
        assert not any("first column of an index" in w for w in orders["warnings"])
        first = _wait(b, _start(b, _plan(src, dst, tables))["id"])
        assert first["state"] == "succeeded" and first["validation"] == "passed", first
        mark = first["tables"][0]["high_water"]
        assert mark and mark.startswith("2026-03-01 11:40:00")

        with _pg("pg14", SRC_DB) as c:
            c.execute(
                "INSERT INTO orders SELECT g, timestamptz '2026-03-02 10:00+00' + g * interval '1 min', 'v' || g"
                " FROM generate_series(101, 150) g"
            )
            c.execute(
                "UPDATE orders SET v = 'changed', updated = timestamptz '2026-03-03 00:00+00' WHERE id <= 5"
            )
            c.execute("DELETE FROM orders WHERE id BETWEEN 50 AND 52")
        nxt = _ok(b.get(f"/api/transfers/{first['id']}/incremental-plan"))
        assert nxt["left_out"] == ["public.events"]
        plan = nxt["plan"]
        assert plan["content"] == "data" and plan["previous_transfer_id"] == first["id"]
        assert plan["tables"][0]["since"] == mark and plan["tables"][0]["mode"] == "upsert"
        p = _preview(b, plan)
        assert p["tables"][0]["source_rows"] == 55  # 50 new + 5 updated
        second = _wait(b, _start(b, plan)["id"])
        assert second["state"] == "succeeded" and second["rows_copied"] == 55, second
        assert second["previous_transfer_id"] == first["id"]
        with _pg("pg17", DST_DB) as c:
            assert c.execute("SELECT count(*) FROM orders").fetchone() == (
                150,
            )  # deletes not carried over
            assert c.execute("SELECT count(*) FROM orders WHERE v = 'changed'").fetchone() == (5,)

        # Nothing new: succeeds with no rows, keeps the mark.
        third_plan = _ok(b.get(f"/api/transfers/{second['id']}/incremental-plan"))["plan"]
        third = _wait(b, _start(b, third_plan)["id"])
        assert third["state"] == "succeeded" and third["rows_copied"] == 0, third
        assert third["tables"][0]["high_water"] == second["tables"][0]["high_water"]

        # Checks before anything runs.
        bad = _plan(
            src,
            dst,
            [
                {"name": "orders", "watermark": "updated", "since": "not a time", "mode": "append"},
                {"name": "events", "watermark": "kind"},
                {"name": "items", "watermark": "id", "since": "5", "mode": "replace"},
            ],
            content="data",
        )
        issues = [" ".join(t["issues"]) for t in _preview(b, bad)["tables"]]
        assert "isn't a valid timestamp" in issues[0]
        assert "a watermark must be an integer" in issues[1]
        assert "must append or upsert" in issues[2]
        res = b.post("/api/transfers/preview", _plan(src, dst, [{"name": "orders", "since": "1"}]))
        assert res.status_code == 422
        res = b.post("/api/transfers/preview", {**plan, "previous_transfer_id": str(uuid.uuid4())})
        assert res.status_code == 400 and "previous transfer" in _msg(res)
        res = b.get(f"/api/transfers/{uuid.uuid4()}/incremental-plan")
        assert res.status_code == 404


def test_cross_engine(engine: Any, worker: None, pg_data: None) -> None:  # noqa: F811
    chdb = f"dc9x_{uuid.uuid4().hex[:6]}"
    ch = clickhouse_connect.get_client(host=host("ch"), username="probe", password=TPW)
    with _pg("pg14", SRC_DB) as c:
        c.execute(
            "CREATE TABLE mix (id bigint PRIMARY KEY, i int, s smallint NOT NULL, n numeric(12,3), f double precision,"
            " b boolean, t text, vc varchar(20), d date, ts timestamp, tz timestamptz, u uuid, j jsonb, arr int[])"
        )
        c.execute(
            "INSERT INTO mix SELECT g, CASE WHEN g % 7 = 0 THEN NULL ELSE g * 3 END, g % 100, g * 1.125, g / 3.0,"
            " g % 2 = 0, 'text ' || g, 'v' || g, date '2026-01-01' + g, timestamp '2026-01-01 08:00' + g * interval '1 s',"
            " timestamptz '2026-01-01 08:00+05:30' + g * interval '1 s', gen_random_uuid(), jsonb_build_object('g', g),"
            " ARRAY[g, g + 1] FROM generate_series(1, 700) g"
        )
    try:
        ch.command(f"CREATE DATABASE {chdb}")
        ch.command(
            f"CREATE TABLE {chdb}.arrs (id UInt32, a Array(Int32)) ENGINE = MergeTree ORDER BY id"
        )
        ch.command(f"INSERT INTO {chdb}.arrs VALUES (1, [1, 2])")
        _, admin = make(engine, "admin")
        with Browser() as b:
            signed_in(b, admin)
            pg_src, pg_dst = _endpoints(b, "postgresql")
            _, ch_ep = _endpoints(b, "clickhouse")
            to_ch = _plan(pg_src, ch_ep, [{"name": "mix"}], target_database=chdb)
            t = _preview(b, to_ch)["tables"][0]
            issues = " ".join(t["issues"])
            assert "j: jsonb has no ClickHouse equivalent" in issues and "arr: integer[]" in issues
            assert any("1900-01-01" in w for w in t["warnings"]) and any(
                "UTC" in w for w in t["warnings"]
            )
            mapped = {c["name"]: c["target_type"] for c in t["source_columns"]}
            assert (
                mapped["n"] == "Decimal(12, 3)"
                and mapped["id"] == "Int64"
                and mapped["d"] == "Date32"
            )
            rules = [{"column": "j", "cast": "String"}, {"column": "arr", "cast": "String"}]
            to_ch["tables"] = [{"name": "mix", "rules": rules}]
            done = _wait(b, _start(b, to_ch)["id"])
            assert done["state"] == "succeeded" and done["validation"] == "passed", done
            types = dict(
                ch.query(
                    f"SELECT name, type FROM system.columns WHERE database = '{chdb}' AND table = 'mix'"
                ).result_rows
            )
            assert (
                types["id"] == "Int64" and types["s"] == "Int16" and types["i"] == "Nullable(Int32)"
            )
            assert (
                types["tz"] == "Nullable(DateTime64(6, 'UTC'))" and types["j"] == "Nullable(String)"
            )
            assert (
                ch.command(
                    f"SELECT sorting_key FROM system.tables WHERE database = '{chdb}' AND name = 'mix'"
                )
                == "id"
            )
            row = ch.query(
                f"SELECT count(), countIf(i IS NULL), sum(n), any(j) FROM {chdb}.mix WHERE id = 1 OR id > 0"
            ).result_rows[0]
            assert row[0] == 700 and row[1] == 100 and row[2] == Decimal("276018.750")
            assert ch.command(f"SELECT j FROM {chdb}.mix WHERE id = 3") == '{"g": 3}'

            # And back: ClickHouse → PostgreSQL, compared with the original.
            back = _plan(ch_ep, pg_dst, [{"name": "mix"}], source_database=chdb)
            t = _preview(b, back)["tables"][0]
            assert t["issues"] == [] and any("no primary key" in w for w in t["warnings"])
            mapped = {c["name"]: c["target_type"] for c in t["source_columns"]}
            assert mapped["tz"] == "timestamp(6) with time zone" and mapped["n"] == "numeric(12,3)"
            assert _preview(b, {**back, "tables": [{"name": "mix", "mode": "upsert"}]})["tables"][
                0
            ]["issues"]
            done = _wait(b, _start(b, back)["id"])
            assert done["state"] == "succeeded" and done["validation"] == "passed", done
            cols = "id, i, s, n, f, b, t, vc, d, ts, tz, u, j::text, arr::text"
            with _pg("pg14", SRC_DB) as s, _pg("pg17", DST_DB) as d:
                want = s.execute(f"SELECT {cols} FROM mix ORDER BY id").fetchall()
                got = d.execute(
                    "SELECT id, i, s, n, f, b, t, vc, d, ts, tz, u, j, arr FROM mix ORDER BY id"
                ).fetchall()
                nn = dict(
                    d.execute(
                        "SELECT column_name, is_nullable FROM information_schema.columns WHERE table_name = 'mix'"
                    ).fetchall()
                )
            assert got == want  # arrays and json went through as text both ways
            assert nn["id"] == "NO" and nn["s"] == "NO" and nn["i"] == "YES"

            arrs = _preview(b, _plan(ch_ep, pg_dst, [{"name": "arrs"}], source_database=chdb))[
                "tables"
            ][0]
            assert any("Array(Int32) has no PostgreSQL equivalent" in i for i in arrs["issues"])
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {chdb}")
        ch.close()


def test_units() -> None:
    assert type_map.pg_to_ch("numeric(80,2)") == (None, [])
    assert type_map.pg_to_ch("character varying(20)")[0] == "String"
    assert type_map.pg_to_ch("timestamp(3) without time zone")[0] == "DateTime64(3)"
    assert type_map.pg_to_ch("json") == (None, [])
    assert type_map.ch_to_pg("LowCardinality(Nullable(String))") == ("text", True, [])
    assert type_map.ch_to_pg("UInt64")[0] == "numeric(20,0)"
    assert type_map.ch_to_pg("DateTime('Asia/Kolkata')")[0] == "timestamp with time zone"
    assert type_map.ch_to_pg("DateTime64(9)")[2] == ["Sub-microsecond precision is lost."]
    assert type_map.ch_to_pg("Enum8('a' = 1)")[0] == "text"
    assert type_map.ch_to_pg("Map(String, UInt8)")[0] is None
    assert type_map.watermark_ok("clickhouse", "Nullable(DateTime64(3))")
    assert not type_map.watermark_ok("postgresql", "text")
