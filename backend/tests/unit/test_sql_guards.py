"""SQL guards (KI-144, KI-145): ClickHouse calls that reach outside the server can't hide
behind comments or quotes, and destructive statements are recognised in more shapes."""

import pytest

from app.adapters.base import ProbeError
from app.adapters.sql_workspace import check_query, check_write, external_call
from app.adapters.transfer_engine import check_filter

CH, PG = "clickhouse", "postgresql"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM url/**/('http://x.invalid', CSV, 'a String')",
        "SELECT * FROM url -- c\n ('http://x.invalid', CSV, 'a String')",
        "SELECT * FROM `remote`('h', system.one)",
        "SELECT * FROM \"s3\"('http://x.invalid/b')",
        "SELECT * FROM REMOTESECURE ('h', system.one)",
    ],
)
def test_hidden_external_reads_are_refused(sql: str) -> None:
    with pytest.raises(ProbeError, match="reaches outside the server"):
        check_query(sql, CH)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE q (a String) ENGINE = Kafka('broker:9092', 't', 'g', 'JSONEachRow')",
        "CREATE TABLE q (a String) ENGINE = S3Queue('http://x.invalid/*', 'CSV')",
        "CREATE TABLE d (a String) ENGINE = Distributed('c', 'db', 't')",
        "CREATE DICTIONARY d (k UInt64, v String) PRIMARY KEY k"
        " SOURCE(HTTP(url 'http://x.invalid')) LAYOUT(FLAT()) LIFETIME(0)",
        "CREATE DICTIONARY d (k UInt64) PRIMARY KEY k"
        " SOURCE(EXECUTABLE_POOL(command 'x')) LAYOUT(FLAT()) LIFETIME(0)",
    ],
)
def test_external_engines_and_sources_are_refused(sql: str) -> None:
    with pytest.raises(ProbeError, match="reaches outside the server"):
        check_write(sql, CH)


def test_external_checks_leave_ordinary_sql_alone() -> None:
    assert external_call("SELECT 'url(' AS s, `kafka` FROM t", CH) is None
    assert external_call("SELECT url FROM t WHERE url = 'x'", CH) is None
    assert external_call("SELECT * FROM url('x')", PG) is None  # PostgreSQL: not applicable
    assert check_query("SELECT count() FROM numbers(10)", CH) == "SELECT"
    with pytest.raises(ProbeError, match="reaches outside"):
        check_filter("id IN (SELECT a FROM `url` ('http://x.invalid', CSV, 'a Int8'))", CH)


def _destructive(sql: str, engine: str = PG) -> bool:
    return check_write(sql, engine).destructive


@pytest.mark.parametrize(
    "sql",
    [
        "WITH x AS (SELECT id FROM a WHERE b) DELETE FROM t",
        "WITH x AS (SELECT 1) UPDATE t SET a = 1",
        "UPDATE t SET a = (SELECT b FROM u WHERE u.id = 1)",
        "DELETE FROM t USING (SELECT id FROM u WHERE flag) AS u2",
        "WITH d AS (DELETE FROM t RETURNING *) SELECT count(*) FROM d",
        "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE",
    ],
)
def test_postgres_destructive_shapes(sql: str) -> None:
    assert _destructive(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE OR REPLACE TABLE t (a Int8) ENGINE = MergeTree ORDER BY a",
        "REPLACE TABLE t (a Int8) ENGINE = MergeTree ORDER BY a",
        "EXCHANGE TABLES a AND b",
        "RENAME TABLE a TO b",
        "DETACH TABLE t",
        "ALTER TABLE t MODIFY TTL d + INTERVAL 1 DAY",
        "ALTER TABLE t REPLACE PARTITION 202401 FROM t2",
        "ALTER TABLE t MOVE PARTITION 202401 TO TABLE t2",
        "ALTER TABLE t CLEAR COLUMN a IN PARTITION 202401",
        "OPTIMIZE TABLE t FINAL DEDUPLICATE",
    ],
)
def test_clickhouse_destructive_shapes(sql: str) -> None:
    assert _destructive(sql, CH)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM t WHERE id IN (SELECT id FROM u)",
        "WITH x AS (SELECT 1) UPDATE t SET a = 1 WHERE id = 2",
        "INSERT INTO t VALUES (1) ON CONFLICT (id) DO UPDATE SET a = 2",
        "CREATE TABLE c (id int REFERENCES p ON DELETE CASCADE ON UPDATE CASCADE)",
        "SELECT * FROM t FOR UPDATE",
        "INSERT INTO t SELECT * FROM u WHERE x",
    ],
)
def test_not_destructive(sql: str) -> None:
    assert not _destructive(sql)
    assert not _destructive("ALTER TABLE t ADD COLUMN b Int8", CH)
    assert not _destructive("OPTIMIZE TABLE t FINAL", CH)


def test_migration_dry_run_skips_lasting_calls() -> None:
    """KI-154: statements whose effects a rollback doesn't undo aren't dry-run."""
    from app.adapters.migrations import analyze

    a = analyze(
        "CREATE TABLE t (id bigint DEFAULT nextval('s'));\n"
        "UPDATE t SET id = nextval('s') WHERE id IS NULL;\n"
        "INSERT INTO t SELECT 1 FROM dblink('x', 'SELECT 1') AS r(a int)",
        PG,
    )
    assert [s.lasting for s in a.statements] == [None, "nextval", "dblink"]
