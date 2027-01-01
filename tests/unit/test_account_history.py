"""Parity of primary and fallback account reads."""

from unittest.mock import AsyncMock

import pytest

import xian_server as server

ACCOUNT = " team/include_zero=true "


async def test_exact_balance_and_reward_keys_reach_the_primary_index(monkeypatch):
    async def balance(self, address, contract):
        return 7 if address == ACCOUNT else 3

    async def balances(self, address, **kwargs):
        return {"address": address, "total": 1}

    async def rewards(self, recipient_key):
        return {"recipient_key": recipient_key}

    monkeypatch.setattr(server.XianAsync, "get_balance", balance)
    monkeypatch.setattr(server.XianAsync, "get_token_balances", balances)
    monkeypatch.setattr(server.XianAsync, "get_developer_rewards", rewards)
    result = await server.get_balance(ACCOUNT)
    assert result["address"] == ACCOUNT
    assert result["balance"] == 7
    assert (await server.get_token_balances(ACCOUNT))["address"] == ACCOUNT
    assert (await server.get_developer_rewards(ACCOUNT))["recipient_key"] == ACCOUNT


def page(nodes, cursor=None):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}


async def test_token_fallback_counts_all_filtered_pages_before_applying_the_offset(monkeypatch):
    suffix = f".balances:{ACCOUNT}"
    requests = []

    async def fetch(query, variables):
        requests.append(variables)
        if variables.get("after") is None:
            return {
                "allStates": page(
                    [
                        {"key": "con_first" + suffix, "value": "3"},
                        {"key": "con_zero" + suffix, "value": {"__fixed__": "0"}},
                    ],
                    "more",
                )
            }
        return {
            "allStates": page(
                [
                    {"key": "currency" + suffix, "value": "7"},
                    {"key": "other" + suffix, "value": "9"},
                ]
            )
        }

    monkeypatch.setattr(server.XianAsync, "get_token_balances", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(server, "fetch_graphql", fetch)
    result = await server.get_token_balances(ACCOUNT, limit=1, offset=1)
    assert result["total"] == 3
    assert [row["balance"] for row in result["items"]] == ["7"]
    assert requests == [{"suffix": suffix, "after": None}, {"suffix": suffix, "after": "more"}]


async def test_developer_reward_fallback_counts_each_source_in_one_transaction(monkeypatch):
    def reward(contract, value):
        return {
            "txHash": "tx",
            "sourceContract": contract,
            "value": value,
            "blockHeight": "100",
            "createdAt": "2026-05-21T14:00:00+00:00",
        }

    async def fetch(query, variables):
        if 'type: "developer_reward"' not in query or variables["key"] != ACCOUNT:
            return {"allRewards": page([])}
        if variables.get("after") is None:
            return {"allRewards": page([reward("con_parent", "9007199254740993")], "more")}
        return {"allRewards": page([reward("con_child", "0.000000000000000000000000000001")])}

    monkeypatch.setattr(server, "_call_indexed_read", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(server, "fetch_graphql", fetch)
    result = await server.get_developer_rewards(ACCOUNT)
    assert result["recipient_key"] == ACCOUNT
    assert result["total_rewards"] == "9007199254740993.000000000000000000000000000001"
    assert result["reward_count"] == 2
    assert result["tx_count"] == 1
    assert result["contract_count"] == 2
    assert result["first_block_height"] == result["last_block_height"] == 100


async def test_invalid_reward_cannot_be_reported_as_a_zero_total(monkeypatch):
    bad = {"allRewards": page([{"value": "bad"}])}
    monkeypatch.setattr(server, "_call_indexed_read", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(server, "fetch_graphql", AsyncMock(return_value=bad))
    assert "Error getting developer rewards" in await server.get_developer_rewards(ACCOUNT)


@pytest.mark.parametrize("options", [{"limit": 1.5}, {"offset": True}])
async def test_balance_page_refuses_non_integer_options_before_reading(monkeypatch, options):
    request = AsyncMock(return_value={"items": []})
    monkeypatch.setattr(server.XianAsync, "get_token_balances", request)
    assert "integer" in await server.get_token_balances(ACCOUNT, **options)
    request.assert_not_awaited()


async def test_large_token_balance_stays_exact_in_the_fallback(monkeypatch):
    amount = "9007199254740993"
    nodes = [{"key": f"currency.balances:{ACCOUNT}", "value": {"__big_int__": amount}}]
    monkeypatch.setattr(server.XianAsync, "get_token_balances", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(server, "fetch_graphql", AsyncMock(return_value={"allStates": page(nodes)}))
    result = await server.get_token_balances(ACCOUNT)
    assert result["items"][0]["balance"] == amount


async def test_reward_intervals_are_chronological_without_a_transaction(monkeypatch):
    nodes = [
        {"blockHeight": "99", "value": "3", "createdAt": "2026-05-21T14:00:00.500Z"},
        {"blockHeight": "98", "value": "2", "createdAt": "2026-05-21T14:00:00Z"},
    ]
    monkeypatch.setattr(server, "_call_indexed_read", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(
        server, "fetch_graphql", AsyncMock(return_value={"allRewards": page(nodes)})
    )
    result = await server.get_developer_rewards(ACCOUNT)
    assert result["total_rewards"] == "5"
    assert result["tx_count"] == result["contract_count"] == 0
    assert (result["first_block_height"], result["last_block_height"]) == (98, 99)
    assert result["first_reward_at"] == "2026-05-21T14:00:00Z"
    assert result["last_reward_at"] == "2026-05-21T14:00:00.500Z"
