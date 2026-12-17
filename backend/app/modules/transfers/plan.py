"""Transfer plans (Phase 9a, D-075).

A plan names the source and destination endpoints, what to copy and how to handle rows
already at the destination. Its canonical JSON has a SHA-256 checksum, stored with the
transfer so a Phase 13 approval can be bound to the exact plan. A preview returns a token
bound to the actor and that checksum (10 minutes); starting a transfer needs it, plus the
typed phrase when any table is replaced.

Phase 9c: `all_tables` asks the preview to list the source's tables; the preview returns the
plan with that exact list, and only that plan can be started. A table's `watermark` makes it
incremental: each run records the highest value it copied, and a re-run (`since`, linked by
`previous_transfer_id`) copies only rows above it."""

import hashlib
import hmac
import json
import re
import time
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.crypto import keyed_hash

TTL_SECONDS = 600
MAX_TABLES = 200
Mode = Literal["empty_only", "append", "upsert", "replace"]


def _name(v: str) -> str:
    if not v or len(v) > 128 or "\x00" in v:
        raise ValueError("names are 1-128 characters")
    return v


MaskKind = Literal["none", "null", "fixed", "hash", "email", "partial", "date_shift"]
# A type name for created destination columns: letters, digits, spaces, commas and
# parentheses only (no quotes or operators), checked again against the destination.
_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_ ,()]{0,63}$")


class ColumnRule(BaseModel):
    """What happens to one source column (Phase 9b): renamed, re-typed (for created
    tables) and/or masked."""

    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1, max_length=128)
    target: str | None = Field(default=None, max_length=128)
    mask: MaskKind = "none"
    value: str | None = Field(default=None, max_length=1000)
    keep_start: int = Field(default=0, ge=0, le=64)
    keep_end: int = Field(default=0, ge=0, le=64)
    shift_days: int = Field(default=30, ge=1, le=3650)
    cast: str | None = Field(default=None, max_length=64)

    @field_validator("column", "target")
    @classmethod
    def _names(cls, v: str | None) -> str | None:
        return None if v is None or v == "" else _name(v)

    @field_validator("cast")
    @classmethod
    def _cast(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        if not _TYPE.fullmatch(v):
            raise ValueError("types use letters, digits, spaces, commas and parentheses only")
        return v

    @model_validator(mode="after")
    def _value(self) -> "ColumnRule":
        if self.mask == "fixed" and self.value is None:
            raise ValueError("a fixed mask needs a value")
        if self.mask != "fixed":
            self.value = None
        return self

    def meaningful(self) -> bool:
        return (
            self.mask != "none" or self.target not in (None, self.column) or self.cast is not None
        )


class TableSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_name: str | None = Field(default=None, max_length=128)  # PostgreSQL only
    name: str = Field(min_length=1, max_length=128)
    columns: list[str] | None = Field(default=None, min_length=1, max_length=1600)
    where: str | None = Field(default=None, max_length=4000)
    mode: Mode = "empty_only"
    rules: list[ColumnRule] = Field(default_factory=list, max_length=1600)
    watermark: str | None = Field(default=None, max_length=128)
    since: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _rules(self) -> "TableSpec":
        if self.watermark is not None:
            _name(self.watermark)
        if self.since is not None and self.watermark is None:
            raise ValueError("a starting value needs a watermark column")
        cols = [r.column for r in self.rules]
        if len(set(cols)) != len(cols):
            raise ValueError("a column has two rules")
        if self.columns is not None:
            extra = [c for c in cols if c not in self.columns]
            if extra:
                raise ValueError(f"rules for columns that aren't copied: {', '.join(extra)}")
        return self

    def rule(self, column: str) -> ColumnRule | None:
        return next((r for r in self.rules if r.column == column), None)

    def target_of(self, column: str) -> str:
        r = self.rule(column)
        return r.target if r is not None and r.target else column

    def masked(self) -> bool:
        return any(r.mask != "none" for r in self.rules)

    @field_validator("name", "schema_name")
    @classmethod
    def _names(cls, v: str | None) -> str | None:
        return None if v is None else _name(v)

    @field_validator("columns")
    @classmethod
    def _columns(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        for c in v:
            _name(c)
        if len(set(v)) != len(v):
            raise ValueError("columns are listed twice")
        return v

    @field_validator("watermark", "since")
    @classmethod
    def _blank(cls, v: str | None) -> str | None:
        return None if v is None or v.strip() == "" else v

    @field_validator("where")
    @classmethod
    def _where(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None

    def label(self) -> str:
        return f"{self.schema_name}.{self.name}" if self.schema_name else self.name


class TransferPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_endpoint_id: UUID
    target_endpoint_id: UUID
    source_database: str | None = Field(default=None, min_length=1, max_length=128)
    target_database: str | None = Field(default=None, min_length=1, max_length=128)
    content: Literal["schema", "data", "both"] = "both"
    include_indexes: bool = True
    batch_size: int = Field(default=10000, ge=100, le=100000)
    tables: list[TableSpec] = Field(default_factory=list, max_length=MAX_TABLES)
    # Whole database: the preview lists the tables (in these schemas, PostgreSQL) with this mode.
    all_tables: bool = False
    schemas: list[str] | None = Field(default=None, min_length=1, max_length=50)
    all_mode: Mode = "empty_only"
    # Destination schema when the source has none (ClickHouse → PostgreSQL).
    target_schema: str | None = Field(default=None, max_length=128)
    previous_transfer_id: UUID | None = None

    @model_validator(mode="after")
    def _unique(self) -> "TransferPlan":
        if self.all_tables and self.tables:
            raise ValueError("list no tables when copying all of them")
        if not self.all_tables and not self.tables:
            raise ValueError("choose at least one table")
        if self.schemas is not None:
            if not self.all_tables:
                raise ValueError("schemas only apply when copying all tables")
            for n in self.schemas:
                _name(n)
        if self.target_schema is not None:
            _name(self.target_schema)
        seen = {(t.schema_name, t.name) for t in self.tables}
        if len(seen) != len(self.tables):
            raise ValueError("a table is listed twice")
        return self

    def normalized(
        self,
        engine: str,
        source_db: str | None,
        target_db: str | None,
        target_engine: str | None = None,
    ) -> "TransferPlan":
        """Engine defaults filled in (PostgreSQL schema `public`; ClickHouse has none) and the
        endpoint's default databases resolved, so the checksum covers what really runs."""
        tables = [
            t.model_copy(
                update={
                    "schema_name": (t.schema_name or "public") if engine == "postgresql" else None,
                    "mode": "empty_only" if self.content == "schema" else t.mode,
                    "where": None if self.content == "schema" else t.where,
                    "watermark": None if self.content == "schema" else t.watermark,
                    "since": None if self.content == "schema" else t.since,
                    "rules": [
                        r
                        for r in (
                            x
                            if self.content != "schema"
                            else x.model_copy(update={"mask": "none", "value": None})
                            for x in t.rules
                        )
                        if r.meaningful()
                    ],
                }
            )
            for t in self.tables
        ]
        target_engine = target_engine or engine
        target_schema = (
            (self.target_schema or "public")
            if engine == "clickhouse" and target_engine == "postgresql"
            else None
        )
        return self.model_copy(
            update={
                "tables": tables,
                "source_database": source_db,
                "target_database": target_db,
                "target_schema": target_schema,
                "all_mode": "empty_only" if self.content == "schema" else self.all_mode,
            }
        )

    def canonical(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def sha256(self) -> str:
        raw = json.dumps(self.canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    def replaces(self) -> bool:
        return self.content != "schema" and any(t.mode == "replace" for t in self.tables)


def phrase(plan: TransferPlan, target_environment: str) -> str | None:
    """What the person types to start a transfer that empties destination tables."""
    return f"REPLACE in {target_environment}" if plan.replaces() else None


def issue(secret: str, actor_id: UUID, sha: str) -> str:
    exp = int(time.time()) + TTL_SECONDS
    return f"{exp}.{keyed_hash(secret, 'transfer-plan', f'{actor_id}|{sha}|{exp}')}"


def valid(secret: str, token: str, actor_id: UUID, sha: str) -> bool:
    exp_s, _, mac = token.partition(".")
    if not exp_s.isdigit() or int(exp_s) < time.time():
        return False
    want = keyed_hash(secret, "transfer-plan", f"{actor_id}|{sha}|{exp_s}")
    return hmac.compare_digest(want, mac)
