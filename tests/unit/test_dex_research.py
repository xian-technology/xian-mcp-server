from datetime import UTC, datetime

import pytest

import dex_tools
from scripts.dex_research import snapshot

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)


@pytest.fixture
def market(monkeypatch):
    async def call(contract, function, **kwargs):
        if function == "get_metadata":
            return {"precision": 8}
        if (contract, function) == ("con_dex", "getTradeFeeBps"):
            return 30
        assert (contract, function, kwargs) == ("con_pairs", "getPoolSnapshot", {"pair": 7})
        return dict(
            token0="con_usd",
            token1="currency",
            reserve0="2000",
            reserve1="1000",
            totalSupply="10",
            blockTimestampLast=None,
            creationTime=None,
        )

    data = {
        "pairId": "7",
        "token0": "con_usd",
        "token1": "currency",
        "indexedHeight": "123",
        "trades": {"nodes": [{"blockTime": "2026-12-14T12:59:30+01:00", "txHash": "private"}]},
    }

    async def graphql(query, variables):
        assert (variables["a"], variables["b"], variables["limit"]) == ("currency", "con_usd", 1)
        return {"dexMarket": data}

    monkeypatch.setattr(dex_tools, "_call", call)
    monkeypatch.setattr(dex_tools, "fetch_graphql", graphql)
    return data


async def read():
    return await snapshot("currency", "con_usd", "100", 7, now=NOW)


async def test_direct_quote_and_last_indexed_trade(market):
    result = await read()
    assert result == {
        "as_of": NOW.isoformat(),
        "pair_id": 7,
        "token_in": "currency",
        "token_out": "con_usd",
        "amount_in": "100",
        "amount_out": "181.32217877",
        "fee_bps": 30,
        "price_impact_bps": "933.8910615",
        "reserve_in": "1000",
        "reserve_out": "2000",
        "indexed_height": "123",
        "last_trade_age_seconds": 30,
    }


@pytest.mark.parametrize("reason", ["empty", "no_market", "unavailable"])
async def test_absence_does_not_invent_activity(market, monkeypatch, reason):
    market["trades"]["nodes"] = []
    if reason != "empty":

        async def fetch(*args):
            if reason == "unavailable":
                raise OSError("private endpoint")
            return {"dexMarket": None}

        monkeypatch.setattr(dex_tools, "fetch_graphql", fetch)
    result = await read()
    assert result["last_trade_age_seconds"] is None
    assert result["indexed_height"] == ("123" if reason == "empty" else None)
    assert "private" not in str(result)


@pytest.mark.parametrize("field,value", [("pairId", 8), ("token0", "other")])
async def test_refuse_wrong_market(market, field, value):
    market[field] = value
    with pytest.raises(ValueError, match="market"):
        await read()


async def test_refuse_future_fill(market):
    market["trades"]["nodes"][0]["blockTime"] = "2026-12-14T12:00:01Z"
    with pytest.raises(ValueError, match="future"):
        await read()


async def test_refuse_invalid_quote(market):
    with pytest.raises(ValueError, match="quote"):
        await snapshot("currency", "con_usd", "0", 7)


@pytest.mark.parametrize("time,age", [("12:00:00", 0), ("11:54:59.500", 300.5)])
async def test_exact_freshness_boundary(market, time, age):
    market["trades"]["nodes"][0]["blockTime"] = f"2026-12-14T{time}Z"
    assert (await read())["last_trade_age_seconds"] == age


def test_command_exports_json(market, monkeypatch, capsys):
    import json

    from scripts.dex_research import main

    monkeypatch.setattr("sys.argv", ["dex_research", "currency", "con_usd", "100", "7"])
    market["trades"]["nodes"] = []
    main()
    assert json.loads(capsys.readouterr().out)["amount_out"] == "181.32217877"
