"""Column masking for transfers (Phase 9b, D-078).

Masks run in the worker on the rows read from the source, before anything is written to
the destination. The hash-based masks are keyed with a key derived from DATACORE_DATA_KEY
(purpose "transfer-mask") that never leaves the worker, so the same input gives the same
output in every transfer (joins between masked tables still work) without the output
being reversible by anyone who doesn't hold the key.

- null: the value becomes NULL.
- fixed: every non-NULL value becomes the given text.
- hash: hex HMAC-SHA256 (32 characters, cut to the column's length).
- email: `<12 hex>@example.invalid`.
- partial: keeps the first/last N characters, replaces the rest with `*`.
- date_shift: moves a date or timestamp by up to ±N days, the same amount for the same value.

NULL stays NULL for every mask."""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import date, datetime, timedelta
from typing import Any

TEXT_MASKS = frozenset({"fixed", "hash", "email", "partial"})

# (pattern on the lower-cased column name, kind, suggested mask)
_SENSITIVE: tuple[tuple[str, str, str], ...] = (
    (r"(^|_)(password|passwd|pwd|secret|token|api_?key|otp|pin)($|_)", "secret", "null"),
    (r"e_?mail", "email", "email"),
    (r"(^|_)(phone|mobile|msisdn|cell|tel|telephone|whatsapp)($|_)", "phone", "partial"),
    (
        r"(^|_)(first|last|middle|full|given|family|sur)_?name($|_)|^name$|(^|_)surname($|_)",
        "name",
        "hash",
    ),
    (
        r"(^|_)(ssn|aadhaar|aadhar|pan|passport|national_id|tax_id|gstin|voter_id)($|_)",
        "government id",
        "hash",
    ),
    (r"(^|_)(dob|birth_?date|date_of_birth|birthday)($|_)", "date of birth", "date_shift"),
    (
        r"(^|_)(address|street|addr|city|zip|zipcode|postcode|postal_code|pincode)($|_|\d)",
        "address",
        "hash",
    ),
    (
        r"(^|_)(card|card_number|cc_number|iban|account_number|acct_no|ifsc|upi)($|_)",
        "financial",
        "hash",
    ),
    (r"(^|_)(ip|ip_address|ipv4|ipv6|remote_addr)($|_)", "IP address", "hash"),
    (r"(^|_)(lat|lng|lon|latitude|longitude|geo|location)($|_)", "location", "null"),
)


def sensitive(column: str) -> tuple[str, str] | None:
    """(kind, suggested mask) when the column's name looks like personal or secret data."""
    name = column.lower()
    for pattern, kind, mask in _SENSITIVE:
        if re.search(pattern, name):
            return kind, mask
    return None


def type_kind(engine: str, type_: str) -> str:
    """text | date | other, for which masks a column can take."""
    t = type_.strip()
    if engine == "clickhouse":
        while True:
            m = re.fullmatch(r"(Nullable|LowCardinality)\((.*)\)", t)
            if not m:
                break
            t = m.group(2)
        if t == "String" or t.startswith("FixedString("):
            return "text"
        if t in ("Date", "Date32") or t.startswith(("DateTime", "DateTime64")):
            return "date"
        return "other"
    t = t.lower()
    if t in ("text", "citext", "name") or t.startswith(
        ("character varying", "varchar", "character", "char")
    ):
        return "text"
    if t == "date" or t.startswith("timestamp"):
        return "date"
    return "other"


def max_length(engine: str, type_: str) -> int | None:
    m = (
        re.search(r"FixedString\((\d+)\)", type_)
        if engine == "clickhouse"
        else re.fullmatch(
            r"(?:character varying|varchar|character|char)\((\d+)\)", type_.strip().lower()
        )
    )
    return int(m.group(1)) if m else None


def nullable(engine: str, type_: str) -> bool:
    return (
        engine != "clickhouse"
        or type_.startswith("Nullable(")
        or type_.startswith("LowCardinality(Nullable(")
    )


class Masker:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def _mac(self, value: str) -> str:
        return hmac.new(self._key, value.encode(), hashlib.sha256).hexdigest()

    def apply(self, rule: Any, value: Any, limit: int | None) -> Any:
        mask = rule.mask
        if value is None or mask == "none":
            return value
        if mask == "null":
            return None
        if mask == "date_shift":
            if not isinstance(value, (date, datetime)):
                return value
            span = rule.shift_days
            offset = int(self._mac(f"date:{value.isoformat()}")[:8], 16) % (2 * span + 1) - span
            try:
                return value + timedelta(days=offset)
            except OverflowError:
                return value
        text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
        if mask == "fixed":
            out = rule.value or ""
        elif mask == "hash":
            out = self._mac(f"hash:{text}")[:32]
        elif mask == "email":
            out = f"{self._mac(f'email:{text.lower()}')[:12]}@example.invalid"
        else:  # partial
            a, b = rule.keep_start, rule.keep_end
            out = (
                text[:a] + "*" * (len(text) - a - b) + (text[-b:] if b else "")
                if len(text) > a + b
                else "*" * len(text)
            )
        return out[:limit] if limit else out
