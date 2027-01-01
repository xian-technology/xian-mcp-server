from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from xian_py import Wallet
from xian_py.exception import RpcError, TransportError, TxTimeoutError
from xian_py.models import TransactionSubmission
from xian_runtime_types.decimal import ContractingDecimal

import dex_tools
from dex_plan_registry import PlanRegistry, PlanRegistryError
from http_server import HTTP_TOKEN_ENV, create_app
from serialization import normalize_for_transport
from tests.shared import TEST_ADDRESS, TEST_PRIVATE_KEY, TEST_TX_HASH
from tool_policy import MODE_ENV

PAIRS = [
    {
        "pair_id": 1,
        "token0": "token_a",
        "token1": "token_b",
        "reserve0": 1000.0,
        "reserve1": 1000.0,
        "total_supply": 100.0,
        "lp_token": "lp_ab",
        "block_timestamp_last": None,
        "creation_time": None,
    },
    {
        "pair_id": 2,
        "token0": "token_b",
        "token1": "token_c",
        "reserve0": 1000.0,
        "reserve1": 2000.0,
        "total_supply": 200.0,
        "lp_token": "lp_bc",
        "block_timestamp_last": None,
        "creation_time": None,
    },
]


@pytest.fixture(autouse=True)
def isolated_plan_registry(monkeypatch):
    registry = PlanRegistry()
    monkeypatch.setattr(dex_tools, "PLAN_REGISTRY", registry)
    return registry


def _submission(tx_hash, *, admission="accepted", finalized=True, success=True, message=None):
    return TransactionSubmission.from_dict(
        {
            "submitted": True,
            "admission": admission,
            "finalized": finalized,
            "tx_hash": tx_hash,
            "mode": "checktx",
            "message": message,
            "receipt": (
                {"tx_hash": tx_hash, "success": success, "message": message} if finalized else None
            ),
        }
    )


def _pool_fields(pair_id):
    pair = PAIRS[pair_id - 1]
    return {
        "token0": pair["token0"],
        "token1": pair["token1"],
        "reserve0": str(pair["reserve0"]),
        "reserve1": str(pair["reserve1"]),
        "totalSupply": str(pair["total_supply"]),
        "lpToken": pair["lp_token"],
        "blockTimestampLast": pair["block_timestamp_last"],
        "creationTime": pair["creation_time"],
    }


@pytest.fixture
def quote_chain(monkeypatch):
    reads = []

    async def state(contract, variable, *keys):
        assert contract == "con_pairs"
        reads.append((variable, *keys))
        if variable == "pairs_num":
            return len(PAIRS)
        pair_id, field = keys
        return _pool_fields(pair_id)[field]

    async def fee_bps(account: str):
        assert account == TEST_ADDRESS
        return 30

    async def precision(token: str):
        return None

    async def router(contract: str, function: str, **kwargs: Any):
        if (contract, function) == ("con_pairs", "pairFor"):
            reads.append(("pairFor", kwargs["tokenA"], kwargs["tokenB"]))
            return 1
        if (contract, function) == ("con_pairs", "getPoolSnapshot"):
            pair_id = kwargs["pair"]
            reads.append(("snapshot", pair_id))
            if pair_id > len(PAIRS):
                return None
            return _pool_fields(pair_id)
        assert (contract, function) == ("con_dex", "getAmountIn")
        multiplier = Decimal(10_000 - kwargs["feeBps"]) / 10_000
        out = Decimal(str(kwargs["amountOut"]))
        reserve_in = Decimal(str(kwargs["reserveIn"]))
        reserve_out = Decimal(str(kwargs["reserveOut"]))
        return ContractingDecimal(reserve_in * out / ((reserve_out - out) * multiplier))

    monkeypatch.setattr(dex_tools, "_state", state)
    monkeypatch.setattr(dex_tools, "_fee_bps", fee_bps)
    monkeypatch.setattr(dex_tools, "_token_precision", precision)
    monkeypatch.setattr(dex_tools, "_call", router)
    return reads


@pytest.mark.parametrize("path", [[], [1.5], [True], "1"])
async def test_invalid_explicit_path_does_not_quote_a_different_route(quote_chain, path):
    result = await dex_tools.dex_quote_exact_in(
        "token_a", "token_b", "5", path=path, account=TEST_ADDRESS
    )
    assert result["ok"] is False
    assert "path" in result["error"].lower()
    assert quote_chain == []


@pytest.fixture
def triangle(quote_chain, monkeypatch):
    direct = {**PAIRS[0], "pair_id": 3, "token1": "token_c"}
    monkeypatch.setattr(__name__ + ".PAIRS", [*PAIRS, direct])

    async def flags(tokens):
        return dict.fromkeys(tokens, False)

    async def allowance(token, account, spender):
        return Decimal(0)

    monkeypatch.setattr(dex_tools, "_fee_flags", flags)
    monkeypatch.setattr(dex_tools, "_allowance", allowance)
    return quote_chain


@pytest.mark.parametrize("path", [[1, 2, 3, 1], [1, 2, 2], [1, 2, 3, "1"]])
@pytest.mark.parametrize(
    "operation",
    [dex_tools.dex_quote_exact_in, dex_tools.dex_quote_exact_out, dex_tools.dex_plan_swap],
)
async def test_repeated_pool_rejected_before_fetching_reserves(triangle, path, operation):
    options = {"recipient": TEST_ADDRESS} if operation is dex_tools.dex_plan_swap else {}
    result = await operation("token_a", "token_b", "5", path=path, account=TEST_ADDRESS, **options)
    assert result["ok"] is False
    assert "repeat" in result["error"].lower()
    assert triangle == []


async def test_explicit_cycle_through_distinct_pools_can_be_planned(triangle):
    path = [1, 2, 3]
    plan = await dex_tools.dex_plan_swap(
        "token_a", "token_a", 5, TEST_ADDRESS, TEST_ADDRESS, path=path
    )
    assert plan["route"]["tokens"] == ["token_a", "token_b", "token_c", "token_a"]
    assert plan["call"]["kwargs"]["path"] == path
    assert triangle == [("snapshot", pair) for pair in path]


async def test_cycle_requires_an_explicit_path(quote_chain):
    result = await dex_tools.dex_quote_exact_in("token_a", "token_a", 5)
    assert "explicit path" in result["error"]
    assert quote_chain == []


async def test_automatic_routes_respect_the_hop_limit(quote_chain):
    result = await dex_tools.dex_quote_exact_in("token_a", "token_c", 5, max_hops=6)
    assert "Max hops" in result["error"]
    assert quote_chain == []
    result = await dex_tools.dex_quote_exact_in("token_a", "token_c", 5, max_hops=1)
    assert "No liquid route" in result["error"]


@pytest.mark.parametrize("tokens", [(" ", "token_b"), ("token_a", "")])
async def test_explicit_path_requires_both_tokens(quote_chain, tokens):
    result = await dex_tools.dex_quote_exact_in(*tokens, 5, path=[1])
    assert "non-empty" in result["error"]
    assert quote_chain == []


async def test_dex_list_does_not_truncate_fractional_offsets(quote_chain):
    result = await dex_tools.dex_list_pairs(offset=0.5)
    assert result["ok"] is False
    assert "Offset" in result["error"]
    assert quote_chain == []


async def test_explicit_route_only_reads_its_pairs_above_discovery_cap(quote_chain, monkeypatch):
    monkeypatch.setattr(dex_tools, "MAX_ROUTE_PAIRS", 1)
    quote = await dex_tools.dex_quote_exact_in(
        "token_b", "token_c", "5", path=[2], account=TEST_ADDRESS
    )
    assert quote["path"] == [2]
    assert quote["amount_out"] > 0
    assert quote_chain == [("snapshot", 2)]
    automatic = await dex_tools.dex_quote_exact_in("token_b", "token_c", "5", account=TEST_ADDRESS)
    assert "explicit path" in automatic["error"]


async def test_automatic_routes_pick_best_price_in_both_directions(quote_chain, monkeypatch):
    # The direct pool is less liquid in the output token than the two-hop route.
    direct = {**PAIRS[0], "pair_id": 3, "token1": "token_c", "reserve1": 500}
    monkeypatch.setattr(__name__ + ".PAIRS", [*PAIRS, direct])
    monkeypatch.setattr(dex_tools, "MAX_ROUTE_PAIRS", 3)
    for quote in (dex_tools.dex_quote_exact_in, dex_tools.dex_quote_exact_out):
        result = await quote("token_a", "token_c", "0.5", account=TEST_ADDRESS, max_hops=5)
        assert result["path"] == [1, 2]
        assert result["route_candidates_considered"] == 2

        one_hop = await quote("token_a", "token_c", "0.5", account=TEST_ADDRESS, max_hops=1)
        assert one_hop["path"] == [3]
        assert one_hop["route_candidates_considered"] == 1


async def test_direct_trade_reads_only_the_requested_pool_once(quote_chain):
    bounds = await dex_tools.helper_trade_bounds(
        side="sell",
        sell_token="token_a",
        buy_token="token_b",
        amount=Decimal("3"),
        slippage_percent=Decimal("1"),
        account=TEST_ADDRESS,
    )
    assert bounds["bound_name"] == "min_out"
    assert bounds["bound"] > 0
    assert quote_chain == [("pairFor", "token_a", "token_b"), ("snapshot", 1)]


async def test_pair_lookup_preserves_snapshot_fields_and_lp_binding(quote_chain):
    result = await dex_tools.dex_get_pair(pair_id=1)
    assert normalize_for_transport(result) == {
        "found": True,
        "pair": {**PAIRS[0], "reserve0": "1000", "reserve1": "1000", "total_supply": "100"},
    }
    assert quote_chain == [("snapshot", 1), ("pairs", 1, "lpToken")]
    assert await dex_tools.dex_get_pair(pair_id=99) == {"found": False, "pair": None}


@pytest.mark.parametrize("token", ["token_a", "token_b"])
async def test_exact_in_rejects_zero_after_token_rounding(quote_chain, monkeypatch, token):
    async def precision(name):
        return 0 if name == token else None

    monkeypatch.setattr(dex_tools, "_token_precision", precision)
    result = await dex_tools.dex_quote_exact_in(
        "token_a", "token_b", "0.5", path=[1], account=TEST_ADDRESS
    )
    assert result["ok"] is False
    assert token in result["error"]


@pytest.mark.asyncio
async def test_exact_out_quote_is_the_routers_own_minimal_input(quote_chain, monkeypatch):
    # The router's getAmountIn is the exact inverse of its swap; a locally
    # recomputed inverse can be a few 1e-30 units short, so a zero-slippage
    # bound built from it reverts on-chain.
    calls = []
    router_input = ContractingDecimal("111.445447453240842747299123567622")
    call = dex_tools._call

    async def router(contract: str, function: str, **kwargs: Any):
        if contract == "con_pairs":
            return await call(contract, function, **kwargs)
        calls.append((contract, function, kwargs))
        return router_input

    monkeypatch.setattr(dex_tools, "_call", router)
    quote = await dex_tools.dex_quote_exact_out(
        "token_a", "token_b", "100", path=[1], account=TEST_ADDRESS
    )

    assert quote["amount_in"] == router_input
    assert calls == [
        (
            "con_dex",
            "getAmountIn",
            {
                "amountOut": ContractingDecimal("100"),
                "reserveIn": ContractingDecimal("1000"),
                "reserveOut": ContractingDecimal("1000"),
                "feeBps": 30,
                "tokenIn": "token_a",
                "tokenOut": "token_b",
            },
        )
    ]


@pytest.mark.asyncio
async def test_exact_out_quote_chains_hops_and_reports_price_impact(quote_chain):
    quote = await dex_tools.dex_quote_exact_out(
        "token_a", "token_c", "100", path=[1, 2], account=TEST_ADDRESS
    )

    first, second = quote["hops"]
    assert second["amount_out"] == ContractingDecimal("100") == quote["amount_out"]
    assert first["amount_out"] == second["amount_in"]
    assert first["amount_in"] == quote["amount_in"] == quote["amounts"][0]
    assert quote["amounts"] == [first["amount_in"], first["amount_out"], second["amount_out"]]
    # Mid price: 100 token_c costs 50 token_b, which costs 50 token_a.
    assert quote["mid_price_input"] == ContractingDecimal("50")
    expected_impact = 1 - ContractingDecimal("50") / quote["amount_in"]
    assert quote["price_impact"] == expected_impact
    assert quote["price_impact_bps"] == expected_impact * 10_000
    assert 0 < quote["price_impact"] < 1


@pytest.mark.asyncio
async def test_exact_in_and_out_quotes_select_structured_route(quote_chain):
    exact_in = await dex_tools.dex_quote_exact_in("token_a", "token_c", 100, account=TEST_ADDRESS)
    assert exact_in["path"] == [1, 2]
    assert exact_in["token_out"] == "token_c"
    assert exact_in["amount_out"] > 0
    assert exact_in["fee_bps"] == 30
    assert len(exact_in["hops"]) == 2
    assert exact_in["price_impact_bps"] > 0

    exact_out = await dex_tools.dex_quote_exact_out("token_a", "token_c", 100, account=TEST_ADDRESS)
    assert exact_out["path"] == [1, 2]
    assert exact_out["amount_in"] > 0
    assert "no exact-output entrypoint" in exact_out["warnings"][0]


@pytest.mark.asyncio
async def test_swap_plan_contains_exact_approval_and_supporting_call(monkeypatch):
    async def quote(**kwargs):
        return {
            "token_in": "token_a",
            "token_out": "token_b",
            "path": [1],
            "amount_in": 10.0,
            "amount_out": 9.0,
            "hops": [{"pair_id": 1, "token_in": "token_a", "token_out": "token_b"}],
            "fee_bps": 30,
            "price_impact": 0.01,
            "price_impact_bps": 100.0,
            "warnings": [],
        }

    async def flags(tokens):
        return {"token_a": True, "token_b": False}

    async def allowance(token, account, spender):
        return dex_tools.Decimal(0)

    monkeypatch.setattr(dex_tools, "_quote", quote)
    monkeypatch.setattr(dex_tools, "_fee_flags", flags)
    monkeypatch.setattr(dex_tools, "_allowance", allowance)

    plan = await dex_tools.dex_plan_swap(
        "token_a",
        "token_b",
        10,
        TEST_ADDRESS,
        TEST_ADDRESS,
        slippage_bps=100,
    )
    assert plan["operation"] == "swap_exact_in"
    assert plan["amounts"]["minimum_output"] == "8.91"
    assert plan["approvals"][0]["kwargs"] == {"amount": {"__fixed__": "10"}, "to": "con_dex"}
    assert plan["call"]["function"] == ("swapExactTokenForTokenSupportingFeeOnTransferTokens")
    assert plan["call"]["kwargs"]["deadline"] == plan["deadline"]["absolute"]
    assert plan["plan_id"]
    assert plan["plan_digest"].startswith("sha256:")
    assert datetime.fromisoformat(plan["issued_at"]) < datetime.fromisoformat(plan["expires_at"])
    canonical_plan = {
        key: value
        for key, value in plan.items()
        if key not in {"plan_id", "plan_digest", "issued_at", "expires_at"}
    }
    canonical_bytes = json.dumps(
        canonical_plan,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    assert plan["plan_digest"] == f"sha256:{hashlib.sha256(canonical_bytes).hexdigest()}"


@pytest.mark.asyncio
async def test_liquidity_plans_match_router_and_lp_semantics(monkeypatch):
    async def pair_for(token_a, token_b):
        return PAIRS[0]

    async def call(contract, function, **kwargs):
        assert function == "registeredLpTokenFor"
        return "lp_ab"

    async def allowance(token, account, spender):
        return dex_tools.Decimal(0)

    async def flags(tokens):
        return {token: False for token in tokens}

    monkeypatch.setattr(dex_tools, "_pair_for_tokens", pair_for)
    monkeypatch.setattr(dex_tools, "_call", call)
    monkeypatch.setattr(dex_tools, "_allowance", allowance)
    monkeypatch.setattr(dex_tools, "_fee_flags", flags)

    add = await dex_tools.dex_plan_add_liquidity(
        "token_a", "token_b", 10, 20, TEST_ADDRESS, TEST_ADDRESS
    )
    assert [call["contract"] for call in add["approvals"]] == ["token_a", "token_b"]
    assert add["call"]["function"] == "addLiquidity"
    assert add["amounts"]["expected_b"] == "10"
    assert add["call"]["kwargs"]["lpToken"] == "lp_ab"

    remove = await dex_tools.dex_plan_remove_liquidity(
        "token_a", "token_b", 10, TEST_ADDRESS, TEST_ADDRESS
    )
    assert remove["approvals"][0]["contract"] == "lp_ab"
    assert remove["call"]["function"] == "removeLiquidity"
    assert remove["amounts"]["expected_a"] == "100"
    assert remove["amounts"]["expected_b"] == "100"


@pytest.fixture
def plannable(quote_chain, monkeypatch):
    """Plan every kind of trade offline; signing or sending anything fails the test."""

    async def pair_for(token_a, token_b):
        return PAIRS[0]

    read = dex_tools._call

    async def call(contract, function, **kwargs):
        if function == "registeredLpTokenFor":
            return "lp_ab"
        return await read(contract, function, **kwargs)

    async def allowance(token, account, spender):
        return dex_tools.Decimal(0)

    async def flags(tokens):
        return {token: False for token in tokens}

    def wallet(*_args):
        raise AssertionError("the plan reached the signer")

    monkeypatch.setattr(dex_tools, "_pair_for_tokens", pair_for)
    monkeypatch.setattr(dex_tools, "_call", call)
    monkeypatch.setattr(dex_tools, "_allowance", allowance)
    monkeypatch.setattr(dex_tools, "_fee_flags", flags)
    monkeypatch.setattr(dex_tools, "transaction_wallet", wallet)

    tokens = {"account": TEST_ADDRESS, "recipient": TEST_ADDRESS}
    swap = {"token_in": "token_a", "token_out": "token_b", **tokens}
    pair = {"token_a": "token_a", "token_b": "token_b", **tokens}

    async def plan(kind):
        if kind == "add":
            return await dex_tools.dex_plan_add_liquidity(
                amount_a_desired=10, amount_b_desired=20, **pair
            )
        if kind == "remove":
            return await dex_tools.dex_plan_remove_liquidity(liquidity=10, **pair)
        return await dex_tools.dex_plan_swap(amount=10, mode=kind, **swap)

    return plan


SUBMITTERS = {
    "exact_in": dex_tools.dex_submit_swap,
    "exact_out": dex_tools.dex_submit_swap,
    "add": dex_tools.dex_submit_add_liquidity,
    "remove": dex_tools.dex_submit_remove_liquidity,
}
CONFIRMED = {
    "exact_in": {"token_in": "src", "amount_in": "amountIn", "minimum_output": "amountOutMin"},
    "exact_out": {"token_in": "src", "amount_in": "amountIn", "minimum_output": "amountOutMin"},
    "add": {
        "token_a": "tokenA",
        "amount_a_desired": "amountADesired",
        "minimum_a": "amountAMin",
        "token_b": "tokenB",
        "amount_b_desired": "amountBDesired",
        "minimum_b": "amountBMin",
    },
    "remove": {
        "liquidity": "liquidity",
        "token_a": "tokenA",
        "minimum_a": "amountAMin",
        "token_b": "tokenB",
        "minimum_b": "amountBMin",
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", SUBMITTERS)
async def test_plan_names_what_the_signed_call_spends_and_guarantees(plannable, kind):
    plan = await plannable(kind)
    signed = plan["call"]["kwargs"]
    expected = {"recipient": signed["to"]}
    for name, argument in CONFIRMED[kind].items():
        value = signed[argument]
        expected[name] = value["__fixed__"] if isinstance(value, dict) else value
    if kind in {"exact_in", "exact_out"}:
        expected["token_out"] = "token_b"
    assert plan["confirm"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", SUBMITTERS)
async def test_submit_refuses_anything_that_differs_from_the_plan(plannable, kind):
    fields = (await plannable(kind))["confirm"]
    for name in fields:
        plan = await plannable(kind)
        changed = {**plan["confirm"], name: "1" if name[:5] in {"amoun", "minim", "liqui"} else "x"}
        result = await SUBMITTERS[kind](TEST_PRIVATE_KEY, plan["plan_id"], **changed)
        assert result["ok"] is False
        assert f"{name} is {plan['confirm'][name]!r} in the plan" in result["error"]
        assert "transactions" not in result


@pytest.mark.asyncio
async def test_submit_compares_amounts_by_value(plannable):
    plan = await plannable("exact_in")
    same = {**plan["confirm"], "amount_in": "10.0"}
    result = await dex_tools.dex_submit_swap(TEST_PRIVATE_KEY, plan["plan_id"], **same)
    assert "reached the signer" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("slippage_bps", [10_000, 10_001])
@pytest.mark.parametrize(
    "planner,amounts",
    [
        (dex_tools.dex_plan_swap, {"token_in": "token_a", "token_out": "token_b", "amount": 10}),
        (
            dex_tools.dex_plan_add_liquidity,
            {
                "token_a": "token_a",
                "token_b": "token_b",
                "amount_a_desired": 10,
                "amount_b_desired": 10,
            },
        ),
        (
            dex_tools.dex_plan_remove_liquidity,
            {"token_a": "token_a", "token_b": "token_b", "liquidity": 10},
        ),
    ],
)
async def test_plans_refuse_a_slippage_that_guarantees_nothing(
    plannable, planner, amounts, slippage_bps
):
    result = await planner(
        account=TEST_ADDRESS, recipient=TEST_ADDRESS, slippage_bps=slippage_bps, **amounts
    )
    assert result["ok"] is False
    assert "Slippage must be at least 0 and below 100 percent" in result["error"]


@pytest.mark.asyncio
async def test_submit_swap_simulates_and_submits_whitelisted_plan(monkeypatch):
    sent: list[tuple[str, str, dict[str, Any]]] = []

    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send_tx(self, contract, function, kwargs, *, mode, wait_for_tx):
            assert mode == "checktx"
            assert wait_for_tx is True
            sent.append((contract, function, kwargs))
            return _submission(f"tx-{len(sent)}")

    async def simulate(node_url, payload, *, vm_profile):
        assert vm_profile == "xian_vm_v2"
        return {"success": True, "function": payload["function"]}

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    monkeypatch.setattr(dex_tools, "simulate_tx_async", simulate)
    account = Wallet(TEST_PRIVATE_KEY).public_key
    assert account == TEST_ADDRESS
    plan = {
        "plan_version": 2,
        "operation": "swap_exact_in",
        "network": {"chain_id": dex_tools.CHAIN_ID},
        "account": account,
        "recipient": account,
        "confirm": {
            "recipient": account,
            "token_in": "token_a",
            "amount_in": "10",
            "token_out": "token_b",
            "minimum_output": "9",
        },
        "deadline": {
            "absolute": {"__time__": [2099, 1, 1, 0, 0, 0, 0]},
            "iso": "2099-01-01T00:00:00+00:00",
        },
        "calls": [
            {
                "kind": "approval",
                "contract": "token_a",
                "function": "approve",
                "kwargs": {"amount": {"__fixed__": "10"}, "to": "con_dex"},
            },
            {
                "kind": "action",
                "contract": "con_dex",
                "function": "swapExactTokenForToken",
                "kwargs": {
                    "amountIn": {"__fixed__": "10"},
                    "to": account,
                    "deadline": {"__time__": [2099, 1, 1, 0, 0, 0, 0]},
                },
            },
        ],
    }
    issued = dex_tools.PLAN_REGISTRY.issue(plan)
    issued["calls"][1]["kwargs"]["amountIn"] = 999_999.0
    result = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert result["simulated"] is True
    assert result["plan_digest"] == issued["plan_digest"]
    assert result["plan_status"] == "consumed"
    assert len(result["simulations"]) == 2
    assert [item[1] for item in sent] == ["approve", "swapExactTokenForToken"]
    assert sent[-1][2]["amountIn"] == {"__fixed__": "10"}
    assert result["final_transaction"]["tx_hash"] == "tx-2"

    replay = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert replay["ok"] is False
    assert "already consumed" in replay["error"]
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_plan_id_is_single_use_across_concurrent_submitters(monkeypatch):
    sent: list[str] = []

    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send_tx(self, contract, function, kwargs, *, mode, wait_for_tx):
            sent.append(function)
            await asyncio.sleep(0)
            return _submission("only-once")

    async def simulate(node_url, payload, *, vm_profile):
        assert vm_profile == "xian_vm_v2"
        return {"status": 0}

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    monkeypatch.setattr(dex_tools, "simulate_tx_async", simulate)
    plan = _server_swap_plan()
    issued = dex_tools.PLAN_REGISTRY.issue(plan)
    results = await asyncio.gather(
        dex_tools.dex_submit_swap(TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]),
        dex_tools.dex_submit_swap(TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]),
    )
    assert sum(result.get("plan_status") == "consumed" for result in results) == 1
    assert sum(result.get("ok") is False for result in results) == 1
    assert sent == ["swapExactTokenForToken"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("router_submission", "error"),
    [
        (None, "router unavailable"),
        (
            _submission(None, admission="rejected", finalized=False, message="CheckTx refused"),
            "CheckTx refused",
        ),
        (
            _submission("router-committed", success=False, message="reverted"),
            "reverted",
        ),
    ],
)
async def test_partial_multi_call_failure_invalidates_plan(monkeypatch, router_submission, error):
    sent: list[str] = []
    approval = _submission("approval-committed", admission="unknown")

    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send_tx(self, contract, function, kwargs, *, mode, wait_for_tx):
            sent.append(function)
            if len(sent) == 2:
                if router_submission is None:
                    raise RuntimeError("router unavailable")
                return router_submission
            return approval

    async def simulate(node_url, payload, *, vm_profile):
        assert vm_profile == "xian_vm_v2"
        return {"status": 0}

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    monkeypatch.setattr(dex_tools, "simulate_tx_async", simulate)
    plan = _server_swap_plan(with_approval=True)
    issued = dex_tools.PLAN_REGISTRY.issue(plan)
    failed = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert failed["ok"] is False
    assert error in failed["error"]
    expected_transactions = [normalize_for_transport(approval)]
    if router_submission is not None:
        expected_transactions.append(normalize_for_transport(router_submission))
    assert failed["transactions"] == expected_transactions
    assert sent == ["approve", "swapExactTokenForToken"]

    replay = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert replay["ok"] is False
    assert "already consumed" in replay["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "tx_hash"),
    [
        (None, TEST_TX_HASH),
        (TxTimeoutError, TEST_TX_HASH),
        (TransportError, TEST_TX_HASH),
        (RpcError, TEST_TX_HASH),
        (TransportError, "not-a-hash"),
        (RpcError, None),
    ],
)
async def test_unfinalized_approval_stops_plan_before_swap(monkeypatch, failure, tx_hash):
    sent = []

    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send_tx(self, contract, function, kwargs, *, mode, wait_for_tx):
            sent.append(function)
            if failure:
                raise failure("Approval outcome unknown", details={"tx_hash": tx_hash})
            return _submission(TEST_TX_HASH, admission="unknown", finalized=False)

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    issued = dex_tools.PLAN_REGISTRY.issue(_server_swap_plan(with_approval=True))
    result = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], simulate=False, **issued["confirm"]
    )

    assert result["ok"] is False
    if failure is None:
        assert result["transactions"][0]["tx_hash"] == TEST_TX_HASH
    elif tx_hash == TEST_TX_HASH:
        assert result["pending_tx_hash"] == TEST_TX_HASH
    else:
        assert "pending_tx_hash" not in result
    assert sent == ["approve"]


def _server_swap_plan(*, with_approval: bool = False) -> dict[str, Any]:
    deadline = {"__time__": [2099, 1, 1, 0, 0, 0, 0]}
    calls: list[dict[str, Any]] = []
    if with_approval:
        calls.append(
            {
                "kind": "approval",
                "contract": "token_a",
                "function": "approve",
                "kwargs": {"amount": {"__fixed__": "10"}, "to": "con_dex"},
            }
        )
    calls.append(
        {
            "kind": "action",
            "contract": "con_dex",
            "function": "swapExactTokenForToken",
            "kwargs": {"amountIn": {"__fixed__": "10"}, "to": TEST_ADDRESS, "deadline": deadline},
        }
    )
    return {
        "plan_version": 2,
        "operation": "swap_exact_in",
        "network": {"chain_id": dex_tools.CHAIN_ID},
        "account": TEST_ADDRESS,
        "recipient": TEST_ADDRESS,
        "confirm": {
            "recipient": TEST_ADDRESS,
            "token_in": "token_a",
            "amount_in": "10",
            "token_out": "token_b",
            "minimum_output": "9",
        },
        "deadline": {"absolute": deadline, "iso": "2099-01-01T00:00:00+00:00"},
        "calls": calls,
    }


def test_registry_expiry_capacity_and_opaque_failure():
    now = datetime(2030, 1, 1, tzinfo=UTC)

    def clock():
        return now

    registry = PlanRegistry(ttl_seconds=30, max_entries=1, clock=clock)
    first = registry.issue(_server_swap_plan())
    second = registry.issue(_server_swap_plan())
    with pytest.raises(PlanRegistryError, match="Unknown, expired"):
        registry.claim(first["plan_id"])
    assert registry.claim(second["plan_id"]).plan_digest == second["plan_digest"]

    expiring = registry.issue(_server_swap_plan())
    now += timedelta(seconds=31)
    with pytest.raises(PlanRegistryError, match="Unknown, expired"):
        registry.claim(expiring["plan_id"])
    with pytest.raises(PlanRegistryError, match="Unknown, expired"):
        registry.claim("tampered-plan-id")


@pytest.mark.asyncio
async def test_submitter_consumes_plans_that_fail_binding_checks():
    wrong_chain = _server_swap_plan()
    wrong_chain["network"]["chain_id"] = "different-local-chain"
    issued = dex_tools.PLAN_REGISTRY.issue(wrong_chain)
    result = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert result["ok"] is False
    assert "chain_id" in result["error"]
    replay = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert "already consumed" in replay["error"]

    wrong_operation = _server_swap_plan()
    wrong_operation["operation"] = "add_liquidity"
    issued = dex_tools.PLAN_REGISTRY.issue(wrong_operation)
    result = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert result["ok"] is False
    assert "not valid for this submit tool" in result["error"]

    wrong_account = _server_swap_plan()
    wrong_account["account"] = "not-the-signing-account"
    issued = dex_tools.PLAN_REGISTRY.issue(wrong_account)
    result = await dex_tools.dex_submit_swap(
        TEST_PRIVATE_KEY, issued["plan_id"], **issued["confirm"]
    )
    assert result["ok"] is False
    assert "does not match the signing wallet" in result["error"]

    expired = _server_swap_plan()
    expired_deadline = {"__time__": [2020, 1, 1, 0, 0, 0, 0]}
    expired["deadline"] = {
        "absolute": expired_deadline,
        "iso": "2020-01-01T00:00:00+00:00",
    }
    expired["calls"][-1]["kwargs"]["deadline"] = expired_deadline
    with pytest.raises(ValueError, match="deadline has expired"):
        dex_tools._validate_plan(expired, {"swap_exact_in"})


@pytest.mark.asyncio
async def test_dex_events_report_unavailable_index_as_structured_json(monkeypatch):
    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def list_events(self, *args, **kwargs):
            raise RuntimeError("index unavailable")

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    result = await dex_tools.dex_list_events(contract="con_pairs", event="Swap", limit=5)
    assert result["available"] is False
    assert result["items"] == []
    assert result["warnings"]


@pytest.mark.asyncio
async def test_dex_event_pages_preserve_the_cursor_on_partial_failure(monkeypatch):
    class FakeXian:
        fail_swaps = False

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def list_events(self, contract, event, *, limit, offset, after_id):
            if event == "Swap" and self.fail_swaps:
                raise RuntimeError("temporary failure")
            ids = {"Swap": [101, 104], "Sync": [102, 103]}.get(event, [])
            page = ids[::-1] if after_id is None else [i for i in ids if i > after_id]
            return [{"id": i} for i in page[:limit]]

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    newest = await dex_tools.dex_list_events(contract="con_pairs", limit=2)
    assert [item["id"] for item in newest["items"]] == [104, 103]

    FakeXian.fail_swaps = True
    partial = await dex_tools.dex_list_events(contract="con_pairs", limit=2, after_id=100)
    assert partial["warnings"]
    assert partial["next_after_id"] == 100

    FakeXian.fail_swaps = False
    retry = await dex_tools.dex_list_events(
        contract="con_pairs", limit=2, after_id=partial["next_after_id"]
    )
    assert [item["id"] for item in retry["items"]] == [101, 102]
    assert retry["next_after_id"] == 102


@pytest.mark.asyncio
async def test_dex_wait_live_event_uses_websocket_without_bds_and_filters(monkeypatch):
    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def watch_live_events(self, contract, event):
            assert (contract, event) == ("con_pairs", "Swap")
            yield {
                "tx_hash": "OTHER",
                "contract": contract,
                "event": event,
                "signer": TEST_ADDRESS,
            }
            yield {
                "tx_hash": "abc123",
                "block_height": 42,
                "contract": contract,
                "event": event,
                "signer": TEST_ADDRESS,
            }

        async def list_events(self, *args, **kwargs):
            raise AssertionError("live waits must not use the BDS event index")

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    result = await dex_tools.dex_wait_live_event(
        contract="con_pairs",
        event="Swap",
        timeout_seconds=1,
        tx_hash="ABC123",
        signer=TEST_ADDRESS,
    )

    assert result["delivery"] == "node_websocket"
    assert result["bds_required"] is False
    assert result["durable"] is False
    assert result["timed_out"] is False
    assert result["count"] == 1
    assert result["items"][0]["tx_hash"] == "abc123"


@pytest.mark.asyncio
async def test_dex_wait_live_event_returns_partial_batch_on_timeout(monkeypatch):
    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def watch_live_events(self, contract, event):
            yield {"tx_hash": "first", "contract": contract, "event": event}
            await asyncio.Event().wait()

    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    result = await dex_tools.dex_wait_live_event(
        contract="con_pairs",
        event="Swap",
        timeout_seconds=0.01,
        max_events=2,
    )

    assert result["timed_out"] is True
    assert result["count"] == 1
    assert result["items"][0]["tx_hash"] == "first"


@pytest.mark.asyncio
async def test_dex_wait_live_event_validates_source_and_bounds():
    missing = await dex_tools.dex_wait_live_event(contract="con_pairs", event="")
    assert missing["ok"] is False

    unknown = await dex_tools.dex_wait_live_event(contract="con_pairs", event="Transfer")
    assert unknown["ok"] is False

    excessive = await dex_tools.dex_wait_live_event(
        contract="con_pairs", event="Swap", timeout_seconds=121
    )
    assert excessive["ok"] is False


def test_http_catalog_exposes_read_planners_and_gates_submitters(monkeypatch):
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv(HTTP_TOKEN_ENV, raising=False)
    client = TestClient(create_app())
    names = {tool["name"] for tool in client.get("/tools").json()}
    assert "dex_quote_exact_in" in names
    assert "dex_plan_add_liquidity" in names
    assert "dex_submit_swap" not in names

    rejected = client.post(
        "/tools/dex_submit_swap", json={"private_key": "x", "plan_id": "not-issued"}
    )
    assert rejected.status_code == 403

    monkeypatch.setenv(MODE_ENV, "local")
    monkeypatch.setenv(HTTP_TOKEN_ENV, "dev-secret")
    enabled = TestClient(create_app()).get("/tools", headers={"Authorization": "Bearer dev-secret"})
    enabled_names = {tool["name"] for tool in enabled.json()}
    assert {
        "dex_submit_swap",
        "dex_submit_add_liquidity",
        "dex_submit_remove_liquidity",
    } <= enabled_names
    submit_schema = next(
        tool["parameters"] for tool in enabled.json() if tool["name"] == "dex_submit_swap"
    )
    assert submit_schema["required"] == [
        "plan_id",
        "recipient",
        "token_in",
        "amount_in",
        "token_out",
        "minimum_output",
    ]
    assert "plan" not in submit_schema["properties"]
    caller_supplied_plan = TestClient(create_app()).post(
        "/tools/dex_submit_swap",
        headers={"Authorization": "Bearer dev-secret"},
        json={"private_key": "x", "plan": {}},
    )
    assert caller_supplied_plan.status_code == 422


def test_http_plan_id_round_trip_and_replay_rejection(monkeypatch):
    async def quote(**kwargs):
        return {
            "token_in": "token_a",
            "token_out": "token_b",
            "path": [1],
            "amount_in": 1.0,
            "amount_out": 0.9,
            "hops": [{"pair_id": 1, "token_in": "token_a", "token_out": "token_b"}],
            "fee_bps": 30,
            "price_impact": 0.01,
            "price_impact_bps": 100.0,
            "warnings": [],
        }

    async def flags(tokens):
        return {token: False for token in tokens}

    async def allowance(token, account, spender):
        return dex_tools.Decimal(100)

    class FakeXian:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send_tx(self, contract, function, kwargs, *, mode, wait_for_tx):
            return _submission("http-plan-id")

    async def simulate(node_url, payload, *, vm_profile):
        assert vm_profile == "xian_vm_v2"
        return {"status": 0}

    monkeypatch.setattr(dex_tools, "_quote", quote)
    monkeypatch.setattr(dex_tools, "_fee_flags", flags)
    monkeypatch.setattr(dex_tools, "_allowance", allowance)
    monkeypatch.setattr(dex_tools, "XianAsync", FakeXian)
    monkeypatch.setattr(dex_tools, "simulate_tx_async", simulate)
    monkeypatch.setenv(MODE_ENV, "local")
    monkeypatch.setenv(HTTP_TOKEN_ENV, "dev-secret")
    client = TestClient(create_app())
    headers = {"Authorization": "Bearer dev-secret"}

    planned = client.post(
        "/tools/dex_plan_swap",
        headers=headers,
        json={
            "token_in": "token_a",
            "token_out": "token_b",
            "amount": 1,
            "account": TEST_ADDRESS,
            "recipient": TEST_ADDRESS,
        },
    )
    assert planned.status_code == 200
    plan = planned.json()["result"]
    submitted = client.post(
        "/tools/dex_submit_swap",
        headers=headers,
        json={"private_key": TEST_PRIVATE_KEY, "plan_id": plan["plan_id"], **plan["confirm"]},
    )
    assert submitted.status_code == 200
    assert submitted.json()["result"]["final_transaction"]["tx_hash"] == "http-plan-id"
    replay = client.post(
        "/tools/dex_submit_swap",
        headers=headers,
        json={"private_key": TEST_PRIVATE_KEY, "plan_id": plan["plan_id"], **plan["confirm"]},
    )
    assert replay.json()["result"]["ok"] is False


@pytest.mark.asyncio
async def test_plan_preserves_amount_beyond_binary64_and_python_decimal_context(
    quote_chain, monkeypatch
):
    async def flags(tokens):
        return {token: False for token in tokens}

    async def allowance(*_args):
        return 0

    monkeypatch.setattr(dex_tools, "_fee_flags", flags)
    monkeypatch.setattr(dex_tools, "_allowance", allowance)
    quantity = "9007199254740993.000000000000000000000000000001"
    plan = await dex_tools.dex_plan_swap("token_a", "token_b", quantity, TEST_ADDRESS, TEST_ADDRESS)
    expected = {"__fixed__": quantity}
    assert plan["calls"][0]["kwargs"]["amount"] == expected
    assert plan["calls"][1]["kwargs"]["amountIn"] == expected
    assert plan["amounts"]["requested"] == quantity
    assert plan["amounts"]["minimum_output"] == plan["call"]["kwargs"]["amountOutMin"]["__fixed__"]
