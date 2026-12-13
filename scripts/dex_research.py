"""Export a public, single-pool DEX snapshot without a wallet or model dependency."""

import argparse
import asyncio
import json
from datetime import UTC, datetime

import dex_tools
from serialization import normalize_for_transport


def _last_fill(market, quote, now):
    if market is None:
        return None, None
    pair = quote["path"][0]
    tokens = {quote["token_in"], quote["token_out"]}
    if int(market["pairId"]) != pair or {market["token0"], market["token1"]} != tokens:
        raise ValueError("Indexed market does not match the quoted pool")
    fills = market["trades"]["nodes"]
    if not fills:
        return market["indexedHeight"], None
    age = (now - datetime.fromisoformat(fills[0]["blockTime"])).total_seconds()
    if age < 0:
        raise ValueError("Indexed fill is in the future")
    return market["indexedHeight"], age


async def snapshot(token_in, token_out, amount_in, pair_id, *, now=None):
    """Use only the requested pool. History is optional and may lag the quote."""
    quote = await dex_tools.dex_quote_exact_in(token_in, token_out, amount_in, path=[pair_id])
    if "hops" not in quote:
        raise ValueError("Unable to quote this pair and amount")
    history = await dex_tools.dex_market_history(token_in, token_out, limit=1)
    now = now or datetime.now(UTC)
    height, age = _last_fill(history.get("market"), quote, now)
    hop = quote["hops"][0]
    fields = (
        "pair_id",
        "token_in",
        "token_out",
        "reserve_in",
        "reserve_out",
        "amount_in",
        "amount_out",
    )
    return normalize_for_transport(
        {
            "as_of": now.isoformat(),
            **{key: hop[key] for key in fields},
            "price_impact_bps": quote["price_impact_bps"],
            "fee_bps": quote["fee_bps"],
            "indexed_height": height,
            "last_trade_age_seconds": age,
        }
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("token_in")
    parser.add_argument("token_out")
    parser.add_argument("amount_in")
    parser.add_argument("pair_id", type=int)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(snapshot(**vars(args))), indent=2))


if __name__ == "__main__":
    main()
