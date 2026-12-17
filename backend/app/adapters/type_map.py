"""Column types between PostgreSQL and ClickHouse (Phase 9c, D-080).

A fixed table: every source type either maps to one destination type or has none, and a
column without one blocks the transfer until it's given a type (a cast). The preview shows
the mapping per column; the plan, with its casts, is what's checksummed."""

import re

_PG_TO_CH = {
    "smallint": "Int16",
    "integer": "Int32",
    "bigint": "Int64",
    "real": "Float32",
    "double precision": "Float64",
    "boolean": "Bool",
    "text": "String",
    "citext": "String",
    "name": "String",
    "bytea": "String",
    "uuid": "UUID",
    "date": "Date32",
}
_CH_TO_PG = {
    "Int8": "smallint",
    "UInt8": "smallint",
    "Int16": "smallint",
    "UInt16": "integer",
    "Int32": "integer",
    "UInt32": "bigint",
    "Int64": "bigint",
    "UInt64": "numeric(20,0)",
    "Int128": "numeric(39,0)",
    "UInt128": "numeric(39,0)",
    "Int256": "numeric(77,0)",
    "UInt256": "numeric(78,0)",
    "Float32": "real",
    "Float64": "double precision",
    "Bool": "boolean",
    "String": "text",
    "UUID": "uuid",
    "Date": "date",
    "Date32": "date",
    "IPv4": "inet",
    "IPv6": "inet",
}
DATE_RANGE = (
    "ClickHouse Date32/DateTime64 hold 1900-01-01 to 2299-12-31; other values stop the transfer."
)


def ch_unwrap(t: str) -> tuple[str, bool]:
    """(inner type, nullable) without Nullable(...) and LowCardinality(...)."""
    nullable = False
    while True:
        m = re.fullmatch(r"(Nullable|LowCardinality)\((.*)\)", t.strip())
        if not m:
            return t.strip(), nullable
        nullable = nullable or m.group(1) == "Nullable"
        t = m.group(2)


def pg_to_ch(pg_type: str) -> tuple[str | None, list[str]]:
    """The ClickHouse type for a PostgreSQL column (without Nullable), and notes."""
    t = pg_type.strip().lower()
    if t in _PG_TO_CH:
        out = _PG_TO_CH[t]
        return out, [DATE_RANGE] if out == "Date32" else []
    if t.startswith(("character varying", "character(", "varchar")) or t == "character":
        return "String", []
    m = re.fullmatch(r"numeric\((\d+),\s*(\d+)\)", t)
    if m:
        p, s = int(m.group(1)), int(m.group(2))
        return (f"Decimal({p}, {s})", []) if p <= 76 else (None, [])
    m = re.fullmatch(r"timestamp(?:\((\d)\))? without time zone", t)
    if m:
        return f"DateTime64({m.group(1) or 6})", [DATE_RANGE]
    m = re.fullmatch(r"timestamp(?:\((\d)\))? with time zone", t)
    if m:
        return f"DateTime64({m.group(1) or 6}, 'UTC')", [
            DATE_RANGE,
            "Stored in UTC: ClickHouse keeps no time zone per value.",
        ]
    return None, []


def ch_to_pg(ch_type: str) -> tuple[str | None, bool, list[str]]:
    """The PostgreSQL type for a ClickHouse column, whether it's nullable, and notes."""
    inner, nullable = ch_unwrap(ch_type)
    if inner in _CH_TO_PG:
        return _CH_TO_PG[inner], nullable, []
    if re.fullmatch(r"Enum(8|16)\(.*\)", inner):
        return "text", nullable, []
    m = re.fullmatch(r"Decimal(?:32|64|128|256)?\((\d+),\s*(\d+)\)", inner)
    if m:
        return f"numeric({m.group(1)},{m.group(2)})", nullable, []
    m = re.fullmatch(r"DateTime(?:\('([^']*)'\))?", inner)
    if m:
        return (
            ("timestamp with time zone" if m.group(1) else "timestamp without time zone"),
            nullable,
            [],
        )
    m = re.fullmatch(r"DateTime64\((\d)(?:,\s*'([^']*)')?\)", inner)
    if m:
        p = int(m.group(1))
        notes = ["Sub-microsecond precision is lost."] if p > 6 else []
        kind = "with time zone" if m.group(2) else "without time zone"
        return f"timestamp({min(p, 6)}) {kind}", nullable, notes
    return None, nullable, []


def watermark_ok(engine: str, t: str) -> bool:
    """Types that suit a watermark: integers, decimals, dates and timestamps."""
    if engine == "clickhouse":
        inner, _ = ch_unwrap(t)
        return bool(re.fullmatch(r"U?Int\d+|Decimal.*|Date(32)?|DateTime.*", inner))
    t = t.lower()
    return t in ("smallint", "integer", "bigint", "date") or t.startswith(("numeric", "timestamp"))
