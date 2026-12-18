"""Transfer engine (Phase 9a, D-075): PostgreSQL and ClickHouse, within and between engines.

Workers only. The source is read with the endpoint's normal (read-only) login: PostgreSQL in
read-only transactions, ClickHouse with `readonly=2`. The destination is written with its
management login. Rows stream source → worker → destination in bounded batches and are never
written to disk:

- PostgreSQL: `COPY (SELECT …) TO STDOUT` piped into `COPY … FROM STDIN` (text format, so
  every type round-trips); upserts go through a temporary staging table.
- ClickHouse: `SELECT … FORMAT Native` inserted with `INSERT … FORMAT Native`.

Tables with a key (PostgreSQL primary key; ClickHouse sorting key of plain columns) are
copied in key ranges: each batch is "key > last checkpoint AND key <= the key of the
batch-size'th next row", committed on its own, and the checkpoint is that upper key (as
text). Ties on a non-unique ClickHouse key stay in one batch. Tables without a key are
copied in one pass (PostgreSQL: one destination transaction).

Phase 9b: column rules rename and re-type destination columns, and mask values. Tables
with masks are read row by row and masked in the worker (`app/adapters/masking.py`) before
anything reaches the destination.

Phase 9c: incremental tables add a watermark range to the source filter; `CrossEngine`
copies between PostgreSQL and ClickHouse through a fixed type mapping."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import ProbeError
from app.adapters.sql_workspace import CH_FORBIDDEN_WORDS, check_query, external_call, words

PG_KINDS = {
    "r": "table",
    "p": "partitioned table",
    "v": "view",
    "m": "materialized view",
    "f": "foreign table",
}
CH_ENGINES_PLAIN = frozenset({"Log", "TinyLog", "StripeLog", "Memory"})
PREVIEW_COUNT_SECONDS = 20


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- row filters


_FILTER_TOP_LEVEL = frozenset(
    {
        "ORDER", "LIMIT", "OFFSET", "FETCH", "UNION", "INTERSECT", "EXCEPT", "GROUP",
        "HAVING", "WINDOW", "INTO", "FOR", "RETURNING", "FROM", "SETTINGS", "FORMAT",
    }
)  # fmt: skip


def check_filter(where: str, engine: str) -> None:
    """A row filter is one boolean expression for the source's WHERE clause: no comments,
    semicolons or unbalanced parentheses (which could change the statement around it), no
    clauses after it, and on ClickHouse nothing that reaches outside the server. It only
    ever runs on the source, read-only."""
    pg = engine == "postgresql"
    depth, i, n = 0, 0, len(where)
    while i < n:
        ch = where[i]
        if where.startswith("--", i) or where.startswith("/*", i) or (not pg and ch == "#"):
            raise ProbeError("Row filters can't contain comments.")
        if ch == ";":
            raise ProbeError("Row filters can't contain semicolons.")
        if ch in "'\"`" or (pg and ch == "$"):
            j = _skip(where, i, pg)
            i = j
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ProbeError("The row filter has an unmatched ')'.")
        elif ch.isalpha() or ch == "_":
            j = i
            while j < n and (where[j].isalnum() or where[j] in "_$"):
                j += 1
            word = where[i:j].upper()
            if depth == 0 and word in _FILTER_TOP_LEVEL:
                raise ProbeError(f"Row filters are a condition only; {word} isn't allowed.")
            i = j
            continue
        i += 1
    if depth:
        raise ProbeError("The row filter has an unmatched '('.")
    for w in words(where, engine):
        if not pg and w.text in CH_FORBIDDEN_WORDS:
            raise ProbeError(f"{w.text} isn't allowed in a row filter.")
    if fn := external_call(where, engine):
        raise ProbeError(f"{fn}() reaches outside the server and isn't allowed in a row filter.")

    check_query(f"SELECT 1 WHERE {where}", engine)


def _skip(sql: str, i: int, pg: bool) -> int:
    """End of the string, quoted identifier or dollar-quoted string starting at i."""
    from app.adapters.sql_workspace import _pg_escape_string, _skip_quoted

    ch = sql[i]
    if ch == "$":
        j = i + 1
        while j < len(sql) and (sql[j].isalnum() or sql[j] == "_"):
            j += 1
        if j < len(sql) and sql[j] == "$" and not sql[i + 1 : j][:1].isdigit():
            tag = sql[i : j + 1]
            end = sql.find(tag, j + 1)
            if end < 0:
                raise ProbeError("Unterminated dollar-quoted string.")
            return end + len(tag)
        return j
    return _skip_quoted(sql, i, ch, backslash=not pg or _pg_escape_string(sql, i))


# ---------------------------------------------------------------- table descriptions


@dataclass
class Col:
    name: str
    type: str
    not_null: bool = False
    has_default: bool = False
    writable: bool = True  # False: generated (PostgreSQL), MATERIALIZED/ALIAS/EPHEMERAL (CH)
    in_key: bool = False  # ClickHouse: part of the sorting/partition/primary/sampling key
    attnum: int = 0


@dataclass
class TableInfo:
    exists: bool
    kind: str = ""
    kind_ok: bool = True
    columns: list[Col] = field(default_factory=list)
    key: list[str] | None = None  # resumable key
    pk: list[str] | None = None  # PostgreSQL primary key
    estimate: int | None = None
    oid: int = 0
    ch_create: str | None = None
    ch_engine_full: str | None = None

    def col(self, name: str) -> Col | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass
class TablePlan:
    """What happens to one table, as the preview shows it and the worker re-checks it.
    `columns` are source names; `targets` the destination names in the same order, with
    their destination types in `dest_types`; `pk` is in destination names."""

    label: str
    action: str
    columns: list[str]
    key: list[str] | None
    resumable: bool
    creating: bool
    copying: bool
    pk: list[str] | None
    targets: list[str] = field(default_factory=list)
    dest_types: list[str] = field(default_factory=list)
    limits: list[int | None] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source_rows: int | None = None
    target_rows: int | None = None
    estimate: int | None = None
    source_columns: list[dict[str, Any]] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "table": self.label,
            "action": self.action,
            "columns": self.columns,
            "targets": self.targets,
            "key": self.key,
            "resumable": self.resumable,
            "source_rows": self.source_rows,
            "target_rows": self.target_rows,
            "estimate": self.estimate,
            "issues": self.issues,
            "warnings": self.warnings,
            "source_columns": self.source_columns,
        }


ENGINE_NAMES = {"postgresql": "PostgreSQL", "clickhouse": "ClickHouse"}


def plan_table(
    eng: Any,
    spec: Any,
    content: str,
    *,
    same_table: bool,
    started: bool = False,
    counts: bool = True,
    require_masking: bool = False,
) -> tuple[TablePlan, TableInfo, TableInfo]:
    """Checks one table against both sides. `started` (a resumed table) skips the
    "destination must be empty" check: the rows there came from this transfer.
    `require_masking` (production → lower environments, on top of approval) turns unmasked
    sensitive-looking columns into blocking issues."""
    from app.adapters.masking import TEXT_MASKS, max_length, nullable, sensitive, type_kind
    from app.adapters.type_map import watermark_ok

    label = spec.label()
    src = eng.inspect("source", spec)
    tp = TablePlan(label, "", [], None, False, False, content != "schema", None)
    if not src.exists:
        tp.issues.append("Doesn't exist on the source.")
        return tp, src, TableInfo(False)
    tp.estimate = src.estimate
    if not src.kind_ok:
        tp.issues.append(f"It's a {src.kind}; only tables can be copied.")
        return tp, src, TableInfo(False)
    missing = [c for c in spec.columns or [] if src.col(c) is None]
    missing += [
        r.column for r in spec.rules if src.col(r.column) is None and r.column not in missing
    ]
    if missing:
        tp.issues.append(f"No such column on the source: {', '.join(missing)}.")
        return tp, src, TableInfo(False)
    tgt = eng.inspect("target", spec)
    if same_table:
        tp.issues.append("The source and destination are the same table.")
    if tgt.exists and not tgt.kind_ok:
        tp.issues.append(f"The destination is a {tgt.kind}; only tables can be written.")
        return tp, src, tgt
    pg_s = eng.engine == "postgresql"
    pg_t = eng.target_engine == "postgresql"
    cross = eng.engine != eng.target_engine
    tp.creating = not tgt.exists and content != "data"
    # PostgreSQL generated columns are read like any other (created as plain columns);
    # ClickHouse MATERIALIZED/ALIAS columns are recreated by the table definition (or, across
    # engines, not copied).
    cols = (
        list(spec.columns) if spec.columns else [c.name for c in src.columns if c.writable or pg_s]
    )
    uncopied = [r.column for r in spec.rules if r.column not in cols]
    if uncopied:
        tp.issues.append(f"Rules for columns that aren't copied: {', '.join(uncopied)}.")
    if not tgt.exists:
        if content == "data":
            tp.issues.append(
                "Doesn't exist on the destination. Choose schema and data, or create it first."
            )
        elif not eng.namespace_exists(spec):
            tp.issues.append(
                f"The destination has no {eng.namespace_word} for it: create it first."
            )
        else:
            issues, warnings = eng.create_issues(spec, src, cols)
            tp.issues += issues
            tp.warnings += warnings
    else:
        cols = _compatible(eng, spec, src, tgt, cols, tp)
    tp.columns = cols
    tp.targets = [spec.target_of(c) for c in cols]
    dupes = sorted({t for t in tp.targets if tp.targets.count(t) > 1})
    if dupes:
        tp.issues.append(f"Two columns would be written to {', '.join(dupes)}.")
    # Destination types: the existing column's, or what creation will use.
    for c, t in zip(cols, tp.targets, strict=True):
        existing = tgt.col(t) if tgt.exists else None
        s_col = src.col(c)
        tp.dest_types.append(
            existing.type if existing else ((eng.dest_type(spec, s_col) if s_col else None) or "")
        )
    tp.limits = [max_length(eng.target_engine, t) for t in tp.dest_types]
    key_cols = set(src.key or []) | set(src.pk or [])
    if pg_t:
        ch_key: set[str] = set()
    elif cross:
        ch_key = set(src.pk) if src.pk and set(src.pk) <= set(cols) else set()
    else:
        ch_key = {c.name for c in src.columns if c.in_key}
    for r in spec.rules:
        s_col = src.col(r.column)
        if s_col is None or r.column not in cols:
            continue
        kind = type_kind(eng.engine, s_col.type)
        dest = tgt.col(spec.target_of(r.column)) if tgt.exists else None
        if r.mask in TEXT_MASKS and kind != "text":
            tp.issues.append(
                f"{r.column}: the {r.mask} mask needs a text column; it's {s_col.type}."
            )
        if r.mask == "date_shift" and kind != "date":
            tp.issues.append(
                f"{r.column}: the date_shift mask needs a date or timestamp; it's {s_col.type}."
            )
        if r.mask == "null":
            src_not_null = s_col.not_null if pg_s else not nullable("clickhouse", s_col.type)
            if dest is not None and (dest.not_null or not nullable(eng.target_engine, dest.type)):
                tp.issues.append(
                    f"{r.column}: can't be masked to NULL, the destination column is NOT NULL."
                )
            elif not tgt.exists and r.column in ch_key:
                tp.issues.append(f"{r.column}: a ClickHouse key column can't be masked to NULL.")
            elif not tgt.exists and pg_t and src_not_null:
                tp.warnings.append(
                    f"{r.column}: created without NOT NULL so it can hold the NULL mask."
                )
        if r.mask != "none" and r.column in key_cols:
            tp.warnings.append(f"{r.column} is a key column: masking it can make values collide.")
        if r.cast and tgt.exists:
            tp.warnings.append(
                f"{r.column}: the type {r.cast} is only used when creating the table."
            )
        if (
            not tgt.exists
            and not cross
            and not pg_t
            and s_col.in_key
            and r.target not in (None, r.column)
        ):
            tp.issues.append(f"{r.column}: ClickHouse key columns can't be renamed.")
    # Every source column, with what it becomes; sensitive-looking ones without a mask.
    dest_of = dict(zip(cols, tp.dest_types, strict=True))
    for c in src.columns:
        hit = sensitive(c.name)
        r = spec.rule(c.name)
        suggestion = None
        if hit:
            kind = type_kind(eng.engine, c.type)
            mask = hit[1]
            if (mask in TEXT_MASKS and kind != "text") or (mask == "date_shift" and kind != "date"):
                mask = "null" if not c.not_null else ("hash" if kind == "text" else "none")
            suggestion = None if mask == "none" else mask
        tp.source_columns.append(
            {
                "name": c.name,
                "type": c.type,
                "copied": c.name in cols,
                "target_type": dest_of.get(c.name) or None,
                "sensitive": hit[0] if hit else None,
                "suggested_mask": suggestion,
            }
        )
        if hit and c.name in cols and (r is None or r.mask == "none") and content != "schema":
            msg = f"{c.name} looks like {hit[0]} and isn't masked."
            (tp.issues if require_masking else tp.warnings).append(
                msg
                + (
                    " Masking is required from production to lower environments."
                    if require_masking
                    else ""
                )
            )
    _watermark(eng, spec, src, cols, content, tp, watermark_ok)
    tp.key = src.key
    tp.resumable = src.key is not None
    if content == "schema":
        tp.action = "create table" if tp.creating else "exists: skipped"
        return tp, src, tgt
    tp.action = "create and copy" if tp.creating else "copy into existing table"
    mode = spec.mode
    if mode == "upsert":
        if not pg_t:
            tp.issues.append("Upsert isn't available on ClickHouse: use append or replace.")
        else:
            if tgt.exists:
                pk = tgt.pk
            else:
                pk = (
                    [spec.target_of(k) for k in src.pk]
                    if pg_s and src.pk and set(src.pk) <= set(cols)
                    else None
                )
            if not pk:
                tp.issues.append("Upsert needs a primary key on the destination table.")
            elif not set(pk) <= set(tp.targets):
                tp.issues.append("Upsert needs every primary key column to be copied.")
            tp.pk = pk
    if not tp.resumable:
        tp.warnings.append(
            "No key to copy in batches: copied in one destination transaction, restarted from"
            " the beginning if interrupted."
            if pg_t
            else "No key to copy in batches: copied in one pass. If interrupted it can't"
            " be resumed (ClickHouse has no transactions) unless the table's mode is replace."
        )
    if spec.masked() or cross:
        tp.warnings.append(
            "Rows are converted one by one in the worker"
            f"{' (masks)' if spec.masked() else ''}{' (between engines)' if cross else ''}:"
            " slower than a plain copy."
        )
    if tgt.exists and counts:
        tp.target_rows = eng.count("target", spec, None, PREVIEW_COUNT_SECONDS)
    if tgt.exists and not started:
        has_rows = eng.has_rows(spec)
        if has_rows and mode == "empty_only":
            tp.issues.append(
                "The destination table already has rows. Choose append, upsert or replace for it."
            )
        if has_rows and mode == "replace":
            n = tp.target_rows
            tp.warnings.append(
                f"All {'' if n is None else f'{n:,} '}rows in the destination table are"
                " deleted first."
            )
    if counts:
        tp.source_rows = eng.count("source", spec, spec.where, PREVIEW_COUNT_SECONDS)
    return tp, src, tgt


def _watermark(
    eng: Any, spec: Any, src: TableInfo, cols: list[str], content: str, tp: TablePlan, ok: Any
) -> None:
    """Incremental checks; sets the engine's lower bound so counts see only new rows."""
    if spec.since is not None:
        if content != "data":
            tp.issues.append("An incremental run copies data only.")
        if spec.mode not in ("append", "upsert"):
            tp.issues.append("An incremental run must append or upsert.")
    if not spec.watermark or content == "schema":
        return
    w = src.col(spec.watermark)
    if w is None:
        tp.issues.append(f"No such watermark column on the source: {spec.watermark}.")
        return
    if spec.watermark not in cols:
        tp.issues.append("The watermark column must be copied.")
    if not ok(eng.engine, w.type):
        tp.issues.append(
            f"{spec.watermark} is {w.type}: a watermark must be an integer,"
            " decimal, date or timestamp column."
        )
        return
    if spec.since is not None and not eng.value_ok(w.type, spec.since):
        tp.issues.append(f"The starting value {spec.since!r} isn't a valid {w.type}.")
        return
    eng.marks[spec.label()] = (spec.watermark, w.type, spec.since)
    if not eng.indexed(spec, src, spec.watermark):
        tp.warnings.append(
            f"{spec.watermark} isn't the first column of an index or key: "
            "every run reads the whole table."
        )
    tp.warnings.append(
        f"Incremental by {spec.watermark}"
        + (f", rows above {spec.since}" if spec.since is not None else "")
        + ". Rows deleted on the source, and rows changed without raising it, aren't carried over."
    )


def _compatible(
    eng: Any, spec: Any, src: TableInfo, tgt: TableInfo, cols: list[str], tp: TablePlan
) -> list[str]:
    from app.adapters.masking import type_kind
    from app.adapters.type_map import ch_unwrap

    cross = eng.engine != eng.target_engine
    out = []
    for name in cols:
        dest = spec.target_of(name)
        t = tgt.col(dest)
        s = src.col(name)
        shown = name if dest == name else f"{name} (as {dest})"
        if t is None:
            tp.issues.append(f"Column {dest} doesn't exist on the destination.")
            continue
        if not t.writable:
            if spec.columns or spec.rule(name):
                tp.issues.append(
                    f"Column {shown} is computed on the destination and can't be written."
                )
            else:
                tp.warnings.append(f"Column {dest} is computed on the destination: not copied.")
            continue
        r = spec.rule(name)
        expected = eng.map_type(s.type) if s is not None else None
        if (
            cross
            and expected is None
            and s is not None
            and type_kind(eng.target_engine, t.type) != "text"
        ):
            tp.issues.append(
                f"Column {shown}: {s.type} has no {ENGINE_NAMES[eng.target_engine]} equivalent;"
                " the destination column must be text."
            )
        elif (
            s is not None
            and expected is not None
            and _norm_type(ch_unwrap(expected)[0]) != _norm_type(ch_unwrap(t.type)[0])
            and not (r and r.mask != "none")
        ):
            tp.warnings.append(
                f"Column {shown} is {s.type} on the source and {t.type} on the destination;"
                " a value that doesn't convert stops the transfer."
            )
        out.append(name)
    if eng.target_engine == "postgresql":
        written = {spec.target_of(c) for c in out}
        for t in tgt.columns:
            if t.writable and t.not_null and not t.has_default and t.name not in written:
                tp.issues.append(f"Destination column {t.name} is NOT NULL and isn't copied.")
    return out


def _norm_type(t: str) -> str:
    return t.replace(" ", "").lower()


def _masker(
    eng: Any, spec: Any, cols: list[str], limits: list[int | None]
) -> Callable[[Any], tuple[Any, ...]]:
    """Row transform: masked positions are replaced in the worker."""
    rules = [spec.rule(c) for c in cols]
    active = [
        (i, r, limits[i] if i < len(limits) else None)
        for i, r in enumerate(rules)
        if r is not None and r.mask != "none"
    ]
    masker = eng.masker

    def apply(row: Any) -> tuple[Any, ...]:
        if not active:
            return tuple(row)
        out = list(row)
        for i, r, limit in active:
            out[i] = masker.apply(r, out[i], limit)
        return tuple(out)

    return apply


# ---------------------------------------------------------------- PostgreSQL


class PgEngine:
    engine = target_engine = "postgresql"
    namespace_word = "schema"
    masker: Any = None

    def __init__(
        self, src: Any, tgt: Any, batch_size: int, timeout_s: int, target_schema: str = "public"
    ) -> None:
        self.src, self.tgt, self.batch, self.timeout_s = src, tgt, batch_size, timeout_s
        self.target_schema = target_schema
        # Incremental bounds per table label: (column, type, lower) and the run's upper bound.
        self.marks: dict[str, tuple[str, str, str | None]] = {}
        self.uppers: dict[str, str | None] = {}

    def _conn(self, side: str) -> Any:
        return self.src if side == "source" else self.tgt

    def schema_of(self, spec: Any) -> str:
        return str(spec.schema_name or self.target_schema)

    def ident(self, spec: Any) -> Any:
        from psycopg import sql

        return sql.Identifier(self.schema_of(spec), spec.name)

    def inspect(self, side: str, spec: Any) -> TableInfo:
        conn = self._conn(side)
        row = conn.execute(
            "SELECT c.oid, c.relkind, greatest(c.reltuples, 0)::bigint FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND c.relname = %s",
            (self.schema_of(spec), spec.name),
        ).fetchone()
        if row is None:
            conn.commit()
            return TableInfo(False)
        oid, relkind, est = row
        info = TableInfo(True, PG_KINDS.get(relkind, relkind), relkind in ("r", "p"), oid=oid)
        info.estimate = int(est) if est else None
        cols = conn.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,"
            " a.atthasdef OR a.attidentity <> '', a.attgenerated <> '', a.attnum"
            " FROM pg_attribute a WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped"
            " ORDER BY a.attnum",
            (oid,),
        ).fetchall()
        info.columns = [Col(n, t, nn, d, not g, attnum=num) for n, t, nn, d, g, num in cols]
        pk = conn.execute(
            "SELECT a.attname FROM pg_index i"
            " JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(attnum, ord) ON true"
            " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum"
            " WHERE i.indrelid = %s AND i.indisprimary ORDER BY k.ord",
            (oid,),
        ).fetchall()
        info.pk = [r[0] for r in pk] or None
        info.key = info.pk
        conn.commit()
        return info

    def list_tables(self, schemas: list[str] | None) -> list[tuple[str | None, str]]:
        rows = self.src.execute(
            "SELECT n.nspname, c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition"
            " AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
            " AND n.nspname NOT LIKE 'pg\\_toast%%' AND n.nspname NOT LIKE 'pg\\_temp%%'"
            " AND (%s::text[] IS NULL OR n.nspname = ANY(%s::text[])) ORDER BY 1, 2 LIMIT 2001",
            (schemas, schemas),
        ).fetchall()
        self.src.commit()
        return [(s, n) for s, n in rows]

    def namespace_exists(self, spec: Any) -> bool:
        row = self.tgt.execute(
            "SELECT 1 FROM pg_namespace WHERE nspname = %s", (self.schema_of(spec),)
        ).fetchone()
        self.tgt.commit()
        return row is not None

    @staticmethod
    def dest_type(spec: Any, col: Col) -> str | None:
        r = spec.rule(col.name)
        return r.cast if r is not None and r.cast else col.type

    @staticmethod
    def map_type(t: str) -> str | None:
        return t

    def missing_types(self, types: list[str]) -> list[str]:
        """Type names that don't exist on the destination."""
        if not types:
            return []
        out = [
            r[0]
            for r in self.tgt.execute(
                "SELECT t FROM unnest(%s::text[]) t WHERE to_regtype(t) IS NULL",
                (sorted(set(types)),),
            ).fetchall()
        ]
        self.tgt.commit()
        return out

    def create_issues(
        self, spec: Any, src: TableInfo, cols: list[str]
    ) -> tuple[list[str], list[str]]:
        types = [t for c in src.columns if c.name in cols and (t := self.dest_type(spec, c))]
        issues = [f"Type {t} doesn't exist on the destination." for t in self.missing_types(types)]
        warnings = []
        if src.pk and not set(src.pk) <= set(cols):
            warnings.append("The primary key isn't created: not all of its columns are copied.")
        generated = [c.name for c in src.columns if c.name in cols and not c.writable]
        if generated:
            warnings.append(
                f"Generated on the source, created as plain columns: {', '.join(generated)}."
            )
        if src.kind == "partitioned table":
            warnings.append("Created as a plain (not partitioned) table.")
        warnings.append(
            "Creates columns, types, NOT NULL and the primary key (and indexes if chosen);"
            " defaults, foreign keys, triggers and grants aren't copied."
        )
        return issues, warnings

    def has_rows(self, spec: Any) -> bool:
        from psycopg import sql

        row = self.tgt.execute(
            sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(self.ident(spec))
        ).fetchone()
        self.tgt.commit()
        return bool(row and row[0])

    def _filter(self, spec: Any, bounded: bool = True) -> Any:
        """The row filter plus, for incremental tables, the watermark range."""
        from psycopg import sql

        parts = [_where(spec.where)]
        mark = self.marks.get(spec.label())
        if mark is not None:
            col, type_, lower = mark
            if lower is not None:
                parts.append(
                    sql.SQL("{} > {}::{}").format(
                        sql.Identifier(col), sql.Literal(lower), sql.SQL(type_)
                    )
                )
            upper = self.uppers.get(spec.label())
            if bounded and upper is not None:
                parts.append(
                    sql.SQL("{} <= {}::{}").format(
                        sql.Identifier(col), sql.Literal(upper), sql.SQL(type_)
                    )
                )
        return sql.SQL(" AND ").join(parts)

    def count(self, side: str, spec: Any, where: str | None, timeout_s: int) -> int | None:
        import psycopg
        from psycopg import sql

        conn = self._conn(side)
        cond = self._filter(spec) if side == "source" else _where(where)
        try:
            conn.execute(
                sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(timeout_s * 1000))
            )
            row = conn.execute(
                sql.SQL("SELECT count(*) FROM {} WHERE {}").format(self.ident(spec), cond)
            ).fetchone()
            conn.commit()
            return int(row[0]) if row else None
        except psycopg.errors.QueryCanceled:
            conn.rollback()
            return None

    def max_mark(self, spec: Any) -> str | None:
        """The highest watermark value now (as text): this run's upper bound."""
        from psycopg import sql

        col = self.marks[spec.label()][0]
        row = self.src.execute(
            sql.SQL("SELECT max({})::text FROM {} WHERE {}").format(
                sql.Identifier(col), self.ident(spec), self._filter(spec, bounded=False)
            )
        ).fetchone()
        self.src.commit()
        return row[0] if row else None

    def value_ok(self, type_: str, value: str) -> bool:
        import psycopg
        from psycopg import sql

        try:
            self.src.execute(sql.SQL("SELECT {}::{}").format(sql.Literal(value), sql.SQL(type_)))
            self.src.commit()
            return True
        except psycopg.Error:
            self.src.rollback()
            return False

    def indexed(self, spec: Any, src: TableInfo, column: str) -> bool:
        col = src.col(column)
        if col is None:
            return False
        row = self.src.execute(
            "SELECT 1 FROM pg_index WHERE indrelid = %s AND indkey[0] = %s LIMIT 1",
            (src.oid, col.attnum),
        ).fetchone()
        self.src.commit()
        return row is not None

    def create(
        self, spec: Any, src: TableInfo, cols: list[str], include_indexes: bool
    ) -> list[str]:
        from psycopg import sql

        chosen = [c for c in src.columns if c.name in cols]
        parts = []
        for c in chosen:
            r = spec.rule(c.name)
            type_ = r.cast if r and r.cast else c.type
            not_null = c.not_null and not (r and r.mask == "null")
            parts.append(
                sql.SQL("{} {}{}").format(
                    sql.Identifier(spec.target_of(c.name)),
                    sql.SQL(type_),
                    sql.SQL(" NOT NULL" if not_null else ""),
                )
            )
        if src.pk and set(src.pk) <= set(cols):
            parts.append(
                sql.SQL("PRIMARY KEY ({})").format(
                    sql.SQL(", ").join(sql.Identifier(spec.target_of(k)) for k in src.pk)
                )
            )
        notes = []
        self.tgt.execute(
            sql.SQL("CREATE TABLE {} ({})").format(self.ident(spec), sql.SQL(", ").join(parts))
        )
        if include_indexes:
            attnums = {c.attnum for c in chosen}
            # Index definitions name source columns: indexes on renamed or re-typed columns
            # aren't recreated.
            changed = {
                c.attnum
                for c in chosen
                if (r := spec.rule(c.name)) is not None
                and (r.cast or spec.target_of(c.name) != c.name)
            }
            rows = self.src.execute(
                "SELECT pg_get_indexdef(i.indexrelid), i.indkey::int2[],"
                " i.indexprs IS NOT NULL OR i.indpred IS NOT NULL"
                " FROM pg_index i WHERE i.indrelid = %s AND NOT i.indisprimary",
                (src.oid,),
            ).fetchall()
            self.src.commit()
            made = skipped = 0
            partial = bool(spec.columns) or bool(changed)
            for ddl, keys, complex_ in rows:
                if (partial and complex_) or any(
                    (k == 0 and partial) or (k and (k not in attnums or k in changed)) for k in keys
                ):
                    skipped += 1
                    continue
                ddl = re.sub(r"^CREATE (UNIQUE )?INDEX ", r"CREATE \1INDEX IF NOT EXISTS ", ddl)
                self.tgt.execute(ddl)
                made += 1
            notes.append(f"{made} index(es) created" + (f", {skipped} skipped" if skipped else ""))
        self.tgt.commit()
        return notes

    def truncate_now(self, spec: Any) -> None:  # ClickHouse only; PostgreSQL truncates in-batch
        raise NotImplementedError

    def _key_cond(self, src: TableInfo, op: str, values: list[str] | None) -> Any:
        from psycopg import sql

        if values is None or not src.key:
            return sql.SQL("")
        types = [c.type for k in src.key if (c := src.col(k)) is not None]
        return sql.SQL(" AND ({}) {} ({})").format(
            sql.SQL(", ").join(map(sql.Identifier, src.key)),
            sql.SQL(op),
            sql.SQL(", ").join(
                sql.SQL("{}::{}").format(sql.Literal(v), sql.SQL(t))
                for v, t in zip(values, types, strict=True)
            ),
        )

    def next_bound(self, spec: Any, src: TableInfo, after: list[str] | None) -> list[str] | None:
        from psycopg import sql

        assert src.key
        keys = sql.SQL(", ").join(map(sql.Identifier, src.key))
        row = self.src.execute(
            sql.SQL("SELECT {} FROM {} WHERE {}{} ORDER BY {} OFFSET {} LIMIT 1").format(
                sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(k)) for k in src.key),
                self.ident(spec),
                self._filter(spec),
                self._key_cond(src, ">", after),
                keys,
                sql.Literal(self.batch - 1),
            )
        ).fetchone()
        self.src.commit()
        return list(row) if row else None

    def select_sql(
        self,
        spec: Any,
        src: TableInfo,
        exprs: list[Any],
        after: list[str] | None,
        upper: list[str] | None,
    ) -> Any:
        from psycopg import sql

        return sql.SQL("SELECT {} FROM {} WHERE {}{}{}").format(
            sql.SQL(", ").join(exprs),
            self.ident(spec),
            self._filter(spec),
            self._key_cond(src, ">", after),
            self._key_cond(src, "<=", upper),
        )

    def rows(self, query: Any) -> Any:
        """Typed rows from the source through a server-side cursor (the caller commits)."""
        with self.src.cursor(name=f"dc_tr_{time.monotonic_ns()}") as sc:
            sc.itersize = 2000
            sc.execute(query)
            yield from sc

    def write(
        self,
        spec: Any,
        targets: list[str],
        *,
        pk: list[str] | None,
        truncate_first: bool,
        should_stop: Callable[[], bool],
        feed: Callable[[Any, Callable[[], None]], None],
    ) -> int:
        """One destination transaction: optional TRUNCATE, then `feed(copy, poll)` writes rows
        into COPY (through a staging table for upserts), then commit (and commit the source's
        read transaction, when this engine has one). Returns rows written."""
        from psycopg import sql

        ident = self.ident(spec)
        tcols = sql.SQL(", ").join(map(sql.Identifier, targets))
        # One staging table per destination table: same-named tables in two schemas must
        # not share one (KI-154).
        key = hashlib.sha256(f"{self.schema_of(spec)}.{spec.name}".encode()).hexdigest()[:16]
        stage = sql.Identifier(f"dc_stage_{key}")
        try:
            with self.tgt.cursor() as tc:
                if truncate_first:
                    tc.execute(sql.SQL("TRUNCATE {}").format(ident))
                if spec.mode == "upsert":
                    tc.execute(
                        sql.SQL(
                            "CREATE TEMP TABLE IF NOT EXISTS {} ON COMMIT DELETE ROWS AS"
                            " SELECT {} FROM {} WITH NO DATA"
                        ).format(stage, tcols, ident)
                    )
                into = stage if spec.mode == "upsert" else ident
                last_poll = time.monotonic()

                def poll() -> None:
                    nonlocal last_poll
                    if time.monotonic() - last_poll > 10:
                        last_poll = time.monotonic()
                        if should_stop():
                            raise Cancelled

                with tc.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(into, tcols)) as cout:
                    feed(cout, poll)
                n = tc.rowcount
                if spec.mode == "upsert":
                    assert pk
                    rest = [c for c in targets if c not in pk]
                    action = (
                        sql.SQL("DO UPDATE SET {}").format(
                            sql.SQL(", ").join(
                                sql.SQL("{} = EXCLUDED.{}").format(
                                    sql.Identifier(c), sql.Identifier(c)
                                )
                                for c in rest
                            )
                        )
                        if rest
                        else sql.SQL("DO NOTHING")
                    )
                    tc.execute(
                        sql.SQL("INSERT INTO {} ({}) SELECT {} FROM {} ON CONFLICT ({}) {}").format(
                            ident,
                            tcols,
                            tcols,
                            stage,
                            sql.SQL(", ").join(map(sql.Identifier, pk)),
                            action,
                        )
                    )
                    n = tc.rowcount
            self.tgt.commit()
            if self.src is not None:
                self.src.commit()
        except BaseException:
            self.tgt.rollback()
            if self.src is not None:
                self.src.rollback()
            raise
        return max(int(n), 0)

    def copy(
        self,
        spec: Any,
        src: TableInfo,
        cols: list[str],
        after: list[str] | None,
        upper: list[str] | None,
        *,
        pk: list[str] | None,
        truncate_first: bool,
        should_stop: Callable[[], bool],
        targets: list[str] | None = None,
        limits: list[int | None] | None = None,
        types: list[str] | None = None,
    ) -> int:
        """Copies the source rows with key in (after, upper] (all rows when the table has no
        key) and commits on the destination. Returns rows written. Without masks rows are
        piped COPY to COPY untouched; with masks they're read (as text, dates natively),
        masked in the worker and written with COPY."""
        from psycopg import sql

        targets = targets or cols
        if spec.masked():
            exprs = [
                sql.Identifier(c)
                if (r := spec.rule(c)) is not None and r.mask == "date_shift"
                else sql.SQL("{}::text").format(sql.Identifier(c))
                for c in cols
            ]
            query = self.select_sql(spec, src, exprs, after, upper)
            transform = _masker(self, spec, cols, limits or [])

            def feed(cout: Any, poll: Callable[[], None]) -> None:
                for row in self.rows(query):
                    cout.write_row(transform(row))
                    poll()

        else:
            query = self.select_sql(spec, src, [sql.Identifier(c) for c in cols], after, upper)

            def feed(cout: Any, poll: Callable[[], None]) -> None:
                with (
                    self.src.cursor() as sc,
                    sc.copy(sql.SQL("COPY ({}) TO STDOUT").format(query)) as cin,
                ):
                    for data in cin:
                        cout.write(data)
                        poll()

        return self.write(
            spec, targets, pk=pk, truncate_first=truncate_first, should_stop=should_stop, feed=feed
        )


def _where(where: str | None) -> Any:
    from psycopg import sql

    return sql.SQL(f"({where})") if where else sql.SQL("true")


# ---------------------------------------------------------------- ClickHouse


def chq(name: str) -> str:
    from clickhouse_connect.driver.binding import quote_identifier

    return str(quote_identifier(name))


def ch_engine_ok(engine: str) -> bool:
    return engine in CH_ENGINES_PLAIN or (
        engine.endswith("MergeTree") and not engine.startswith(("Replicated", "Shared"))
    )


class ChEngine:
    engine = target_engine = "clickhouse"
    namespace_word = "database"
    masker: Any = None

    def __init__(
        self, src: Any, tgt: Any, src_db: str, tgt_db: str, batch_size: int, timeout_s: int
    ) -> None:
        self.src, self.tgt, self.src_db, self.tgt_db = src, tgt, src_db, tgt_db
        self.batch, self.timeout_s = batch_size, timeout_s
        self.marks: dict[str, tuple[str, str, str | None]] = {}
        self.uppers: dict[str, str | None] = {}

    def _side(self, side: str) -> tuple[Any, str]:
        return (self.src, self.src_db) if side == "source" else (self.tgt, self.tgt_db)

    def _settings(self, side: str, timeout_s: int | None = None) -> dict[str, Any]:
        s: dict[str, Any] = {"max_execution_time": timeout_s or self.timeout_s}
        if side == "source":
            s["readonly"] = 2
        return s

    def table(self, side: str, spec: Any) -> str:
        db = self.src_db if side == "source" else self.tgt_db
        return f"{chq(db)}.{chq(spec.name)}"

    def inspect(self, side: str, spec: Any) -> TableInfo:
        client, db = self._side(side)
        params = {"db": db, "t": spec.name}
        rows = client.query(
            "SELECT engine, create_table_query, sorting_key, engine_full, total_rows"
            " FROM system.tables WHERE database = {db:String} AND name = {t:String}",
            parameters=params,
        ).result_rows
        if not rows:
            return TableInfo(False)
        engine, create, sorting, engine_full, total = rows[0]
        info = TableInfo(
            True,
            f"{engine} table",
            ch_engine_ok(engine),
            ch_create=create,
            ch_engine_full=engine_full,
        )
        info.estimate = int(total) if total is not None else None
        cols = client.query(
            "SELECT name, type, default_kind, is_in_sorting_key OR is_in_partition_key"
            " OR is_in_primary_key OR is_in_sampling_key FROM system.columns"
            " WHERE database = {db:String} AND table = {t:String} ORDER BY position",
            parameters=params,
        ).result_rows
        info.columns = [
            Col(n, t, writable=kind not in ("MATERIALIZED", "ALIAS", "EPHEMERAL"), in_key=bool(k))
            for n, t, kind, k in cols
        ]
        names = {c.name for c in info.columns}
        parts = [p.strip().strip("`") for p in sorting.split(",")] if sorting else []
        if parts and all(p in names for p in parts):
            info.key = parts
        return info

    def list_tables(self, schemas: list[str] | None) -> list[tuple[str | None, str]]:
        rows = self.src.query(
            "SELECT name, engine FROM system.tables WHERE database = {db:String}"
            " AND NOT is_temporary"
            " ORDER BY name LIMIT 2001",
            parameters={"db": self.src_db},
        ).result_rows
        return [(None, n) for n, e in rows if ch_engine_ok(e)]

    def namespace_exists(self, spec: Any) -> bool:
        return bool(
            self.tgt.query(
                "SELECT 1 FROM system.databases WHERE name = {db:String}",
                parameters={"db": self.tgt_db},
            ).result_rows
        )

    @staticmethod
    def dest_type(spec: Any, col: Col) -> str | None:
        r = spec.rule(col.name)
        return r.cast if r is not None and r.cast else col.type

    @staticmethod
    def map_type(t: str) -> str | None:
        return t

    def bad_types(self, types: list[str]) -> list[str]:
        """Type names the destination doesn't accept."""
        from clickhouse_connect.driver.exceptions import ClickHouseError

        out = []
        for t in sorted(set(types)):
            try:
                self.tgt.query(
                    "SELECT toTypeName(defaultValueOfTypeName({t:String}))", parameters={"t": t}
                )
            except ClickHouseError:
                out.append(t)
        return out

    @staticmethod
    def _rebuilt(spec: Any) -> bool:
        """Created from the column list (not the source's definition): a column subset, or a
        rename, type or NULL mask that changes the definition."""
        return bool(spec.columns) or any(
            r.cast or r.target not in (None, r.column) or r.mask == "null" for r in spec.rules
        )

    def create_issues(
        self, spec: Any, src: TableInfo, cols: list[str]
    ) -> tuple[list[str], list[str]]:
        issues = []
        if spec.columns:
            needed = [c.name for c in src.columns if c.in_key and c.name not in cols]
            if needed:
                issues.append(
                    f"Columns in the table's keys must be copied to create it: {', '.join(needed)}."
                )
        casts = [r.cast for r in spec.rules if r.cast]
        issues += [f"Type {t} doesn't exist on the destination." for t in self.bad_types(casts)]
        if self._rebuilt(spec):
            warnings = [
                "Created from the copied columns with the source's engine, keys and settings;"
                " MATERIALIZED/ALIAS columns and column codecs aren't recreated."
            ]
        else:
            warnings = ["Created with the source's table definition (engine, keys, TTL, settings)."]
        return issues, warnings

    def has_rows(self, spec: Any) -> bool:
        return bool(
            self.tgt.query(f"SELECT 1 FROM {self.table('target', spec)} LIMIT 1").result_rows  # noqa: S608 (quoted names)
        )

    def _filter(self, spec: Any, bounded: bool = True) -> tuple[str, dict[str, str]]:
        """The row filter plus, for incremental tables, the watermark range (as parameters)."""
        parts, params = [_chwhere(spec.where)], {}
        mark = self.marks.get(spec.label())
        if mark is not None:
            col, type_, lower = mark
            if lower is not None:
                parts.append(f"{chq(col)} > CAST({{wm_lo:String}} AS {type_})")
                params["wm_lo"] = lower
            upper = self.uppers.get(spec.label())
            if bounded and upper is not None:
                parts.append(f"{chq(col)} <= CAST({{wm_hi:String}} AS {type_})")
                params["wm_hi"] = upper
        return " AND ".join(parts), params

    def count(self, side: str, spec: Any, where: str | None, timeout_s: int) -> int | None:
        from clickhouse_connect.driver.exceptions import ClickHouseError

        client, _ = self._side(side)
        cond, params = self._filter(spec) if side == "source" else (_chwhere(where), {})
        try:
            return int(
                client.command(
                    f"SELECT count() FROM {self.table(side, spec)} WHERE {cond}",  # noqa: S608 (quoted names, checked filter)
                    parameters=params,
                    settings=self._settings(side, timeout_s),
                )
            )
        except ClickHouseError as exc:
            if "TIMEOUT_EXCEEDED" in str(exc) or "Code: 159" in str(exc):
                return None
            raise

    def max_mark(self, spec: Any) -> str | None:
        col = self.marks[spec.label()][0]
        cond, params = self._filter(spec, bounded=False)
        rows = self.src.query(
            f"SELECT toString(max({chq(col)})), count()"  # noqa: S608 (quoted names, checked filter)
            f" FROM {self.table('source', spec)} WHERE {cond}",
            parameters=params,
            settings=self._settings("source"),
        ).result_rows
        return str(rows[0][0]) if rows and rows[0][1] else None

    def value_ok(self, type_: str, value: str) -> bool:
        from clickhouse_connect.driver.exceptions import ClickHouseError

        try:
            self.src.query(
                f"SELECT CAST({{v:String}} AS {type_})",
                parameters={"v": value},
                settings=self._settings("source"),
            )
            return True
        except ClickHouseError:
            return False

    @staticmethod
    def indexed(spec: Any, src: TableInfo, column: str) -> bool:
        return bool(src.key) and src.key[0] == column  # type: ignore[index]

    def create(
        self, spec: Any, src: TableInfo, cols: list[str], include_indexes: bool
    ) -> list[str]:
        target = self.table("target", spec)
        if self._rebuilt(spec):
            parts = []
            for c in src.columns:
                if c.name not in cols:
                    continue
                r = spec.rule(c.name)
                type_ = r.cast if r and r.cast else c.type
                if r and r.mask == "null" and not type_.startswith("Nullable("):
                    type_ = f"Nullable({type_})"
                parts.append(f"{chq(spec.target_of(c.name))} {type_}")
            ddl = f"CREATE TABLE {target} ({', '.join(parts)}) ENGINE = {src.ch_engine_full}"
        else:
            create = src.ch_create or ""
            rest = None
            for a in (self.src_db, chq(self.src_db)):
                for b in (spec.name, chq(spec.name)):
                    prefix = f"CREATE TABLE {a}.{b}"
                    if create.startswith(prefix):
                        rest = create[len(prefix) :]
            if rest is None:
                raise ProbeError(f"{spec.label()}: couldn't read the source table's definition.")
            rest = re.sub(r"^\s*UUID\s+'[^']*'", "", rest)
            ddl = f"CREATE TABLE {target}{rest}"
        self.tgt.command(ddl, settings={"max_execution_time": self.timeout_s})
        return []

    def truncate_now(self, spec: Any) -> None:
        self.tgt.command(f"TRUNCATE TABLE {self.table('target', spec)}")

    def _key_cond(
        self, src: TableInfo, op: str, values: list[str] | None, prefix: str
    ) -> tuple[str, dict[str, str]]:
        if values is None or not src.key:
            return "", {}
        types = [c.type for k in src.key if (c := src.col(k)) is not None]
        params = {f"{prefix}{i}": v for i, v in enumerate(values)}
        lits = ", ".join(f"CAST({{{prefix}{i}:String}} AS {t})" for i, t in enumerate(types))
        keys = ", ".join(chq(k) for k in src.key)
        return f" AND ({keys}) {op} ({lits})", params

    def next_bound(self, spec: Any, src: TableInfo, after: list[str] | None) -> list[str] | None:
        assert src.key
        cond, params = self._key_cond(src, ">", after, "a")
        filt, fparams = self._filter(spec)
        keys = ", ".join(chq(k) for k in src.key)
        rows = self.src.query(
            f"SELECT {', '.join(f'toString({chq(k)})' for k in src.key)}"  # noqa: S608 (quoted names, checked filter)
            f" FROM {self.table('source', spec)} WHERE {filt}{cond}"
            f" ORDER BY {keys} LIMIT 1 OFFSET {self.batch - 1}",
            parameters={**params, **fparams},
            settings=self._settings("source"),
        ).result_rows
        return [str(v) for v in rows[0]] if rows else None

    def select_sql(
        self,
        spec: Any,
        src: TableInfo,
        exprs: list[str],
        after: list[str] | None,
        upper: list[str] | None,
    ) -> tuple[str, dict[str, str]]:
        c1, p1 = self._key_cond(src, ">", after, "a")
        c2, p2 = self._key_cond(src, "<=", upper, "u")
        filt, fp = self._filter(spec)
        query = f"SELECT {', '.join(exprs)} FROM {self.table('source', spec)} WHERE {filt}{c1}{c2}"  # noqa: S608 (quoted names, checked filter)
        return query, {**p1, **p2, **fp}

    def source_rows(self, query: str, params: dict[str, str], keyed: bool) -> Any:
        """Typed rows: one result for a key range, a stream for a keyless table."""
        if keyed:
            yield from self.src.query(
                query, parameters=params, settings=self._settings("source")
            ).result_rows
            return
        with self.src.query_rows_stream(
            query, parameters=params, settings=self._settings("source")
        ) as stream:
            yield from stream

    def insert_rows(
        self, spec: Any, targets: list[str], rows: Any, should_stop: Callable[[], bool]
    ) -> int:
        """Typed inserts in batch-size chunks; checks for cancellation between chunks."""
        settings = {"max_execution_time": self.timeout_s}
        total, last = 0, time.monotonic()
        buf: list[Any] = []

        def flush() -> int:
            if not buf:
                return 0
            summary = self.tgt.insert(
                spec.name, buf, column_names=targets, database=self.tgt_db, settings=settings
            )
            return int(summary.written_rows)

        for row in rows:
            buf.append(row)
            if len(buf) >= self.batch:
                total += flush()
                buf = []
                if time.monotonic() - last > 10:
                    last = time.monotonic()
                    if should_stop():
                        raise Cancelled
        return total + flush()

    def copy(
        self,
        spec: Any,
        src: TableInfo,
        cols: list[str],
        after: list[str] | None,
        upper: list[str] | None,
        *,
        pk: list[str] | None,
        truncate_first: bool,
        should_stop: Callable[[], bool],
        targets: list[str] | None = None,
        limits: list[int | None] | None = None,
        types: list[str] | None = None,
    ) -> int:
        targets = targets or cols
        masked = spec.masked()
        if masked:
            query, params = self.select_sql(spec, src, [chq(c) for c in cols], after, upper)
            transform = _masker(self, spec, cols, limits or [])
            rows = (transform(r) for r in self.source_rows(query, params, bool(src.key)))
            return self.insert_rows(spec, targets, rows, should_stop)
        # Native blocks carry column names: alias renamed columns to their destination names.
        exprs = [
            chq(c) if c == t else f"{chq(c)} AS {chq(t)}"
            for c, t in zip(cols, targets, strict=True)
        ]
        query, params = self.select_sql(spec, src, exprs, after, upper)
        target = self.table("target", spec)
        settings = {"max_execution_time": self.timeout_s}
        if src.key:
            data = self.src.raw_query(
                query, parameters=params, settings=self._settings("source"), fmt="Native"
            )
            if not data:
                return 0
            summary = self.tgt.raw_insert(
                target, targets, insert_block=data, settings=settings, fmt="Native"
            )
            return int(summary.written_rows)
        # No key: one streamed INSERT.
        stream = self.src.raw_stream(
            query, parameters=params, settings=self._settings("source"), fmt="Native"
        )

        def chunks() -> Any:
            last = time.monotonic()
            with stream:
                for chunk in stream:
                    yield chunk
                    if time.monotonic() - last > 10:
                        last = time.monotonic()
                        if should_stop():
                            raise Cancelled

        summary = self.tgt.raw_insert(
            target, targets, insert_block=chunks(), settings=settings, fmt="Native"
        )
        return int(summary.written_rows)


def _chwhere(where: str | None) -> str:
    return f"({where})" if where else "1"


# ---------------------------------------------------------------- between engines


class CrossEngine:
    """PostgreSQL ↔ ClickHouse (Phase 9c, D-080): the source engine reads, the destination
    engine writes, and every column goes through the fixed type mapping in
    `app/adapters/type_map.py` (or the type given for it). Rows are read typed (text where
    the destination column is text), masked, and written typed."""

    masker: Any = None

    def __init__(self, s: Any, t: Any) -> None:
        self.s, self.t = s, t
        self.engine, self.target_engine = s.engine, t.engine
        self.namespace_word = t.namespace_word
        self.batch, self.timeout_s = s.batch, s.timeout_s

    @property
    def marks(self) -> dict[str, tuple[str, str, str | None]]:
        return self.s.marks  # type: ignore[no-any-return]

    @property
    def uppers(self) -> dict[str, str | None]:
        return self.s.uppers  # type: ignore[no-any-return]

    def inspect(self, side: str, spec: Any) -> TableInfo:
        info: TableInfo = (
            self.s.inspect("source", spec) if side == "source" else self.t.inspect("target", spec)
        )
        return info

    def list_tables(self, schemas: list[str] | None) -> list[tuple[str | None, str]]:
        return self.s.list_tables(schemas)  # type: ignore[no-any-return]

    def namespace_exists(self, spec: Any) -> bool:
        return bool(self.t.namespace_exists(spec))

    def has_rows(self, spec: Any) -> bool:
        return bool(self.t.has_rows(spec))

    def count(self, side: str, spec: Any, where: str | None, timeout_s: int) -> int | None:
        return (self.s if side == "source" else self.t).count(side, spec, where, timeout_s)  # type: ignore[no-any-return]

    def next_bound(self, spec: Any, src: TableInfo, after: list[str] | None) -> list[str] | None:
        return self.s.next_bound(spec, src, after)  # type: ignore[no-any-return]

    def max_mark(self, spec: Any) -> str | None:
        return self.s.max_mark(spec)  # type: ignore[no-any-return]

    def value_ok(self, type_: str, value: str) -> bool:
        return bool(self.s.value_ok(type_, value))

    def indexed(self, spec: Any, src: TableInfo, column: str) -> bool:
        return bool(self.s.indexed(spec, src, column))

    def truncate_now(self, spec: Any) -> None:
        self.t.truncate_now(spec)

    def map_type(self, t: str) -> str | None:
        from app.adapters.type_map import ch_to_pg, pg_to_ch

        return pg_to_ch(t)[0] if self.engine == "postgresql" else ch_to_pg(t)[0]

    def dest_type(self, spec: Any, col: Col) -> str | None:
        r = spec.rule(col.name)
        return r.cast if r is not None and r.cast else self.map_type(col.type)

    def _nullable(self, spec: Any, col: Col) -> bool:
        """Whether the created destination column accepts NULL."""
        from app.adapters.type_map import ch_unwrap

        r = spec.rule(col.name)
        if r is not None and r.mask == "null":
            return True
        return not col.not_null if self.engine == "postgresql" else ch_unwrap(col.type)[1]

    def create_issues(
        self, spec: Any, src: TableInfo, cols: list[str]
    ) -> tuple[list[str], list[str]]:
        from app.adapters.type_map import ch_to_pg, pg_to_ch

        issues, notes, casts = [], [], []
        hint = "String" if self.target_engine == "clickhouse" else "text"
        for c in src.columns:
            if c.name not in cols:
                continue
            r = spec.rule(c.name)
            if r is not None and r.cast:
                casts.append(r.cast)
                continue
            if self.engine == "postgresql":
                mapped, extra = pg_to_ch(c.type)
            else:
                mapped, _, extra = ch_to_pg(c.type)
            if mapped is None:
                issues.append(
                    f"{c.name}: {c.type} has no {ENGINE_NAMES[self.target_engine]} equivalent."
                    f" Give it a destination type (for example {hint})."
                )
            notes += [n for n in extra if n not in notes]
        bad = (
            self.t.missing_types(casts)
            if self.target_engine == "postgresql"
            else self.t.bad_types(casts)
        )
        issues += [f"Type {t} doesn't exist on the destination." for t in bad]
        if self.target_engine == "clickhouse":
            key = src.pk if src.pk and set(src.pk) <= set(cols) else None
            notes.append(
                f"Created as a MergeTree table ordered by"
                f" {', '.join(spec.target_of(k) for k in key)}."
                if key
                else "Created as a MergeTree table with no sorting key (ORDER BY tuple())."
            )
        else:
            notes.append(
                "Created with columns, types and NOT NULL only: ClickHouse keys aren't"
                " unique, so no primary key."
            )
        return issues, notes

    def create(
        self, spec: Any, src: TableInfo, cols: list[str], include_indexes: bool
    ) -> list[str]:
        chosen = [c for c in src.columns if c.name in cols]
        if self.target_engine == "clickhouse":
            parts = []
            for c in chosen:
                type_ = self.dest_type(spec, c) or "String"
                if self._nullable(spec, c) and not type_.startswith("Nullable("):
                    type_ = f"Nullable({type_})"
                parts.append(f"{chq(spec.target_of(c.name))} {type_}")
            key = (
                [chq(spec.target_of(k)) for k in src.pk]
                if src.pk and set(src.pk) <= set(cols)
                else []
            )
            # One column without parentheses: ClickHouse keeps "(id)" verbatim as the sorting key.
            order = (key[0] if len(key) == 1 else f"({', '.join(key)})") if key else "tuple()"
            self.t.tgt.command(
                f"CREATE TABLE {self.t.table('target', spec)} ({', '.join(parts)})"
                f" ENGINE = MergeTree ORDER BY {order}",
                settings={"max_execution_time": self.timeout_s},
            )
            return [f"Created as MergeTree ORDER BY {order}"]
        from psycopg import sql

        defs = [
            sql.SQL("{} {}{}").format(
                sql.Identifier(spec.target_of(c.name)),
                sql.SQL(self.dest_type(spec, c) or "text"),
                sql.SQL("" if self._nullable(spec, c) else " NOT NULL"),
            )
            for c in chosen
        ]
        self.t.tgt.execute(
            sql.SQL("CREATE TABLE {} ({})").format(self.t.ident(spec), sql.SQL(", ").join(defs))
        )
        self.t.tgt.commit()
        return ["Created without a primary key"]

    def copy(
        self,
        spec: Any,
        src: TableInfo,
        cols: list[str],
        after: list[str] | None,
        upper: list[str] | None,
        *,
        pk: list[str] | None,
        truncate_first: bool,
        should_stop: Callable[[], bool],
        targets: list[str] | None = None,
        limits: list[int | None] | None = None,
        types: list[str] | None = None,
    ) -> int:
        from app.adapters.masking import type_kind

        targets = targets or cols
        types = types or [""] * len(cols)
        as_text = [
            type_kind(self.target_engine, t) == "text"
            and type_kind(self.engine, c.type if (c := src.col(n)) else "") != "text"
            for n, t in zip(cols, types, strict=True)
        ]
        transform = _masker(self, spec, cols, limits or [])
        if self.engine == "postgresql":
            from psycopg import sql

            exprs = [
                sql.SQL("{}::text").format(sql.Identifier(c)) if txt else sql.Identifier(c)
                for c, txt in zip(cols, as_text, strict=True)
            ]
            rows = self.s.rows(self.s.select_sql(spec, src, exprs, after, upper))
        else:
            ch_exprs = [
                f"toString({chq(c)})" if txt else chq(c)
                for c, txt in zip(cols, as_text, strict=True)
            ]
            query, params = self.s.select_sql(spec, src, ch_exprs, after, upper)
            rows = self.s.source_rows(query, params, bool(src.key))
        try:
            if self.target_engine == "postgresql":

                def feed(cout: Any, poll: Callable[[], None]) -> None:
                    for row in rows:
                        cout.write_row(transform(row))
                        poll()

                n = int(
                    self.t.write(
                        spec,
                        targets,
                        pk=pk,
                        truncate_first=truncate_first,
                        should_stop=should_stop,
                        feed=feed,
                    )
                )
            else:
                n = int(
                    self.t.insert_rows(spec, targets, (transform(r) for r in rows), should_stop)
                )
            if self.engine == "postgresql":
                self.s.src.commit()
        except BaseException:
            if self.engine == "postgresql":
                self.s.src.rollback()
            raise
        return n
