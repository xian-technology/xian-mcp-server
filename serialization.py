from __future__ import annotations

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
