from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from decimal import Decimal
from typing import Any

from xian_runtime_types.collections import ContractingFrozenSet, ContractingSet
from xian_runtime_types.decimal import ContractingDecimal, canonical_fixed
from xian_runtime_types.encoding import Encoder
from xian_runtime_types.time import Datetime, Timedelta

# Decimal arguments cross JSON as text. Integers are also accepted for whole amounts.
AMOUNT_SCHEMA = {"type": ["string", "integer"]}
# Larger integers lose precision in JavaScript clients and cross as {"__big_int__": text}.
MAX_SAFE_JSON_INTEGER = (1 << 53) - 1
# Characters of contract source and of one state value in a result. The network allows
# 128 KiB for each. No number is cut: the longest one has 8192 digits.
SOURCE_LIMIT = 40_000
VALUE_LIMIT = 10_000


def _parse_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        parsed = int(value)
    except (OverflowError, TypeError, ValueError) as ex:
        raise ValueError(f"{field} must be an integer") from ex
    if not isinstance(value, str) and value != parsed:
        raise ValueError(f"{field} must be an integer")
    return parsed


def positive_int(value: Any, *, field: str) -> int:
    parsed = _parse_int(value, field=field)
    if parsed <= 0:
        raise ValueError(f"{field} must be positive")
    return parsed


def non_negative_int(value: Any, *, field: str) -> int:
    parsed = _parse_int(value, field=field)
    if parsed < 0:
        raise ValueError(f"{field} must be zero or greater")
    return parsed


def exact_amount(value: Any, *, field: str, positive: bool = False) -> Decimal:
    try:
        amount = Decimal(canonical_fixed(value))
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise ValueError(f"{field} must be an exact decimal string or integer: {exc}") from exc
    if positive and amount <= 0:
        raise ValueError(f"{field} must be positive")
    return amount


def recipient_account(value: str) -> str:
    """The account that receives tokens. Token contracts accept any text, so a
    registered name or a cut address would pay an account that nobody controls.
    """
    account = value.strip()
    if re.fullmatch(r"[0-9a-f]{64}|con_[a-z0-9_]+", account):
        return account
    raise ValueError(
        f"Recipient {account!r} is not an account: use the 64 lowercase hex characters of an "
        "address, or a con_ contract. For a registered name, first simulate "
        "con_nameservice.resolve(name) and confirm the address with the user"
    )


def limited_text(
    text: str, offset: int, limit: int, read_on: str = "Read on with offset={end}."
) -> tuple[str, str | None]:
    """The part of a text that starts at offset, and a note unless that is all of it."""
    part = text[offset : offset + limit]
    if part == text:
        return text, None
    end = offset + len(part)
    note = f"Characters {offset} to {end} of {len(text)}."
    return part, f"{note} {read_on.format(end=end)}" if end < len(text) else note


def result_json(value: Any) -> str:
    """Measure and send state values using the same JSON representation."""
    return json.dumps(value, ensure_ascii=False)


def limited_value(value: Any, offset: int = 0, **read_on: str) -> tuple[Any, str | None]:
    """A state value within the limit. Lists and dictionaries lose whole entries, so
    every number stays complete and the result stays valid JSON.
    """
    if isinstance(value, str):
        return limited_text(value, offset, VALUE_LIMIT, **read_on)
    size = len(result_json(value))
    if size <= VALUE_LIMIT:
        return value, None
    shown = _entries_that_fit(value)
    note = f"{len(shown)} of {len(value)} entries. The whole value has {size} characters"
    return shown, f"{note}, a result shows at most {VALUE_LIMIT}."


def _entries_that_fit(value: list | dict) -> list | dict:
    # Each singleton counts two brackets, the same cost as the ", " between entries.
    room = VALUE_LIMIT
    if isinstance(value, dict):
        shown = {}
        for key, item in value.items():
            size = len(result_json({key: item}))
            if size <= room:
                shown[key] = item
                room -= size
        return shown
    # A list keeps its beginning, so that every shown entry keeps its index.
    for count, item in enumerate(value):
        room -= len(result_json([item]))
        if room < 0:
            return value[:count]
    return value


def limited_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """State entries, each with its value within the limit."""
    limited = []
    for row in rows:
        value, note = limited_value(
            row["value"], read_on="get_state returns the current value in parts."
        )
        limited.append(with_note({**row, "value": value}, note))
    return limited


def with_note(result: dict[str, Any], note: str | None) -> dict[str, Any]:
    return {**result, "truncated": note} if note else result


def include_raw_payloads() -> bool:
    value = os.environ.get("XIAN_INCLUDE_RAW", "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def normalize_for_transport(
    value: Any,
    *,
    include_raw: bool | None = None,
) -> Any:
    """Convert tool results into plain JSON data; unknown types raise TypeError."""
    if include_raw is None:
        include_raw = include_raw_payloads()
    return _encode(value, include_raw)


def _encode(value: Any, include_raw: bool) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return _encode_scalar(value)
    if isinstance(value, (Decimal, ContractingDecimal)):
        return canonical_fixed(value)
    if isinstance(
        value, (bytes, bytearray, ContractingFrozenSet, ContractingSet, Datetime, Timedelta)
    ):
        return Encoder().default(value)
    return _encode_container(value, include_raw)


def _encode_scalar(value: Any) -> Any:
    if isinstance(value, int) and abs(value) > MAX_SAFE_JSON_INTEGER:
        return {"__big_int__": str(value)}
    return value


def _encode_container(value: Any, include_raw: bool) -> Any:
    if is_dataclass(value):
        return {
            field.name: _encode(getattr(value, field.name), include_raw)
            for field in fields(value)
            if include_raw or field.name != "raw"
        }
    if isinstance(value, Mapping):
        return {str(key): _encode(item, include_raw) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_encode(item, include_raw) for item in value]
    raise TypeError(f"no MCP transport encoding for {type(value).__name__}")
