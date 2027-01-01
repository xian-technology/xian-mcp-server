"""Agent-oriented DEX discovery, quote, plan, submit, and event tools.

The call shapes in this module mirror ``xian-dex/dex-interface.json``. Plans
are issued into a process-local single-use registry so submission can execute
only the exact calls that this server previously planned.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal, localcontext
from inspect import signature
from itertools import batched
from typing import Any

from xian_py import XianAsync
from xian_py.models import TransactionSubmission
from xian_py.transaction import simulate_tx_async
from xian_runtime_types.decimal import ContractingDecimal, canonical_fixed

from dex_plan_registry import PlanRegistry
from serialization import (
    AMOUNT_SCHEMA,
    MAX_SAFE_JSON_INTEGER,
    exact_amount,
    non_negative_int,
    normalize_for_transport,
    positive_int,
    recipient_account,
)
from transaction_signer import SIGNING_KEY_SCHEMA, signer_available, transaction_wallet
from xian_connection import (
    CHAIN_ID,
    CLIENT_CONFIG,
    NODE_URL,
    SUBMISSION_ERRORS,
    fetch_graphql,
    pending_tx_hash,
    tool_error_message,
)

PAIRS_CONTRACT = "con_pairs"
ROUTER_CONTRACT = "con_dex"
PLAN_VERSION = 2
MAX_ROUTE_PAIRS = 500
PLAN_TTL_ENV = "XIAN_MCP_DEX_PLAN_TTL_SECONDS"
PLAN_CAPACITY_ENV = "XIAN_MCP_DEX_PLAN_MAX_ENTRIES"


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


PLAN_REGISTRY = PlanRegistry(
    ttl_seconds=_bounded_env_int(PLAN_TTL_ENV, 300, 30, 900),
    max_entries=_bounded_env_int(PLAN_CAPACITY_ENV, 256, 1, 1_000),
)

DEX_EVENTS: dict[str, tuple[str, ...]] = {
    PAIRS_CONTRACT: (
        "PairCreated",
        "LpTokenRegistered",
        "Mint",
        "Burn",
        "Swap",
        "Sync",
    ),
    ROUTER_CONTRACT: ("ZeroFeeTraderUpdated",),
}


def _error(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


def _decimal(value: Any, *, field: str, positive: bool = False) -> ContractingDecimal:
    return ContractingDecimal(exact_amount(value, field=field, positive=positive))


def _wire_amount(value: ContractingDecimal) -> dict[str, str]:
    return {"__fixed__": canonical_fixed(value)}


def _check_slippage(percent: Decimal) -> None:
    """At 100 percent a trade could return nothing."""
    if not 0 <= percent < 100:
        raise ValueError("Slippage must be at least 0 and below 100 percent")


def _slippage_bps(value: Any) -> int:
    parsed = non_negative_int(value, field="Slippage bps")
    _check_slippage(Decimal(parsed) / 100)
    return parsed


def _deadline(minutes: Any) -> tuple[dict[str, list[int]], str]:
    minutes_value = Decimal(str(minutes))
    if not minutes_value.is_finite() or minutes_value <= 0:
        raise ValueError("Deadline minutes must be positive")
    future = datetime.now(UTC) + timedelta(seconds=float(minutes_value * 60))
    encoded = {
        "__time__": [
            future.year,
            future.month,
            future.day,
            future.hour,
            future.minute,
            future.second,
            future.microsecond,
        ]
    }
    return encoded, future.isoformat()


async def _call(contract: str, function: str, **kwargs: Any) -> Any:
    async with XianAsync(NODE_URL, chain_id=CHAIN_ID, config=CLIENT_CONFIG) as xian:
        return await xian.contract(contract).call(function, kwargs=kwargs)


async def _state(contract: str, variable: str, *keys: Any) -> Any:
    async with XianAsync(NODE_URL, chain_id=CHAIN_ID, config=CLIENT_CONFIG) as xian:
        return await xian.get_state(contract, variable, *keys)


async def _pool_snapshot(pair_id: int) -> dict[str, Any] | None:
    """Read both reserves and the supply at the same committed height."""
    pool = await _call(PAIRS_CONTRACT, "getPoolSnapshot", pair=pair_id)
    if pool is None:
        return None
    return {
        "pair_id": pair_id,
        "token0": pool["token0"],
        "token1": pool["token1"],
        "reserve0": ContractingDecimal(pool["reserve0"] or 0),
        "reserve1": ContractingDecimal(pool["reserve1"] or 0),
        "total_supply": ContractingDecimal(pool["totalSupply"] or 0),
        "block_timestamp_last": pool["blockTimestampLast"],
        "creation_time": pool["creationTime"],
    }


async def _pair_record(pair_id: int) -> dict[str, Any] | None:
    pool = await _pool_snapshot(pair_id)
    if pool is None:
        return None
    lp_token = await _state(PAIRS_CONTRACT, "pairs", pair_id, "lpToken")
    return {**pool, "lp_token": None if lp_token in (None, 0) else str(lp_token)}


async def dex_get_pair(
    pair_id: int | None = None,
    token_a: str = "",
    token_b: str = "",
) -> dict[str, Any] | str:
    """Resolve one pair by id or token contracts."""
    try:
        if pair_id is None:
            if not token_a.strip() or not token_b.strip():
                return _error("Provide pair_id or both token_a and token_b")
            pair_id = await _pair_id_for_tokens(token_a.strip(), token_b.strip())
            if pair_id is None:
                return {
                    "found": False,
                    "token_a": token_a.strip(),
                    "token_b": token_b.strip(),
                }
        else:
            pair_id = positive_int(pair_id, field="Pair id")
        pair = await _pair_record(pair_id)
        return {"found": pair is not None, "pair": pair}
    except Exception as exc:
        return _error(f"Unable to get DEX pair: {tool_error_message(exc)}")


async def dex_list_pairs(
    limit: int = 100,
    offset: int = 0,
    token: str = "",
) -> dict[str, Any] | str:
    """List canonical pairs directly from con_pairs state."""
    try:
        limit = positive_int(limit, field="Limit")
        offset = non_negative_int(offset, field="Offset")
        if limit > MAX_ROUTE_PAIRS:
            return _error(f"Limit must not exceed {MAX_ROUTE_PAIRS}")
        total = int(await _state(PAIRS_CONTRACT, "pairs_num") or 0)
        ids = range(offset + 1, min(total, offset + limit) + 1)
        records = await asyncio.gather(*(_pair_record(pair_id) for pair_id in ids))
        token_filter = token.strip()
        items = [
            pair
            for pair in records
            if pair is not None
            and (not token_filter or token_filter in (pair["token0"], pair["token1"]))
        ]
        return {
            "items": items,
            "count": len(items),
            "total_pairs": total,
            "limit": limit,
            "offset": offset,
            "token_filter": token_filter or None,
        }
    except Exception as exc:
        return _error(f"Unable to list DEX pairs: {tool_error_message(exc)}")


async def _route_pools(path: list[int] | None) -> dict[int, dict[str, Any]]:
    if path is not None:
        ids = path
    else:
        total = int(await _state(PAIRS_CONTRACT, "pairs_num") or 0)
        if total > MAX_ROUTE_PAIRS:
            raise ValueError(
                f"DEX has {total} pairs; pass an explicit path because automatic routing is capped at "
                f"{MAX_ROUTE_PAIRS} pairs"
            )
        ids = range(1, total + 1)
    pools = {}
    for batch in batched(ids, CLIENT_CONFIG.transport.connection_limit):
        records = await asyncio.gather(*(_pool_snapshot(pair_id) for pair_id in batch))
        pools.update((pool["pair_id"], pool) for pool in records if pool is not None)
    return pools


def _routes(
    pairs: Iterable[dict[str, Any]],
    token_in: str,
    token_out: str,
    max_hops: int,
) -> list[list[int]]:
    adjacency: dict[str, list[tuple[int, str]]] = {}
    for pair in pairs:
        if pair["reserve0"] <= 0 or pair["reserve1"] <= 0:
            continue
        adjacency.setdefault(pair["token0"], []).append((pair["pair_id"], pair["token1"]))
        adjacency.setdefault(pair["token1"], []).append((pair["pair_id"], pair["token0"]))
    for edges in adjacency.values():
        edges.sort()

    found: list[list[int]] = []

    def visit(current: str, path: list[int], seen_tokens: set[str]) -> None:
        if current == token_out and path:
            found.append(path.copy())
            return
        if len(path) >= max_hops:
            return
        for pair_id, other in adjacency.get(current, []):
            if pair_id in path or other in seen_tokens:
                continue
            path.append(pair_id)
            seen_tokens.add(other)
            visit(other, path, seen_tokens)
            seen_tokens.remove(other)
            path.pop()

    visit(token_in, [], {token_in})
    return found


def _route_hops(
    pairs_by_id: dict[int, dict[str, Any]], token_in: str, path: list[int]
) -> tuple[list[dict[str, Any]], str]:
    current = token_in
    hops: list[dict[str, Any]] = []
    for pair_id in path:
        pair = pairs_by_id.get(pair_id)
        if pair is None:
            raise ValueError(f"Pair {pair_id} does not exist")
        if current == pair["token0"]:
            target = pair["token1"]
            reserve_in, reserve_out = pair["reserve0"], pair["reserve1"]
        elif current == pair["token1"]:
            target = pair["token0"]
            reserve_in, reserve_out = pair["reserve1"], pair["reserve0"]
        else:
            raise ValueError(f"Pair {pair_id} does not connect from {current}")
        if reserve_in <= 0 or reserve_out <= 0:
            raise ValueError(f"Pair {pair_id} has insufficient liquidity")
        hops.append(
            {
                "pair_id": pair_id,
                "token_in": current,
                "token_out": target,
                "reserve_in": reserve_in,
                "reserve_out": reserve_out,
            }
        )
        current = target
    return hops, current


async def _token_precision(token: str) -> int | None:
    try:
        metadata = await _call(token, "get_metadata")
    except Exception:
        return None
    if not isinstance(metadata, dict):
        return None
    precision = metadata.get("precision")
    return precision if isinstance(precision, int) and precision >= 0 else None


async def _normalize_amount(
    value: ContractingDecimal, token: str, *, round_up: bool = False
) -> ContractingDecimal:
    precision = await _token_precision(token)
    if precision is None or precision >= 30:
        return value
    # Quantize in integer base units without overflowing on large token balances.
    with localcontext() as context:
        context.prec = 91
        unit = Decimal((0, (1,), -precision))
        rounded = Decimal(str(value)).quantize(
            unit, rounding=ROUND_CEILING if round_up else ROUND_DOWN
        )
    return ContractingDecimal(rounded)


async def _fee_bps(account: str) -> int:
    value = await _call(
        ROUTER_CONTRACT,
        "getTradeFeeBps",
        account=account.strip() or None,
    )
    fee = int(value)
    if fee not in (0, 30):
        raise ValueError(f"Unsupported on-chain trade fee {fee} bps")
    return fee


async def _quote_path_exact_in(
    pairs_by_id: dict[int, dict[str, Any]],
    token_in: str,
    path: list[int],
    amount_in: ContractingDecimal,
    fee_bps: int,
) -> dict[str, Any]:
    hops, token_out = _route_hops(pairs_by_id, token_in, path)
    amount = await _normalize_amount(amount_in, token_in)
    if amount <= 0:
        raise ValueError(f"Input rounds to zero for {token_in}")
    amounts = [amount]
    mid_amount = amount
    detailed: list[dict[str, Any]] = []
    multiplier = ContractingDecimal(10_000 - fee_bps) / ContractingDecimal(10_000)
    for hop in hops:
        reserve_in = ContractingDecimal(str(hop["reserve_in"]))
        reserve_out = ContractingDecimal(str(hop["reserve_out"]))
        amount_with_fee = amount * multiplier
        output = (amount_with_fee * reserve_out) / (reserve_in + amount_with_fee)
        output = await _normalize_amount(output, hop["token_out"])
        if output <= 0:
            raise ValueError(f"Output rounds to zero for {hop['token_out']}")
        mid_amount = mid_amount * reserve_out / reserve_in
        detailed.append({**hop, "amount_in": amount, "amount_out": output})
        amount = output
        amounts.append(amount)
    impact = (
        ContractingDecimal(0)
        if mid_amount <= 0
        else max(ContractingDecimal(0), 1 - amount / mid_amount)
    )
    return {
        "kind": "exact_in",
        "token_in": token_in,
        "token_out": token_out,
        "path": path,
        "amount_in": amounts[0],
        "amount_out": amounts[-1],
        "amounts": amounts,
        "hops": detailed,
        "fee_bps": fee_bps,
        "mid_price_output": mid_amount,
        "price_impact": impact,
        "price_impact_bps": impact * 10_000,
    }


async def _quote_path_exact_out(
    pairs_by_id: dict[int, dict[str, Any]],
    token_in: str,
    path: list[int],
    amount_out: ContractingDecimal,
    fee_bps: int,
) -> dict[str, Any]:
    hops, token_out = _route_hops(pairs_by_id, token_in, path)
    desired = await _normalize_amount(amount_out, token_out, round_up=True)
    amounts: list[ContractingDecimal] = [ContractingDecimal(0)] * (len(hops) + 1)
    amounts[-1] = desired
    for index in range(len(hops) - 1, -1, -1):
        hop = hops[index]
        reserve_in = ContractingDecimal(str(hop["reserve_in"]))
        reserve_out = ContractingDecimal(str(hop["reserve_out"]))
        required_out = amounts[index + 1]
        if required_out >= reserve_out:
            raise ValueError(f"Pair {hop['pair_id']} has insufficient liquidity")
        # The router's exact inverse of its own swap, on token_in's grid.
        required_in = await _call(
            ROUTER_CONTRACT,
            "getAmountIn",
            amountOut=required_out,
            reserveIn=reserve_in,
            reserveOut=reserve_out,
            feeBps=fee_bps,
            tokenIn=hop["token_in"],
            tokenOut=hop["token_out"],
        )
        amounts[index] = ContractingDecimal(str(required_in))
    mid_input = desired
    for hop in reversed(hops):
        mid_input = (
            mid_input
            * ContractingDecimal(str(hop["reserve_in"]))
            / ContractingDecimal(str(hop["reserve_out"]))
        )
    impact = (
        ContractingDecimal(0)
        if amounts[0] <= 0
        else max(ContractingDecimal(0), 1 - mid_input / amounts[0])
    )
    detailed = [
        {**hop, "amount_in": amounts[index], "amount_out": amounts[index + 1]}
        for index, hop in enumerate(hops)
    ]
    return {
        "kind": "exact_out",
        "token_in": token_in,
        "token_out": token_out,
        "path": path,
        "amount_in": amounts[0],
        "amount_out": desired,
        "amounts": amounts,
        "hops": detailed,
        "fee_bps": fee_bps,
        "mid_price_input": mid_input,
        "price_impact": impact,
        "price_impact_bps": impact * 10_000,
        "warnings": [
            "The router has no exact-output entrypoint; this quote is used to build a capped exact-input call."
        ],
    }


def _explicit_path(path: list[int]) -> list[int]:
    if not isinstance(path, list) or not path:
        raise ValueError("Path must be a non-empty list of pair ids")
    ids = [positive_int(item, field="Path pair id") for item in path]
    if len(set(ids)) != len(ids):
        raise ValueError("A swap path cannot repeat a pool, even in reverse")
    return ids


async def _quote_routes(
    token_in: str, token_out: str, path: list[int] | None, max_hops: int
) -> tuple[dict[int, dict[str, Any]], list[list[int]]]:
    if not token_in or not token_out:
        raise ValueError("token_in and token_out must be non-empty contracts")
    max_hops = positive_int(max_hops, field="Max hops")
    if max_hops > 5:
        raise ValueError("Max hops must not exceed 5")
    if path is not None:
        path = _explicit_path(path)
        return await _route_pools(path), [path]
    if token_in == token_out:
        raise ValueError("Provide an explicit path to return to the starting token")
    pairs_by_id = await _route_pools(None)
    paths = _routes(pairs_by_id.values(), token_in, token_out, max_hops)
    if not paths:
        raise ValueError(f"No liquid route from {token_in} to {token_out}")
    return pairs_by_id, paths


async def _quote(
    *,
    kind: str,
    token_in: str,
    token_out: str,
    amount: Any,
    path: list[int] | None,
    account: str,
    max_hops: int,
) -> dict[str, Any]:
    token_in, token_out = token_in.strip(), token_out.strip()
    amount_value = _decimal(amount, field="Amount", positive=True)
    pairs_by_id, paths = await _quote_routes(token_in, token_out, path, max_hops)
    fee = await _fee_bps(account)
    quote_path = _quote_path_exact_in if kind == "exact_in" else _quote_path_exact_out
    quotes = []
    for candidate in paths:
        try:
            quote = await quote_path(pairs_by_id, token_in, candidate, amount_value, fee)
            if quote["token_out"] == token_out:
                quotes.append(quote)
        except ValueError:
            if path:
                raise
    if not quotes:
        raise ValueError(f"No valid route from {token_in} to {token_out}")
    return _best_quote(quotes, kind, account)


def _best_quote(quotes: list[dict[str, Any]], kind: str, account: str) -> dict[str, Any]:
    def rank(quote):
        price = -quote["amount_out"] if kind == "exact_in" else quote["amount_in"]
        return price, len(quote["path"]), quote["path"]

    best = min(quotes, key=rank)
    best["account"] = account.strip() or None
    best["route_candidates_considered"] = len(quotes)
    warnings = best.setdefault("warnings", [])
    if best["price_impact_bps"] >= 500:
        warnings.append("High price impact: at least 5%.")
    return best


async def dex_quote_exact_in(
    token_in: str = "",
    token_out: str = "",
    amount_in: str | int = 0,
    path: list[int] | None = None,
    account: str = "",
    max_hops: int = 3,
) -> dict[str, Any] | str:
    """Quote the best exact-input route under current reserves and signer fee tier."""
    try:
        return await _quote(
            kind="exact_in",
            token_in=token_in,
            token_out=token_out,
            amount=amount_in,
            path=path,
            account=account,
            max_hops=max_hops,
        )
    except Exception as exc:
        return _error(f"Unable to quote exact input: {tool_error_message(exc)}")


async def dex_quote_exact_out(
    token_in: str = "",
    token_out: str = "",
    amount_out: str | int = 0,
    path: list[int] | None = None,
    account: str = "",
    max_hops: int = 3,
) -> dict[str, Any] | str:
    """Quote input required for a desired output under current reserves."""
    try:
        return await _quote(
            kind="exact_out",
            token_in=token_in,
            token_out=token_out,
            amount=amount_out,
            path=path,
            account=account,
            max_hops=max_hops,
        )
    except Exception as exc:
        return _error(f"Unable to quote exact output: {tool_error_message(exc)}")


async def _fee_flags(tokens: list[str]) -> dict[str, bool]:
    values = await asyncio.gather(
        *(_state(ROUTER_CONTRACT, "fee_on_transfer_tokens", token) for token in tokens)
    )
    return {token: value is True for token, value in zip(tokens, values, strict=True)}


async def _allowance(token: str, account: str, spender: str) -> ContractingDecimal:
    if not account:
        return ContractingDecimal(0)
    value = await _state(token, "approvals", account, spender)
    return _decimal(value or 0, field="Allowance")


def _approval(token: str, amount: ContractingDecimal) -> dict[str, Any]:
    return {
        "kind": "approval",
        "contract": token,
        "function": "approve",
        "kwargs": {"amount": _wire_amount(amount), "to": ROUTER_CONTRACT},
    }


def _plan_base(operation: str, deadline_value: dict[str, Any], deadline_iso: str) -> dict[str, Any]:
    return {
        "plan_version": PLAN_VERSION,
        "operation": operation,
        "network": {"chain_id": CHAIN_ID},
        "contracts": {"pairs": PAIRS_CONTRACT, "router": ROUTER_CONTRACT},
        "deadline": {"absolute": deadline_value, "iso": deadline_iso},
    }


async def dex_plan_swap(
    token_in: str = "",
    token_out: str = "",
    amount: str | int = 0,
    account: str = "",
    recipient: str = "",
    mode: str = "exact_in",
    path: list[int] | None = None,
    slippage_bps: int = 100,
    deadline_minutes: float = 5,
    fee_on_transfer: str = "auto",
    max_hops: int = 3,
) -> dict[str, Any] | str:
    """Issue a fresh single-use swap plan with exact approval and router calls."""
    try:
        if not account.strip() or not recipient.strip():
            return _error("Account and explicit recipient are required")
        recipient = recipient_account(recipient)
        if mode not in {"exact_in", "exact_out"}:
            return _error("Mode must be exact_in or exact_out")
        if fee_on_transfer not in {"auto", "plain", "supporting"}:
            return _error("fee_on_transfer must be auto, plain, or supporting")
        slip = _slippage_bps(slippage_bps)
        quote = await _quote(
            kind=mode,
            token_in=token_in,
            token_out=token_out,
            amount=amount,
            path=path,
            account=account,
            max_hops=max_hops,
        )
        route_tokens = [quote["token_in"]] + [hop["token_out"] for hop in quote["hops"]]
        flags = await _fee_flags(route_tokens)
        flagged = [token for token, enabled in flags.items() if enabled]
        supporting = fee_on_transfer == "supporting" or (
            fee_on_transfer == "auto" and bool(flagged)
        )
        if fee_on_transfer == "plain" and flagged:
            return _error("Plain routes reject flagged fee-on-transfer tokens")
        if supporting and any(flags[token] for token in route_tokens[1:-1]):
            return _error("Supporting routes reject flagged intermediate bridge tokens")
        if mode == "exact_out" and supporting:
            return _error("Exact-output intent cannot be guaranteed for fee-on-transfer routes")

        if mode == "exact_in":
            call_amount_in = ContractingDecimal(str(quote["amount_in"]))
            multiplier = ContractingDecimal(10_000 - slip) / 10_000
            amount_out_min = await _normalize_amount(
                ContractingDecimal(quote["amount_out"]) * multiplier, quote["token_out"]
            )
            operation = "swap_exact_in"
        else:
            call_amount_in = ContractingDecimal(quote["amount_in"]) * (
                ContractingDecimal(10_000 + slip) / 10_000
            )
            call_amount_in = await _normalize_amount(
                call_amount_in, quote["token_in"], round_up=True
            )
            amount_out_min = ContractingDecimal(str(quote["amount_out"]))
            operation = "swap_exact_out_intent"

        deadline_value, deadline_iso = _deadline(deadline_minutes)
        single = len(quote["path"]) == 1
        if supporting:
            function = (
                "swapExactTokenForTokenSupportingFeeOnTransferTokens"
                if single
                else "swapExactTokensForTokensSupportingFeeOnTransferTokens"
            )
        else:
            function = "swapExactTokenForToken" if single else "swapExactTokensForTokens"
        kwargs: dict[str, Any] = {
            "amountIn": _wire_amount(call_amount_in),
            "amountOutMin": _wire_amount(amount_out_min),
            "src": quote["token_in"],
            "to": recipient,
            "deadline": deadline_value,
        }
        kwargs["pair" if single else "path"] = quote["path"][0] if single else quote["path"]
        action = {
            "kind": "action",
            "contract": ROUTER_CONTRACT,
            "function": function,
            "kwargs": kwargs,
        }
        allowance = await _allowance(quote["token_in"], account.strip(), ROUTER_CONTRACT)
        approvals = (
            [] if allowance >= call_amount_in else [_approval(quote["token_in"], call_amount_in)]
        )
        plan = _plan_base(operation, deadline_value, deadline_iso)
        plan.update(
            {
                "account": account.strip(),
                "recipient": recipient,
                "confirm": {
                    "recipient": recipient,
                    "token_in": quote["token_in"],
                    "amount_in": call_amount_in,
                    "token_out": quote["token_out"],
                    "minimum_output": amount_out_min,
                },
                "route": {"path": quote["path"], "tokens": route_tokens, "hops": quote["hops"]},
                "amounts": {
                    "requested": _decimal(amount, field="Amount", positive=True),
                    "quoted_input": quote["amount_in"],
                    "quoted_output": quote["amount_out"],
                    "call_input": call_amount_in,
                    "minimum_output": amount_out_min,
                },
                "fee": {"trade_fee_bps": quote["fee_bps"], "signer": account.strip()},
                "slippage": {"bps": slip},
                "fee_on_transfer": {
                    "choice": fee_on_transfer,
                    "supporting_route": supporting,
                    "flags": flags,
                },
                "price_impact": quote["price_impact"],
                "price_impact_bps": quote["price_impact_bps"],
                "approvals": approvals,
                "call": action,
                "calls": approvals + [action],
                "warnings": list(quote.get("warnings", [])),
            }
        )
        if mode == "exact_out":
            plan["warnings"].append(
                "The exact-input router spends the full call_input; any input slippage reserve is "
                "traded for additional output rather than refunded."
            )
        if supporting:
            plan["warnings"].append(
                "Fee-on-transfer output is bounded by amountOutMin but may differ from the nominal quote."
            )
        return PLAN_REGISTRY.issue(normalize_for_transport(plan))
    except Exception as exc:
        return _error(f"Unable to plan swap: {tool_error_message(exc)}")


async def _pair_id_for_tokens(token_a: str, token_b: str) -> int | None:
    pair_id = await _call(PAIRS_CONTRACT, "pairFor", tokenA=token_a, tokenB=token_b)
    return None if pair_id in (None, 0) else positive_int(pair_id, field="Pair id")


async def _pair_for_tokens(token_a: str, token_b: str) -> dict[str, Any] | None:
    pair_id = await _pair_id_for_tokens(token_a, token_b)
    return None if pair_id is None else await _pair_record(pair_id)


async def helper_trade_bounds(
    *,
    side: str,
    sell_token: str,
    buy_token: str,
    amount: Decimal,
    slippage_percent: Decimal,
    account: str,
) -> dict[str, Any]:
    """Quote a con_dex_helper trade and derive the signer's price bound.

    The helper trades the direct pair only. ``buy`` signs ``max_input`` (the
    quoted input plus slippage, rounded up); ``sell`` signs ``min_out`` (the
    quoted output minus slippage, rounded down). Both bounds must stay positive.
    """
    _check_slippage(slippage_percent)
    pair_id = await _pair_id_for_tokens(sell_token, buy_token)
    if pair_id is None:
        raise ValueError(f"No DEX pair exists for {sell_token} and {buy_token}")
    kind = "exact_out" if side == "buy" else "exact_in"
    quote = await _quote(
        kind=kind,
        token_in=sell_token,
        token_out=buy_token,
        amount=amount,
        path=[pair_id],
        account=account,
        max_hops=1,
    )
    tolerance = ContractingDecimal(str(slippage_percent)) / ContractingDecimal(100)
    if side == "buy":
        quoted = quote["amount_in"]
        bound = await _normalize_amount(quoted * (1 + tolerance), sell_token, round_up=True)
        names = ("quoted_input", "max_input")
    else:
        quoted = quote["amount_out"]
        bound = await _normalize_amount(quoted * (1 - tolerance), buy_token)
        names = ("quoted_output", "min_out")
    if bound <= 0:
        raise ValueError(f"Quoted trade is too small for a positive {names[1]}")
    return {"bound_name": names[1], "bound": bound, names[0]: quoted}


async def dex_plan_add_liquidity(
    token_a: str = "",
    token_b: str = "",
    amount_a_desired: str | int = 0,
    amount_b_desired: str | int = 0,
    account: str = "",
    recipient: str = "",
    slippage_bps: int = 100,
    deadline_minutes: float = 10,
) -> dict[str, Any] | str:
    """Issue approvals and router addLiquidity using the current pool ratio."""
    try:
        token_a, token_b = token_a.strip(), token_b.strip()
        if not token_a or not token_b or token_a == token_b:
            return _error("token_a and token_b must be different non-empty contracts")
        if not account.strip() or not recipient.strip():
            return _error("Account and explicit recipient are required")
        recipient = recipient_account(recipient)
        desired_a = _decimal(amount_a_desired, field="Amount A desired", positive=True)
        desired_b = _decimal(amount_b_desired, field="Amount B desired", positive=True)
        slip = _slippage_bps(slippage_bps)
        pair = await _pair_for_tokens(token_a, token_b)
        lp_token = await _call(
            PAIRS_CONTRACT, "registeredLpTokenFor", tokenA=token_a, tokenB=token_b
        )
        if lp_token in (None, 0):
            return _error("No canonical LP token is registered for this pair")
        expected_a, expected_b = desired_a, desired_b
        warnings: list[str] = []
        if pair and pair["reserve0"] > 0 and pair["reserve1"] > 0:
            if token_a == pair["token0"]:
                reserve_a, reserve_b = (
                    ContractingDecimal(str(pair["reserve0"])),
                    ContractingDecimal(str(pair["reserve1"])),
                )
            else:
                reserve_a, reserve_b = (
                    ContractingDecimal(str(pair["reserve1"])),
                    ContractingDecimal(str(pair["reserve0"])),
                )
            optimal_b = desired_a * reserve_b / reserve_a
            if optimal_b <= desired_b:
                expected_b = await _normalize_amount(optimal_b, token_b)
            else:
                expected_a = await _normalize_amount(desired_b * reserve_a / reserve_b, token_a)
        else:
            warnings.append("This call creates the registered pair and seeds its initial price.")
        min_a = expected_a * ContractingDecimal(10_000 - slip) / ContractingDecimal(10_000)
        min_b = expected_b * ContractingDecimal(10_000 - slip) / ContractingDecimal(10_000)
        deadline_value, deadline_iso = _deadline(deadline_minutes)
        approvals: list[dict[str, Any]] = []
        for token, desired in ((token_a, desired_a), (token_b, desired_b)):
            if await _allowance(token, account.strip(), ROUTER_CONTRACT) < desired:
                approvals.append(_approval(token, desired))
        action = {
            "kind": "action",
            "contract": ROUTER_CONTRACT,
            "function": "addLiquidity",
            "kwargs": {
                "tokenA": token_a,
                "tokenB": token_b,
                "amountADesired": _wire_amount(desired_a),
                "amountBDesired": _wire_amount(desired_b),
                "amountAMin": _wire_amount(min_a),
                "amountBMin": _wire_amount(min_b),
                "to": recipient,
                "deadline": deadline_value,
                "lpToken": str(lp_token),
            },
        }
        flags = await _fee_flags([token_a, token_b])
        if any(flags.values()):
            warnings.append(
                "Fee-on-transfer ingress can reduce actual deposited amounts; minimums still apply."
            )
        plan = _plan_base("add_liquidity", deadline_value, deadline_iso)
        plan.update(
            {
                "account": account.strip(),
                "recipient": recipient,
                "confirm": {
                    "recipient": recipient,
                    "token_a": token_a,
                    "amount_a_desired": desired_a,
                    "minimum_a": min_a,
                    "token_b": token_b,
                    "amount_b_desired": desired_b,
                    "minimum_b": min_b,
                },
                "pair": pair,
                "lp_token": str(lp_token),
                "amounts": {
                    "desired_a": desired_a,
                    "desired_b": desired_b,
                    "expected_a": expected_a,
                    "expected_b": expected_b,
                    "minimum_a": min_a,
                    "minimum_b": min_b,
                },
                "slippage": {"bps": slip},
                "fee_on_transfer": {"flags": flags},
                "price_impact": None,
                "approvals": approvals,
                "call": action,
                "calls": approvals + [action],
                "warnings": warnings,
            }
        )
        return PLAN_REGISTRY.issue(normalize_for_transport(plan))
    except Exception as exc:
        return _error(f"Unable to plan add liquidity: {tool_error_message(exc)}")


async def dex_plan_remove_liquidity(
    token_a: str = "",
    token_b: str = "",
    liquidity: str | int = 0,
    account: str = "",
    recipient: str = "",
    slippage_bps: int = 100,
    deadline_minutes: float = 10,
) -> dict[str, Any] | str:
    """Issue LP approval and removeLiquidity from current reserves/supply."""
    try:
        token_a, token_b = token_a.strip(), token_b.strip()
        if not token_a or not token_b or token_a == token_b:
            return _error("token_a and token_b must be different non-empty contracts")
        if not account.strip() or not recipient.strip():
            return _error("Account and explicit recipient are required")
        recipient = recipient_account(recipient)
        liquidity_value = _decimal(liquidity, field="Liquidity", positive=True)
        slip = _slippage_bps(slippage_bps)
        pair = await _pair_for_tokens(token_a, token_b)
        if pair is None or not pair["lp_token"]:
            return _error("Pair or bound LP token does not exist")
        total_supply = ContractingDecimal(str(pair["total_supply"]))
        if total_supply <= 0 or liquidity_value > total_supply:
            return _error("Liquidity exceeds the pair total supply")
        if token_a == pair["token0"]:
            reserve_a, reserve_b = (
                ContractingDecimal(str(pair["reserve0"])),
                ContractingDecimal(str(pair["reserve1"])),
            )
        else:
            reserve_a, reserve_b = (
                ContractingDecimal(str(pair["reserve1"])),
                ContractingDecimal(str(pair["reserve0"])),
            )
        expected_a = liquidity_value * reserve_a / total_supply
        expected_b = liquidity_value * reserve_b / total_supply
        min_a = expected_a * ContractingDecimal(10_000 - slip) / ContractingDecimal(10_000)
        min_b = expected_b * ContractingDecimal(10_000 - slip) / ContractingDecimal(10_000)
        deadline_value, deadline_iso = _deadline(deadline_minutes)
        allowance = await _allowance(pair["lp_token"], account.strip(), ROUTER_CONTRACT)
        approvals = (
            [] if allowance >= liquidity_value else [_approval(pair["lp_token"], liquidity_value)]
        )
        action = {
            "kind": "action",
            "contract": ROUTER_CONTRACT,
            "function": "removeLiquidity",
            "kwargs": {
                "tokenA": token_a,
                "tokenB": token_b,
                "liquidity": _wire_amount(liquidity_value),
                "amountAMin": _wire_amount(min_a),
                "amountBMin": _wire_amount(min_b),
                "to": recipient,
                "deadline": deadline_value,
            },
        }
        plan = _plan_base("remove_liquidity", deadline_value, deadline_iso)
        plan.update(
            {
                "account": account.strip(),
                "recipient": recipient,
                "confirm": {
                    "recipient": recipient,
                    "liquidity": liquidity_value,
                    "token_a": token_a,
                    "minimum_a": min_a,
                    "token_b": token_b,
                    "minimum_b": min_b,
                },
                "pair": pair,
                "lp_token": pair["lp_token"],
                "amounts": {
                    "liquidity": liquidity_value,
                    "expected_a": expected_a,
                    "expected_b": expected_b,
                    "minimum_a": min_a,
                    "minimum_b": min_b,
                },
                "slippage": {"bps": slip},
                "fee_on_transfer": {"flags": await _fee_flags([token_a, token_b])},
                "price_impact": None,
                "approvals": approvals,
                "call": action,
                "calls": approvals + [action],
                "warnings": [
                    "Protocol-fee minting and fee-on-transfer output can reduce actual amounts; minimums bound the transaction."
                ],
            }
        )
        return PLAN_REGISTRY.issue(normalize_for_transport(plan))
    except Exception as exc:
        return _error(f"Unable to plan remove liquidity: {tool_error_message(exc)}")


def _validate_plan(plan: dict[str, Any], allowed_operations: set[str]) -> list[dict[str, Any]]:
    if not isinstance(plan, dict) or plan.get("plan_version") != PLAN_VERSION:
        raise ValueError(f"plan_version must be {PLAN_VERSION}")
    operation = plan.get("operation")
    if operation not in allowed_operations:
        raise ValueError(f"Plan operation {operation!r} is not valid for this submit tool")
    if plan.get("network", {}).get("chain_id") != CHAIN_ID:
        raise ValueError("Plan chain_id does not match the configured chain")
    if not isinstance(plan.get("account"), str) or not plan["account"]:
        raise ValueError("Plan account is required")
    deadline = plan.get("deadline")
    if not isinstance(deadline, dict) or not isinstance(deadline.get("absolute"), dict):
        raise ValueError("Plan deadline is malformed")
    try:
        deadline_time = datetime.fromisoformat(deadline["iso"])
    except (TypeError, ValueError) as exc:
        raise ValueError("Plan deadline is malformed") from exc
    if deadline_time.tzinfo is None or deadline_time.astimezone(UTC) <= datetime.now(UTC):
        raise ValueError("Plan deadline has expired")
    calls = plan.get("calls")
    if not isinstance(calls, list) or not calls:
        raise ValueError("Plan calls are required")
    allowed_actions = {
        "swap_exact_in": {
            "swapExactTokenForToken",
            "swapExactTokensForTokens",
            "swapExactTokenForTokenSupportingFeeOnTransferTokens",
            "swapExactTokensForTokensSupportingFeeOnTransferTokens",
        },
        "swap_exact_out_intent": {
            "swapExactTokenForToken",
            "swapExactTokensForTokens",
        },
        "add_liquidity": {"addLiquidity"},
        "remove_liquidity": {"removeLiquidity"},
    }
    for index, call in enumerate(calls):
        if not isinstance(call, dict) or not isinstance(call.get("kwargs"), dict):
            raise ValueError(f"Call {index} is malformed")
        if index < len(calls) - 1:
            if call.get("kind") != "approval" or call.get("function") != "approve":
                raise ValueError("Only token approvals may precede the DEX action")
            if call["kwargs"].get("to") != ROUTER_CONTRACT:
                raise ValueError("Approvals must target con_dex")
        elif (
            call.get("kind") != "action"
            or call.get("contract") != ROUTER_CONTRACT
            or call.get("function") not in allowed_actions[operation]
        ):
            raise ValueError("Final call does not match the planned DEX operation")
        elif call["kwargs"].get("deadline") != deadline["absolute"]:
            raise ValueError("Final call deadline does not match the plan deadline")
    action_recipient = calls[-1]["kwargs"].get("to")
    if plan.get("recipient") != action_recipient:
        raise ValueError("Final call recipient does not match the plan recipient")
    return calls


# The submit tools ask for these again: the approval dialog of an assistant shows
# the user only the arguments of the call it wants to make.
_CONFIRMED_TEXT = {"recipient", "token_in", "token_out", "token_a", "token_b"}


def _check_confirmation(planned: dict[str, str], confirmed: dict[str, Any]) -> None:
    for name, value in planned.items():
        given = confirmed[name]
        same = (
            given == value
            if name in _CONFIRMED_TEXT
            else exact_amount(given, field=name) == exact_amount(value, field=name)
        )
        if not same:
            raise ValueError(
                f"{name} is {value!r} in the plan, not {given!r}. Nothing was signed. "
                "Create a fresh plan and confirm it with the user"
            )


def _check_plan_transaction(transaction: TransactionSubmission, call: dict[str, Any]) -> None:
    entrypoint = f"{call['contract']}.{call['function']}"
    if not transaction.finalized:
        if transaction.admission == "rejected":
            raise ValueError(f"Transaction rejected for {entrypoint}: {transaction.message}")
        if not transaction.submitted:
            raise ValueError(f"Transaction not submitted for {entrypoint}: {transaction.message}")
        raise ValueError(
            f"Transaction {transaction.tx_hash} for {entrypoint} may still execute. "
            "Check its receipt before starting another plan."
        )
    if transaction.receipt is None:
        raise ValueError(f"Finalized transaction for {entrypoint} has no receipt")
    if not transaction.receipt.success:
        raise ValueError(f"Transaction failed for {entrypoint}: {transaction.receipt.message}")


def _plan_submission_error(exc: Exception, transactions: list[Any]) -> dict[str, Any]:
    result = _error(f"Unable to submit DEX plan: {tool_error_message(exc)}")
    if transactions:
        result["transactions"] = transactions
    if isinstance(exc, SUBMISSION_ERRORS) and (tx_hash := pending_tx_hash(exc)):
        result["pending_tx_hash"] = tx_hash
    return result


async def _simulate_plan_call(call: dict[str, Any], sender: str) -> Any:
    simulation = normalize_for_transport(
        await simulate_tx_async(
            NODE_URL,
            {
                "contract": call["contract"],
                "function": call["function"],
                "kwargs": call["kwargs"],
                "sender": sender,
            },
            vm_profile=CLIENT_CONFIG.vm_profile,
        )
    )
    if isinstance(simulation, dict) and simulation.get("status") not in (None, 0):
        raise ValueError(
            f"Simulation failed for {call['contract']}.{call['function']}: {simulation.get('result')}"
        )
    return simulation


async def _submit_plan(
    private_key: str,
    plan_id: str,
    allowed_operations: set[str],
    simulate: bool,
    confirmed: dict[str, Any],
) -> dict[str, Any] | str:
    if not signer_available(private_key):
        return _error("Private key is required")
    if not isinstance(plan_id, str) or not plan_id.strip():
        return _error("plan_id is required")
    transactions: list[Any] = []
    try:
        # Claim first: every real submission attempt is single-use even if wallet
        # validation, simulation, an approval, or the final router call fails.
        claimed = PLAN_REGISTRY.claim(plan_id)
        plan = claimed.plan
        calls = _validate_plan(plan, allowed_operations)
        _check_confirmation(plan["confirm"], confirmed)
        wallet = await transaction_wallet(private_key, CHAIN_ID)
        if plan.get("account") != wallet.public_key:
            return _error("Plan account does not match the signing wallet")
        simulations: list[Any] = []
        async with XianAsync(
            NODE_URL, wallet=wallet, chain_id=CHAIN_ID, config=CLIENT_CONFIG
        ) as xian:
            for call in calls:
                if simulate:
                    simulations.append(await _simulate_plan_call(call, wallet.public_key))
                transaction = await xian.send_tx(
                    call["contract"],
                    call["function"],
                    call["kwargs"],
                    mode="checktx",
                    wait_for_tx=True,
                )
                transactions.append(normalize_for_transport(transaction))
                _check_plan_transaction(transaction, call)
        return {
            "plan_id": claimed.plan_id,
            "plan_digest": claimed.plan_digest,
            "issued_at": claimed.issued_at,
            "expires_at": claimed.expires_at,
            "plan_status": "consumed",
            "operation": plan["operation"],
            "plan_version": PLAN_VERSION,
            "simulated": simulate,
            "simulations": simulations,
            "transactions": transactions,
            "final_transaction": transactions[-1],
        }
    except Exception as exc:
        return _plan_submission_error(exc, transactions)


async def dex_submit_swap(
    private_key: str = "",
    plan_id: str = "",
    simulate: bool = True,
    *,
    recipient: str,
    token_in: str,
    amount_in: str | int,
    token_out: str,
    minimum_output: str | int,
) -> dict[str, Any] | str:
    return await _submit_plan(
        private_key,
        plan_id,
        {"swap_exact_in", "swap_exact_out_intent"},
        simulate,
        {
            "recipient": recipient,
            "token_in": token_in,
            "amount_in": amount_in,
            "token_out": token_out,
            "minimum_output": minimum_output,
        },
    )


async def dex_submit_add_liquidity(
    private_key: str = "",
    plan_id: str = "",
    simulate: bool = True,
    *,
    recipient: str,
    token_a: str,
    amount_a_desired: str | int,
    minimum_a: str | int,
    token_b: str,
    amount_b_desired: str | int,
    minimum_b: str | int,
) -> dict[str, Any] | str:
    return await _submit_plan(
        private_key,
        plan_id,
        {"add_liquidity"},
        simulate,
        {
            "recipient": recipient,
            "token_a": token_a,
            "amount_a_desired": amount_a_desired,
            "minimum_a": minimum_a,
            "token_b": token_b,
            "amount_b_desired": amount_b_desired,
            "minimum_b": minimum_b,
        },
    )


async def dex_submit_remove_liquidity(
    private_key: str = "",
    plan_id: str = "",
    simulate: bool = True,
    *,
    recipient: str,
    liquidity: str | int,
    token_a: str,
    minimum_a: str | int,
    token_b: str,
    minimum_b: str | int,
) -> dict[str, Any] | str:
    return await _submit_plan(
        private_key,
        plan_id,
        {"remove_liquidity"},
        simulate,
        {
            "recipient": recipient,
            "liquidity": liquidity,
            "token_a": token_a,
            "minimum_a": minimum_a,
            "token_b": token_b,
            "minimum_b": minimum_b,
        },
    )


async def dex_wait_live_event(
    contract: str = "",
    event: str = "",
    timeout_seconds: float = 30,
    max_events: int = 1,
    tx_hash: str = "",
    signer: str = "",
    caller: str = "",
) -> dict[str, Any] | str:
    """Wait for finalized DEX events directly from the node WebSocket.

    This is deliberately a bounded, non-durable live wait. It avoids the BDS
    indexing delay, but callers that need replay or restart-safe cursors must
    use :func:`dex_list_events` as their recovery path.
    """
    try:
        contract = contract.strip()
        event = event.strip()
        if not contract or not event:
            return _error("Contract and event are required for a live DEX event wait")
        known = DEX_EVENTS.get(contract)
        if known is not None and event not in known:
            return _error(f"{event} is not declared by {contract}")

        timeout = Decimal(str(timeout_seconds))
        if not timeout.is_finite() or timeout <= 0:
            raise ValueError("Timeout seconds must be positive")
        if timeout > 120:
            return _error("Timeout seconds must not exceed 120")
        max_events = positive_int(max_events, field="Max events")
        if max_events > 50:
            return _error("Max events must not exceed 50")

        tx_hash_filter = tx_hash.strip().upper()
        signer_filter = signer.strip()
        caller_filter = caller.strip()
        items: list[dict[str, Any]] = []

        async def collect() -> None:
            async with XianAsync(NODE_URL, chain_id=CHAIN_ID, config=CLIENT_CONFIG) as xian:
                async for live_event in xian.watch_live_events(contract, event):
                    item = normalize_for_transport(live_event)
                    if not isinstance(item, dict):
                        continue
                    item_tx_hash = str(item.get("tx_hash") or "").upper()
                    if tx_hash_filter and item_tx_hash != tx_hash_filter:
                        continue
                    if signer_filter and item.get("signer") != signer_filter:
                        continue
                    if caller_filter and item.get("caller") != caller_filter:
                        continue
                    items.append(item)
                    if len(items) >= max_events:
                        return

        timed_out = False
        try:
            await asyncio.wait_for(collect(), timeout=float(timeout))
        except TimeoutError:
            timed_out = True

        return {
            "delivery": "node_websocket",
            "durable": False,
            "bds_required": False,
            "timed_out": timed_out,
            "items": items,
            "count": len(items),
            "contract": contract,
            "event": event,
            "filters": {
                "tx_hash": tx_hash_filter or None,
                "signer": signer_filter or None,
                "caller": caller_filter or None,
            },
            "warning": (
                "Live events have no replay cursor. Use dex_list_events with after_id "
                "for restart-safe recovery and history."
            ),
        }
    except Exception as exc:
        return _error(f"Unable to wait for live DEX event: {tool_error_message(exc)}")


def _dex_event_sources(contract: str, event: str) -> list[tuple[str, str]]:
    if contract and contract not in DEX_EVENTS:
        if not event:
            raise ValueError("An event is required for an LP token contract")
        return [(contract, event)]
    sources = [
        (name, event_name)
        for name, events in DEX_EVENTS.items()
        for event_name in events
        if (not contract or name == contract) and (not event or event_name == event)
    ]
    if not sources:
        raise ValueError("Unknown DEX event for the selected contract")
    return sources


def _event_sequence(event: Any) -> int:
    if isinstance(event, Mapping):
        return int(event.get("id") or event.get("event_id") or 0)
    return int(event.id)


def _event_cursor(value: int | None) -> int | str | None:
    if value is not None and value > MAX_SAFE_JSON_INTEGER:
        return str(value)
    return value


async def dex_list_events(
    contract: str = "",
    event: str = "",
    limit: int = 100,
    after_id: int | str | None = None,
) -> dict[str, Any] | str:
    """List canonical DEX events, optionally across pair/router contracts."""
    try:
        limit = positive_int(limit, field="Limit")
        if limit > 500:
            return _error("Limit must not exceed 500")
        cursor = None if after_id is None else non_negative_int(after_id, field="After id")
        sources = _dex_event_sources(contract.strip(), event.strip())
        async with XianAsync(NODE_URL, chain_id=CHAIN_ID, config=CLIENT_CONFIG) as xian:
            batches = await asyncio.gather(
                *(
                    xian.list_events(
                        source_contract,
                        source_event,
                        limit=limit,
                        offset=0,
                        after_id=cursor,
                    )
                    for source_contract, source_event in sources
                ),
                return_exceptions=True,
            )
        successful = [batch for batch in batches if not isinstance(batch, Exception)]
        complete = len(successful) == len(sources)
        items = sorted(
            (item for batch in successful for item in batch),
            key=_event_sequence,
            reverse=cursor is None,
        )[:limit]
        next_cursor = max(map(_event_sequence, items)) if items and complete else cursor
        return {
            "available": bool(successful),
            "complete": complete,
            "items": normalize_for_transport(items),
            "count": len(items),
            "sources": [{"contract": name, "event": name_event} for name, name_event in sources],
            "after_id": _event_cursor(cursor),
            "next_after_id": _event_cursor(next_cursor),
            "warnings": (
                [
                    "Some or all indexed DEX event sources are unavailable; run a BDS-enabled node "
                    "or configure its GraphQL index."
                ]
                if not complete
                else []
            ),
        }
    except Exception as exc:
        return _error(f"Unable to list DEX events: {tool_error_message(exc)}")


async def dex_market_history(
    token_a: str,
    token_b: str,
    limit: int = 50,
    after: str | None = None,
    start: str | None = None,
    end: str | None = None,
    interval_seconds: int = 60,
    candle_before: str | None = None,
) -> dict[str, Any] | str:
    """Look up a token pair and return one indexed page of fills and candles."""
    query = """
    query DexMarketHistory(
      $a: String!, $b: String!, $limit: Int!, $after: Cursor,
      $start: Datetime, $end: Datetime, $interval: Int!, $before: Datetime
    ) {
      dexMarket(tokenA: $a, tokenB: $b) {
        pairId token0 token1 indexedHeight
        trades(first: $limit, after: $after, startTime: $start, endTime: $end) {
          pageInfo { hasNextPage endCursor }
          nodes {
            eventId txHash txIndex eventIndex blockHeight blockTime
            amount0In amount1In amount0Out amount1Out
          }
        }
        candles(intervalSeconds: $interval, pageSize: $limit, before: $before) {
          nextBefore
          items { bucketStart bucketEnd open high low close volumeToken0 volumeToken1 tradeCount }
        }
      }
    }
    """
    try:
        data = await fetch_graphql(
            query,
            {
                "a": token_a,
                "b": token_b,
                "limit": limit,
                "after": after,
                "start": start,
                "end": end,
                "interval": interval_seconds,
                "before": candle_before,
            },
        )
        return {"market": data["dexMarket"]}
    except Exception as exc:
        return _error(f"Unable to read DEX market history: {tool_error_message(exc)}")


_PATH_SCHEMA = {"type": "array", "items": {"type": "integer"}, "minItems": 1}
_PLAN_ID_SCHEMA = {
    "type": "string",
    "minLength": 32,
    "description": "Single-use opaque plan_id returned by the matching dex_plan_* tool",
}


def _submit_spec(handler: Any, planner: str) -> dict[str, Any]:
    confirmed = [
        name
        for name, parameter in signature(handler).parameters.items()
        if parameter.kind is parameter.KEYWORD_ONLY
    ]
    return {
        "name": handler.__name__,
        "description": (
            f"Simulate, sign and submit the stored {planner} plan once. Copy every field of its "
            "`confirm` object, so that the user approves what is spent, the least they get and "
            "who gets it. Any difference from the plan is refused before signing"
        ),
        "schema": {
            "type": "object",
            "properties": {
                "private_key": SIGNING_KEY_SCHEMA,
                "plan_id": _PLAN_ID_SCHEMA,
                **{
                    name: {"type": "string"} if name in _CONFIRMED_TEXT else AMOUNT_SCHEMA
                    for name in confirmed
                },
                "simulate": {"type": "boolean", "default": True},
            },
            "required": ["plan_id", *confirmed],
        },
        "local_only": True,
        "handler": handler,
    }


DEX_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "dex_list_pairs",
        "description": "List canonical Xian DEX pairs and reserves",
        "schema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 100},
                "offset": {"type": "integer", "default": 0},
                "token": {"type": "string"},
            },
            "required": [],
        },
        "handler": dex_list_pairs,
    },
    {
        "name": "dex_get_pair",
        "description": "Get a canonical DEX pair by id or token contracts",
        "schema": {
            "type": "object",
            "properties": {
                "pair_id": {"type": "integer"},
                "token_a": {"type": "string"},
                "token_b": {"type": "string"},
            },
            "required": [],
        },
        "handler": dex_get_pair,
    },
    {
        "name": "dex_quote_exact_in",
        "description": "Quote the best route and output for an exact input amount",
        "schema": {
            "type": "object",
            "properties": {
                "token_in": {"type": "string"},
                "token_out": {"type": "string"},
                "amount_in": AMOUNT_SCHEMA,
                "path": _PATH_SCHEMA,
                "account": {
                    "type": "string",
                    "description": "Signer account used to resolve its fee tier",
                },
                "max_hops": {"type": "integer", "default": 3},
            },
            "required": ["token_in", "token_out", "amount_in"],
        },
        "handler": dex_quote_exact_in,
    },
    {
        "name": "dex_quote_exact_out",
        "description": "Quote the least input required for a desired output amount",
        "schema": {
            "type": "object",
            "properties": {
                "token_in": {"type": "string"},
                "token_out": {"type": "string"},
                "amount_out": AMOUNT_SCHEMA,
                "path": _PATH_SCHEMA,
                "account": {
                    "type": "string",
                    "description": "Signer account used to resolve its fee tier",
                },
                "max_hops": {"type": "integer", "default": 3},
            },
            "required": ["token_in", "token_out", "amount_out"],
        },
        "handler": dex_quote_exact_out,
    },
    {
        "name": "dex_plan_swap",
        "description": "Issue a single-use DEX swap plan with fresh quote, exact calls, digest, and expiry",
        "schema": {
            "type": "object",
            "properties": {
                "token_in": {"type": "string"},
                "token_out": {"type": "string"},
                "amount": AMOUNT_SCHEMA,
                "account": {"type": "string"},
                "recipient": {"type": "string"},
                "mode": {
                    "type": "string",
                    "enum": ["exact_in", "exact_out"],
                    "default": "exact_in",
                },
                "path": _PATH_SCHEMA,
                "slippage_bps": {"type": "integer", "default": 100},
                "deadline_minutes": {"type": "number", "default": 5},
                "fee_on_transfer": {
                    "type": "string",
                    "enum": ["auto", "plain", "supporting"],
                    "default": "auto",
                },
                "max_hops": {"type": "integer", "default": 3},
            },
            "required": ["token_in", "token_out", "amount", "account", "recipient"],
        },
        "handler": dex_plan_swap,
    },
    _submit_spec(dex_submit_swap, "dex_plan_swap"),
    {
        "name": "dex_plan_add_liquidity",
        "description": "Issue a single-use addLiquidity plan with exact calls, digest, and expiry",
        "schema": {
            "type": "object",
            "properties": {
                "token_a": {"type": "string"},
                "token_b": {"type": "string"},
                "amount_a_desired": AMOUNT_SCHEMA,
                "amount_b_desired": AMOUNT_SCHEMA,
                "account": {"type": "string"},
                "recipient": {"type": "string"},
                "slippage_bps": {"type": "integer", "default": 100},
                "deadline_minutes": {"type": "number", "default": 10},
            },
            "required": [
                "token_a",
                "token_b",
                "amount_a_desired",
                "amount_b_desired",
                "account",
                "recipient",
            ],
        },
        "handler": dex_plan_add_liquidity,
    },
    _submit_spec(dex_submit_add_liquidity, "dex_plan_add_liquidity"),
    {
        "name": "dex_plan_remove_liquidity",
        "description": "Issue a single-use removeLiquidity plan with exact calls, digest, and expiry",
        "schema": {
            "type": "object",
            "properties": {
                "token_a": {"type": "string"},
                "token_b": {"type": "string"},
                "liquidity": AMOUNT_SCHEMA,
                "account": {"type": "string"},
                "recipient": {"type": "string"},
                "slippage_bps": {"type": "integer", "default": 100},
                "deadline_minutes": {"type": "number", "default": 10},
            },
            "required": ["token_a", "token_b", "liquidity", "account", "recipient"],
        },
        "handler": dex_plan_remove_liquidity,
    },
    _submit_spec(dex_submit_remove_liquidity, "dex_plan_remove_liquidity"),
    {
        "name": "dex_wait_live_event",
        "description": (
            "Wait for low-latency finalized DEX events over the node WebSocket without BDS; "
            "non-durable, so use dex_list_events for replay"
        ),
        "schema": {
            "type": "object",
            "properties": {
                "contract": {"type": "string"},
                "event": {"type": "string"},
                "timeout_seconds": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "maximum": 120,
                    "default": 30,
                },
                "max_events": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 1,
                },
                "tx_hash": {"type": "string"},
                "signer": {"type": "string"},
                "caller": {"type": "string"},
            },
            "required": ["contract", "event"],
        },
        "handler": dex_wait_live_event,
    },
    {
        "name": "dex_list_events",
        "description": "List indexed canonical DEX or bound LP-token events with a restart-safe cursor",
        "schema": {
            "type": "object",
            "properties": {
                "contract": {"type": "string"},
                "event": {"type": "string"},
                "limit": {"type": "integer", "default": 100},
                "after_id": {"type": ["integer", "string"]},
            },
            "required": [],
        },
        "handler": dex_list_events,
    },
    {
        "name": "dex_market_history",
        "description": "Get indexed pool fills and OHLCV by two token contracts, in either order",
        "schema": {
            "type": "object",
            "properties": {
                "token_a": {"type": "string"},
                "token_b": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50},
                "after": {"type": "string", "description": "Previous trade pageInfo.endCursor"},
                "start": {"type": "string", "description": "Inclusive ISO-8601 time for fills"},
                "end": {"type": "string", "description": "Exclusive ISO-8601 time for fills"},
                "interval_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 604800,
                    "default": 60,
                },
                "candle_before": {"type": "string", "description": "Previous candles.nextBefore"},
            },
            "required": ["token_a", "token_b"],
        },
        "handler": dex_market_history,
    },
]
