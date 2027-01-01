#!/usr/bin/env python3


import json
from base64 import b64encode
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from xian_py.exception import AbciError
from xian_py.models import BdsStatus, TransactionReceipt, TransactionSubmission
from xian_py.transaction import create_tx, prepare_transaction
from xian_py.wallet import Wallet, verify_msg
from xian_runtime_types.collections import ContractingFrozenSet, ContractingSet

import dex_tools
import xian_server
from serialization import normalize_for_transport
from tests.shared import (
    TEST_DEX_BASE,
    TEST_DEX_TOKEN,
    TEST_MESSAGE,
    TEST_MNEMONIC,
    TEST_PRIVATE_KEY,
    TEST_RECEIVER_PRIVATE_KEY,
    TEST_RECEIVER_PUBLIC_KEY,
    TEST_SENDER_PRIVATE_KEY,
    TEST_SENDER_PUBLIC_KEY,
)
from xian_server import (
    buy_on_dex,
    create_hd_wallet,
    create_hd_wallet_from_mnemonic,
    create_wallet,
    create_wallet_from_private_key,
    decrypt_message,
    encrypt_message,
    format_success_response,
    get_balance,
    get_bds_status,
    get_block,
    get_block_by_hash,
    get_contract_source,
    get_developer_rewards,
    get_dex_price,
    get_events_for_tx,
    get_indexed_tx,
    get_state_for_block,
    get_state_for_tx,
    get_state_history,
    get_token_balances,
    get_token_contract_by_symbol,
    get_token_data_by_contract,
    list_blocks,
    list_events,
    list_txs_by_contract,
    list_txs_by_sender,
    list_txs_for_block,
    sell_on_dex,
    send_tokens,
    send_transaction,
    sign_message,
    verify_signature,
)


def _fixed_trade_bounds(monkeypatch, *, max_input="2", min_out="0.5"):
    async def bounds(*, side, **kwargs):
        if side == "buy":
            return {
                "bound_name": "max_input",
                "bound": Decimal(max_input),
                "quoted_input": Decimal("1.9"),
            }
        return {"bound_name": "min_out", "bound": Decimal(min_out), "quoted_output": Decimal("0.6")}

    monkeypatch.setattr(dex_tools, "helper_trade_bounds", bounds)


@dataclass(frozen=True)
class _TokenBalance:
    contract: str
    balance: str | None
    name: str | None
    symbol: str | None
    logo_url: str | None
    last_tx_hash: str | None
    last_block_height: int | None
    updated_at: str | None

    @classmethod
    def from_dict(cls, raw: dict) -> "_TokenBalance":
        return cls(
            contract=str(raw.get("contract", "")),
            balance=None if raw.get("balance") is None else str(raw["balance"]),
            name=raw.get("name"),
            symbol=raw.get("symbol"),
            logo_url=raw.get("logo_url"),
            last_tx_hash=raw.get("last_tx_hash"),
            last_block_height=raw.get("last_block_height"),
            updated_at=raw.get("updated_at"),
        )


@dataclass(frozen=True)
class TokenBalancePage:
    available: bool
    address: str | None
    total: int
    limit: int
    offset: int
    items: list[_TokenBalance]

    @classmethod
    def from_dict(cls, raw: dict) -> "TokenBalancePage":
        items = [
            _TokenBalance.from_dict(item) for item in raw.get("items", []) if isinstance(item, dict)
        ]
        return cls(
            available=bool(raw.get("available", False)),
            address=raw.get("address"),
            total=int(raw.get("total", len(items))),
            limit=int(raw.get("limit", len(items))),
            offset=int(raw.get("offset", 0)),
            items=items,
        )


@dataclass(frozen=True)
class _TokenContract:
    contract: str
    symbol: str

    @classmethod
    def from_dict(cls, raw: dict) -> "_TokenContract":
        return cls(
            contract=str(raw.get("contract", "")),
            symbol=str(raw.get("symbol", "")),
        )


@dataclass(frozen=True)
class TokenContractPage:
    available: bool
    total: int
    limit: int
    offset: int
    items: list[_TokenContract]

    @classmethod
    def from_dict(cls, raw: dict) -> "TokenContractPage":
        items = [
            _TokenContract.from_dict(item)
            for item in raw.get("items", [])
            if isinstance(item, dict)
        ]
        return cls(
            available=bool(raw.get("available", False)),
            total=int(raw.get("total", len(items))),
            limit=int(raw.get("limit", len(items))),
            offset=int(raw.get("offset", 0)),
            items=items,
        )


class TestWalletCreation:
    @pytest.mark.asyncio
    async def test_create_wallet(self):
        result = await create_wallet()

        assert isinstance(result, dict)
        assert "public_key" in result
        assert "private_key" in result
        assert len(result["private_key"]) == 64
        assert len(result["public_key"]) == 64

    @pytest.mark.asyncio
    async def test_create_wallet_from_private_key(self):
        result = await create_wallet_from_private_key(TEST_PRIVATE_KEY)

        assert isinstance(result, dict)
        assert result["private_key"] == TEST_PRIVATE_KEY

    @pytest.mark.asyncio
    async def test_create_wallet_from_invalid_private_key(self):
        result = await create_wallet_from_private_key("invalid_key")

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_create_hd_wallet(self):
        result = await create_hd_wallet()

        assert isinstance(result, dict)
        assert "mnemonic" in result
        assert "xian_public_key" in result
        assert "xian_private_key" in result
        assert "eth_public_key" in result
        assert "eth_private_key" in result
        assert len(result["mnemonic"].split()) in [12, 24]

    @pytest.mark.asyncio
    async def test_create_hd_wallet_from_mnemonic(self):
        result = await create_hd_wallet_from_mnemonic(TEST_MNEMONIC)

        assert isinstance(result, dict)
        assert result["mnemonic"] == TEST_MNEMONIC


class TestInputValidation:
    @pytest.mark.asyncio
    async def test_get_balance_missing_address(self):
        result = await get_balance("")

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_get_token_balances_missing_address(self):
        result = await get_token_balances("")

        assert result == "❌ Error: Address is required"

    @pytest.mark.asyncio
    async def test_send_transaction_missing_params(self):
        result = await send_transaction()

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_send_tokens_missing_params(self):
        result = await send_tokens()

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_encrypt_decrypt_missing_params(self):
        result = await encrypt_message()

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_get_token_contract_by_symbol_empty(self):
        result = await get_token_contract_by_symbol("")

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_get_token_data_by_contract_empty(self):
        result = await get_token_data_by_contract("")

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_buy_on_dex_missing_params(self):
        result = await buy_on_dex()

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_buy_on_dex_invalid_amount(self):
        result = await buy_on_dex(
            private_key=TEST_PRIVATE_KEY,
            buy_token=TEST_DEX_TOKEN,
            sell_token=TEST_DEX_BASE,
            amount=0,
        )

        assert result == "❌ Error: Amount must be positive"

    @pytest.mark.asyncio
    async def test_sell_on_dex_missing_params(self):
        result = await sell_on_dex()

        assert isinstance(result, str)
        assert result.startswith("❌")

    @pytest.mark.asyncio
    async def test_sell_on_dex_invalid_amount(self):
        result = await sell_on_dex(
            private_key=TEST_PRIVATE_KEY,
            sell_token=TEST_DEX_TOKEN,
            buy_token=TEST_DEX_BASE,
            amount=-1,
        )

        assert result == "❌ Error: Amount must be positive"


class TestTokenGraphQL:
    @pytest.mark.asyncio
    async def test_get_token_contract_by_symbol_prefers_bds(self, monkeypatch):
        async def fake_bds_get_tokens():
            return [
                {
                    "token_contract": "currency",
                    "token_symbol": "XIAN",
                }
            ]

        async def fake_fetch_graphql(*_args, **_kwargs):
            raise AssertionError("GraphQL should not be used when BDS is available")

        monkeypatch.setattr(xian_server, "_bds_get_tokens", fake_bds_get_tokens)
        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await get_token_contract_by_symbol("xian")

        assert result == {"token_contracts": ["currency"], "count": 1}

    @pytest.mark.asyncio
    async def test_get_token_contract_by_symbol_uses_metadata_state(self, monkeypatch):
        async def fake_bds_get_tokens():
            raise RuntimeError("BDS unavailable")

        async def fake_fetch_graphql(query, **_kwargs):
            assert ".metadata:token_symbol" in query
            assert "allContracts" not in query
            assert "xsc0001" not in query
            assert _kwargs["variables"] == {"after": None}
            return {
                "tokenSymbols": {
                    "nodes": [
                        {
                            "key": "currency.metadata:token_symbol",
                            "value": "XIAN",
                        }
                    ],
                    "pageInfo": {"hasNextPage": False, "endCursor": "currency"},
                }
            }

        monkeypatch.setattr(xian_server, "_bds_get_tokens", fake_bds_get_tokens)
        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await get_token_contract_by_symbol("xian")

        assert result == {"token_contracts": ["currency"], "count": 1}

    @pytest.mark.asyncio
    async def test_get_token_data_by_contract_prefers_bds(self, monkeypatch):
        async def fake_bds_get_token_data(contract):
            assert contract == "currency"
            return {
                "tokenStates": {
                    "nodes": [
                        {
                            "key": "currency.metadata:token_symbol",
                            "value": "XIAN",
                            "updatedAt": None,
                        }
                    ]
                }
            }

        async def fake_fetch_graphql(*_args, **_kwargs):
            raise AssertionError("GraphQL should not be used when BDS is available")

        monkeypatch.setattr(
            xian_server,
            "_bds_get_token_data",
            fake_bds_get_token_data,
        )
        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await get_token_data_by_contract("currency")

        assert result["tokenStates"]["nodes"][0]["value"] == "XIAN"

    @pytest.mark.asyncio
    async def test_get_token_data_by_contract_uses_current_state_field(self, monkeypatch):
        async def fake_bds_get_token_data(_contract):
            raise RuntimeError("BDS unavailable")

        async def fake_fetch_graphql(query, variables=None, **_kwargs):
            assert "updatedAt" in query
            assert "updated\n" not in query
            assert variables["symbol"] == "currency.metadata:token_symbol"
            return {
                "tokenStates": {
                    "nodes": [
                        {
                            "key": "currency.metadata:token_symbol",
                            "value": "XIAN",
                            "updatedAt": "2026-05-21T14:00:00+00:00",
                        }
                    ]
                }
            }

        monkeypatch.setattr(
            xian_server,
            "_bds_get_token_data",
            fake_bds_get_token_data,
        )
        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await get_token_data_by_contract("currency")

        assert result["tokenStates"]["nodes"][0]["updatedAt"].startswith("2026-")

    @pytest.mark.asyncio
    async def test_token_data_reads_the_factory_operator_variable(self, monkeypatch):
        # Factory tokens keep the operator in a variable and refuse
        # metadata["operator"]; older XSC tokens keep it in metadata.
        state = {
            ("con_fac", "operator", None): "operator-key",
            ("con_fac", "metadata", "token_symbol"): "FAC",
        }

        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_state(self, contract, variable, key=None):
                return state.get((contract, variable, key))

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)
        result = await xian_server._bds_get_token_data("con_fac")
        values = {node["key"]: node["value"] for node in result["tokenStates"]["nodes"]}
        assert values == {
            "con_fac.operator": "operator-key",
            "con_fac.metadata:token_symbol": "FAC",
        }

        captured = {}

        async def fake_bds_get_token_data(_contract):
            raise RuntimeError("BDS unavailable")

        async def fake_fetch_graphql(query, variables=None, **_kwargs):
            captured.update(variables)
            assert "{ key: { equalTo: $operatorVar } }" in query and "first: 6" in query
            return {"tokenStates": {"nodes": []}}

        monkeypatch.setattr(xian_server, "_bds_get_token_data", fake_bds_get_token_data)
        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)
        await get_token_data_by_contract("con_fac")
        assert captured["operatorVar"] == "con_fac.operator"
        assert captured["operator"] == "con_fac.metadata:operator"

    @pytest.mark.asyncio
    async def test_bds_get_tokens_pages_contracts(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_token_contracts(self, *, limit, offset):
                assert limit == 1
                if offset == 0:
                    return TokenContractPage.from_dict(
                        {
                            "available": True,
                            "items": [
                                {
                                    "contract": "currency",
                                    "symbol": "xian",
                                }
                            ],
                            "total": 2,
                            "limit": limit,
                            "offset": offset,
                        }
                    )
                return TokenContractPage.from_dict(
                    {
                        "available": True,
                        "items": [
                            {
                                "contract": "con_demo_token",
                                "symbol": "demo",
                            }
                        ],
                        "total": 2,
                        "limit": limit,
                        "offset": offset,
                    }
                )

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await xian_server._bds_get_tokens(page_size=1)

        assert result == [
            {
                "token_contract": "currency",
                "token_symbol": "XIAN",
            },
            {
                "token_contract": "con_demo_token",
                "token_symbol": "DEMO",
            },
        ]

    @pytest.mark.asyncio
    async def test_bds_get_tokens_supports_older_sdk_abci_fallback(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def _abci_query_value(self, path):
                assert path == "/token_contracts/limit=1000/offset=0"
                return {
                    "available": True,
                    "items": [
                        {
                            "contract": "con_demo_token",
                            "symbol": '"demo"',
                        }
                    ],
                    "total": 1,
                    "limit": 1000,
                    "offset": 0,
                }

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await xian_server._bds_get_tokens()

        assert result == [
            {
                "token_contract": "con_demo_token",
                "token_symbol": "DEMO",
            }
        ]

    @pytest.mark.asyncio
    async def test_bds_get_token_data_reads_metadata_state(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_state(self, contract, variable, *keys):
                assert contract == "currency"
                values = {
                    ("metadata", "token_symbol"): "XIAN",
                    ("metadata", "token_name"): "Xian",
                }
                return values.get((variable, *keys))

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await xian_server._bds_get_token_data("currency")

        nodes = result["tokenStates"]["nodes"]
        assert {
            "key": "currency.metadata:token_symbol",
            "value": "XIAN",
            "updatedAt": None,
        } in nodes
        assert {
            "key": "currency.metadata:token_name",
            "value": "Xian",
            "updatedAt": None,
        } in nodes

    @pytest.mark.asyncio
    async def test_graphql_token_balances_decode_fixed_values(self, monkeypatch):
        async def fake_fetch_graphql(query, variables=None, **_kwargs):
            assert "updatedAt" in query
            assert variables == {"suffix": ".balances:wallet123", "after": None}
            return {
                "allStates": {
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [
                        {
                            "key": "currency.balances:wallet123",
                            "value": {"__fixed__": "12.5"},
                            "updatedAt": "2026-05-21T14:00:00+00:00",
                        },
                        {
                            "key": "con_zero.balances:wallet123",
                            "value": {"__fixed__": "0"},
                            "updatedAt": "2026-05-21T14:00:01+00:00",
                        },
                    ],
                }
            }

        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await xian_server._graphql_get_token_balances(
            "wallet123",
            limit=10,
            offset=0,
            include_zero=False,
        )

        assert result["total"] == 1
        assert result["items"][0]["contract"] == "currency"
        assert result["items"][0]["balance"] == "12.5"


class TestCryptography:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("message", [" hello ", "\nhello\n", " café ☃\n"])
    async def test_sign_message_preserves_exact_text(self, message):
        signature = (await sign_message(TEST_PRIVATE_KEY, message))["signature"]
        assert await verify_signature(TEST_SENDER_PUBLIC_KEY, message, signature) is True
        assert await verify_signature(TEST_SENDER_PUBLIC_KEY, message.strip(), signature) is False

    @pytest.mark.asyncio
    async def test_sign_message(self):
        result = await sign_message(TEST_PRIVATE_KEY, TEST_MESSAGE)

        assert isinstance(result, dict)
        assert "signature" in result
        assert len(result["signature"]) > 0

    @pytest.mark.asyncio
    async def test_a_signed_message_cannot_be_used_as_a_transaction(self):
        payload = {
            "chain_id": xian_server.CHAIN_ID,
            "contract": "currency",
            "function": "transfer",
            "kwargs": {"amount": 7, "to": "ab" * 32},
            "nonce": 0,
            "sender": TEST_SENDER_PUBLIC_KEY,
            "chi_supplied": 600,
        }
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        signed_message = (await sign_message(TEST_PRIVATE_KEY, text))["signature"]
        assert (
            signed_message != create_tx(payload, Wallet(TEST_PRIVATE_KEY))["metadata"]["signature"]
        )
        assert await verify_signature(TEST_SENDER_PUBLIC_KEY, text, signed_message) is True

    @pytest.mark.asyncio
    async def test_a_message_is_signed_the_way_the_xian_wallets_sign_it(self):
        signature = (await sign_message(TEST_PRIVATE_KEY, "snowman ☃"))["signature"]
        text = (
            f"\x19Xian Signed Message:\n1\nchain-id:{len(xian_server.CHAIN_ID)}:"
            f"{xian_server.CHAIN_ID}\naccount:64:{TEST_SENDER_PUBLIC_KEY}\nmessage:11:snowman ☃"
        )
        assert verify_msg(TEST_SENDER_PUBLIC_KEY, text, signature) is True

    @pytest.mark.asyncio
    async def test_verify_signature(self):
        signature = (await sign_message(TEST_PRIVATE_KEY, TEST_MESSAGE))["signature"]
        result = await verify_signature(
            TEST_SENDER_PUBLIC_KEY,
            TEST_MESSAGE,
            signature,
        )

        assert result is True

    @pytest.mark.asyncio
    async def test_verify_invalid_signature(self):
        result = await verify_signature(
            TEST_SENDER_PUBLIC_KEY,
            TEST_MESSAGE,
            "invalid_signature",
        )

        if isinstance(result, str):
            assert result.startswith("❌")
        else:
            assert result is False

    @pytest.mark.asyncio
    async def test_encrypt_message(self):
        result = await encrypt_message(
            TEST_SENDER_PRIVATE_KEY,
            TEST_RECEIVER_PUBLIC_KEY,
            TEST_MESSAGE,
        )

        assert isinstance(result, dict)
        assert "encrypted_message" in result
        assert "sender_public_key" in result
        assert "receiver_public_key" in result

    @pytest.mark.asyncio
    async def test_decrypt_message(self):
        encrypted_msg = (
            await encrypt_message(
                TEST_SENDER_PRIVATE_KEY,
                TEST_RECEIVER_PUBLIC_KEY,
                TEST_MESSAGE,
            )
        )["encrypted_message"]

        result = await decrypt_message(
            TEST_RECEIVER_PRIVATE_KEY,
            TEST_SENDER_PUBLIC_KEY,
            encrypted_msg,
        )

        assert isinstance(result, dict)
        assert result["decrypted_message"] == TEST_MESSAGE


class TestCompatibilityRegressions:
    @pytest.mark.asyncio
    async def test_get_contract_source_uses_current_sdk_signature(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_contract_source(self, contract_name):
                return f"source for {contract_name}"

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await get_contract_source("currency")

        assert result == {
            "contract_name": "currency",
            "source": "source for currency",
        }

    @pytest.mark.asyncio
    async def test_get_contract_source_falls_back_to_graphql(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_contract_source(self, contract_name):
                assert contract_name == "currency"
                return None

        async def fake_graphql_source(contract_name):
            assert contract_name == "currency"
            return "indexed source"

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)
        monkeypatch.setattr(
            xian_server,
            "_graphql_get_contract_source",
            fake_graphql_source,
        )

        result = await get_contract_source("currency")

        assert result == {
            "contract_name": "currency",
            "source": "indexed source",
        }

    @pytest.mark.asyncio
    async def test_graphql_contract_source_uses_current_schema(self, monkeypatch):
        async def fake_fetch_graphql(query, variables=None, **_kwargs):
            assert "source" in query
            assert "code" not in query
            assert variables == {"name": "currency"}
            return {"contractByName": {"source": "contract source"}}

        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        assert await xian_server._graphql_get_contract_source("currency") == ("contract source")

    @pytest.mark.asyncio
    async def test_graphql_state_changes_use_current_schema(self, monkeypatch):
        async def fake_fetch_graphql(query, variables=None, **_kwargs):
            assert "newValue" in query
            assert "createdAt" in query
            assert "CHANGE_ID_DESC" in query
            assert "CREATED_DESC" not in query
            assert variables == {
                "condition": {"key": "currency.balances:alice"},
                "limit": 1,
                "offset": 0,
            }
            return {
                "allStateChanges": {
                    "nodes": [
                        {
                            "key": "currency.balances:alice",
                            "newValue": "5",
                            "txHash": "tx-1",
                            "createdAt": "2026-05-21T14:00:00+00:00",
                            "transactionByTxHash": {"blockHeight": "100"},
                        }
                    ]
                }
            }

        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await xian_server._graphql_get_state_changes(
            condition={"key": "currency.balances:alice"},
            limit=1,
        )

        assert result == [
            {
                "key": "currency.balances:alice",
                "value": "5",
                "tx_hash": "tx-1",
                "block_height": 100,
                "created": "2026-05-21T14:00:00+00:00",
            }
        ]

    @pytest.mark.asyncio
    async def test_graphql_state_for_block_reads_each_bounded_page(self, monkeypatch):
        cursors = []

        async def fake_fetch_graphql(query, variables):
            assert "first: 500" in query
            assert variables["filter"] == {
                "blockByBlockHeight": {"blockHash": {"equalTo": "block-100"}}
            }
            cursors.append(variables["after"])
            first_page = variables["after"] is None
            return {
                "allStateChanges": {
                    "nodes": [{"key": "first" if first_page else "second", "blockHeight": "100"}],
                    "pageInfo": {
                        "hasNextPage": first_page,
                        "endCursor": "next" if first_page else "done",
                    },
                }
            }

        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)
        rows = await xian_server._graphql_get_state_for_block("block-100")
        assert [(row["key"], row["block_height"]) for row in rows] == [
            ("first", 100),
            ("second", 100),
        ]
        assert cursors == [None, "next"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cursor,more",
        [
            ("first", True),
            ("second", True),
            ("", True),
            (7, True),
            ("third", 0),
            ("third", "false"),
        ],
    )
    async def test_graphql_state_stops_before_revisiting_a_cursor(self, monkeypatch, cursor, more):
        pages = [("first", True), ("second", True), (cursor, more)]

        async def fetch(query, variables):
            token, has_next = pages.pop(0)
            return {
                "allStateChanges": {
                    "pageInfo": {"hasNextPage": has_next, "endCursor": token},
                    "nodes": [{"key": "balance", "blockHeight": "20"}],
                }
            }

        monkeypatch.setattr(xian_server, "fetch_graphql", fetch)
        with pytest.raises(ValueError, match="cursor"):
            await xian_server._graphql_get_state_for_block("block-20")

    @pytest.mark.asyncio
    async def test_graphql_developer_rewards_use_current_schema(self, monkeypatch):
        async def fake_fetch_graphql(query, variables=None, **_kwargs):
            assert "recipientKey" in query
            assert "ROW_ID_ASC" in query
            assert "createdAt" in query
            assert "CREATED_ASC" not in query
            assert variables == {"key": "dev-key", "after": None}
            return {
                "allRewards": {
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [
                        {
                            "txHash": "tx-1",
                            "value": "9007199254740993.000000000000000000000000000001",
                            "createdAt": "2026-05-21T14:00:00+00:00",
                            "blockHeight": "100",
                            "sourceContract": "currency",
                        }
                    ],
                }
            }

        monkeypatch.setattr(xian_server, "fetch_graphql", fake_fetch_graphql)

        result = await xian_server._graphql_get_developer_rewards("dev-key")

        assert result["total_rewards"] == "9007199254740993.000000000000000000000000000001"
        assert result["first_reward_at"] == "2026-05-21T14:00:00+00:00"
        assert result["last_block_height"] == 100

    @pytest.mark.asyncio
    async def test_only_height_reads_fall_back_when_bds_returns_none(self, monkeypatch):
        query = AsyncMock(return_value={"result": {"response": {"value": "AA=="}}})
        monkeypatch.setattr(xian_server, "abci_query_async", query)
        live = AsyncMock(return_value={"height": 100, "block_hash": "abc"})
        monkeypatch.setattr(xian_server, "_get_rpc_block", live)
        assert await get_block(100) == {"height": 100, "block_hash": "abc"}
        assert await get_block_by_hash("abc") is None
        assert query.await_args.args[1] == "/block_by_hash/ABC"
        live.assert_awaited_once_with(100)
        query.side_effect = AbciError("Unknown query path: block_by_hash")
        assert "requires BDS" in await get_block_by_hash("abc")

    @pytest.mark.asyncio
    async def test_inconsistent_indexed_identity_is_rejected(self, monkeypatch):
        encoded = b64encode(b'{"height":12,"block_hash":"ABC"}').decode()
        query = AsyncMock(return_value={"result": {"response": {"value": encoded}}})
        monkeypatch.setattr(xian_server, "abci_query_async", query)
        assert "different block hash" in await get_block_by_hash("DEF")
        assert "different block height" in await get_block(13)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("height, digest", [("2", bytes(32)), ("1", bytes(31))])
    async def test_invalid_commit_results_are_rejected(self, monkeypatch, height, digest):
        item = {
            "block_id": {"hash": "abc"},
            "block": {"header": {"height": "1", "time": "now"}, "data": {"txs": []}},
            "block_results": {"height": height, "app_hash": b64encode(digest).decode()},
        }
        fetch = AsyncMock(return_value={"result": {"blocks": [item]}})
        monkeypatch.setattr(xian_server, "_fetch_rpc_json", fetch)
        with pytest.raises(ValueError):
            await xian_server._get_rpc_block(1)

    @pytest.mark.asyncio
    async def test_no_bds_distinguishes_index_availability_from_node_sync(self, monkeypatch):
        monkeypatch.setattr(
            xian_server, "_call_indexed_read", AsyncMock(side_effect=AbciError("disabled"))
        )
        sync = {"latest_block_height": "10", "catching_up": True}
        monkeypatch.setattr(
            xian_server, "_fetch_rpc_json", AsyncMock(return_value={"result": {"sync_info": sync}})
        )
        status = await get_bds_status()
        assert status["available"] is False
        assert status["node_catching_up"] is True
        assert status["current_block_height"] == 10
        assert (
            status["catching_up"] is status["spool_pending_count"] is status["index_ready"] is None
        )
        assert "queue_depth" not in status

    @pytest.mark.asyncio
    async def test_bds_reports_follower_health_with_published_sdk(self, monkeypatch):
        raw = {"db_status": "ok", "index_ready": False, "spool_total_bytes": 139}
        monkeypatch.setattr(
            xian_server.XianAsync,
            "get_bds_status",
            AsyncMock(return_value=BdsStatus.from_dict(raw)),
        )
        status = await get_bds_status()
        assert status["available"] is True
        assert status["index_ready"] is False
        assert status["db_status"] == "ok"
        assert status["spool_total_bytes"] == 139
        assert "queue_depth" not in status

    @pytest.mark.asyncio
    @pytest.mark.parametrize("latest,earliest,offset", [(0, 0, 0), (10, 7, 4), (10, 7, 100)])
    async def test_no_phantom_blocks_outside_retention(self, monkeypatch, latest, earliest, offset):
        sync = {"latest_block_height": str(latest), "earliest_block_height": str(earliest)}
        fetch = AsyncMock(return_value={"result": {"sync_info": sync}})
        monkeypatch.setattr(xian_server, "_fetch_rpc_json", fetch)
        assert await xian_server._list_rpc_blocks(5, offset) == []
        fetch.assert_awaited_once_with("status")

    @pytest.mark.asyncio
    async def test_malachite_pages_use_finalized_hash_and_stop_at_retained_floor(self, monkeypatch):
        def item(height):
            return {
                "block_id": {"hash": f"hash-{height}"},
                "block": {
                    "header": {"height": str(height), "time": "now", "app_hash": "old"},
                    "data": {"txs": []},
                },
                "block_results": {
                    "height": str(height),
                    "app_hash": b64encode(bytes([height]) * 32).decode(),
                },
            }

        sync = {"latest_block_height": "20", "earliest_block_height": "15"}
        fetch = AsyncMock(
            side_effect=[
                {"result": {"sync_info": sync}},
                {"result": {"blocks": [item(h) for h in range(15, 19)]}},
                {"result": {"blocks": [item(19)]}},
                {"result": {"blocks": [item(15)]}},
                {"result": {"blocks": [item(17)]}},
            ]
        )
        monkeypatch.setattr(xian_server, "_fetch_rpc_json", fetch)
        rows = await xian_server._list_rpc_blocks(10, 1)
        assert [row["height"] for row in rows] == [19, 18, 17, 16, 15]
        assert rows[-1]["app_hash"] == "0F" * 32
        assert fetch.await_args_list[1].args == ("committed_blocks",)
        assert fetch.await_args_list[1].kwargs["params"] == {"after_height": "14", "limit": "4"}
        assert await xian_server._get_rpc_block(15) == rows[-1]
        with pytest.raises(ValueError, match="height"):
            await xian_server._get_rpc_block(16)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("list_txs", "field"),
        [(list_txs_by_sender, "sender"), (list_txs_by_contract, "contract")],
    )
    async def test_transaction_list_falls_back_to_graphql_when_bds_fails(
        self,
        monkeypatch,
        list_txs,
        field,
    ):
        async def fake_indexed_read(*_args, **_kwargs):
            raise RuntimeError("bds unavailable")

        async def fake_graphql_list(condition, *, limit, offset):
            assert condition == {field: "alice"}
            assert limit == 5
            assert offset == 2
            return [{"tx_hash": "tx-1", field: "alice"}]

        monkeypatch.setattr(xian_server, "_call_indexed_read", fake_indexed_read)
        monkeypatch.setattr(
            xian_server,
            "_graphql_list_txs_by_condition",
            fake_graphql_list,
        )

        result = await list_txs(" alice ", limit=5, offset=2)

        assert result == [{"tx_hash": "tx-1", field: "alice"}]
        assert await list_txs("  ") == f"❌ Error: {field.capitalize()} is required"
        assert (await list_txs("alice", limit=0)).startswith("❌ Error: Limit")

        async def failing_graphql_list(*_args, **_kwargs):
            raise RuntimeError("graphql unavailable")

        monkeypatch.setattr(xian_server, "_graphql_list_txs_by_condition", failing_graphql_list)
        assert (
            await list_txs("alice")
            == f"❌ Error listing transactions by {field}: graphql unavailable"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (42, 42),
            (b"\x00\xff", {"__bytes__": "00ff"}),
            ({"nested": bytearray(b"\xff")}, {"nested": {"__bytearray__": "ff"}}),
            (
                ContractingSet([2, 1]),
                {"__set__": {"codec": "xian-set-1", "items": [["int", "1"], ["int", "2"]]}},
            ),
            (
                ContractingFrozenSet([2, 1]),
                {"__frozenset__": {"codec": "xian-set-1", "items": [["int", "1"], ["int", "2"]]}},
            ),
        ],
    )
    async def test_get_state_preserves_requested_key(self, monkeypatch, value, expected):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_state(self, contract, variable, *keys):
                assert contract == "currency"
                assert variable == "balances"
                assert keys == ("abc123",)
                return value

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        state_key = "currency.balances:abc123"
        result = await xian_server.call_tool("get_state", {"state_key": state_key})

        assert isinstance(result, list), result
        assert json.loads(result[0].text) == {
            "state_key": state_key,
            "state_value": expected,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("contract", "function", "margin"),
        [
            ("currency", "transfer", 2),
            ("validators", "undelegate", 20),
            ("validators", "claim_unbond", 120),
        ],
    )
    async def test_send_transaction_supplies_the_margin_of_the_call(
        self, monkeypatch, contract, function, margin
    ):
        sdk = xian_server.XianAsync
        simulation = {"estimated": 500, "simulation": {"status": 0, "chi_used": 500}}
        broadcast = AsyncMock(return_value={"result": {"code": 0, "hash": "AB" * 32}})
        monkeypatch.setattr(xian_server, "CHAIN_ID", "xian-test")
        monkeypatch.setattr(sdk, "_read_network_nonce", AsyncMock(return_value=0))
        monkeypatch.setattr(sdk, "estimate_chi", AsyncMock(return_value=simulation))
        monkeypatch.setattr(sdk, "_broadcast_once", broadcast)

        result = await send_transaction(
            private_key="1" * 64, contract=contract, function=function, kwargs={}
        )

        broadcast.assert_awaited_once()
        assert result["chi_supplied"] == 500 + margin

    @pytest.mark.asyncio
    async def test_send_transaction_normalizes_submission_objects(self, monkeypatch):
        class FakeWallet:
            def __init__(self, private_key):
                self.private_key = private_key
                self.public_key = "sender"

        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def send_tx(self, contract, function, kwargs, **_options):
                assert contract == "currency"
                assert function == "transfer"
                assert kwargs == {"to": "receiver", "amount": 1}
                return TransactionSubmission.from_dict(
                    {
                        "submitted": True,
                        "admission": "unknown",
                        "finalized": False,
                        "tx_hash": "abc",
                        "mode": "checktx",
                        "nonce": 7,
                        "chi_supplied": 123,
                        "chi_estimated": 120,
                        "message": None,
                        "response": {"result": {"hash": "abc"}},
                    }
                )

        monkeypatch.setattr(xian_server, "Wallet", FakeWallet)
        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await send_transaction(
            private_key="1" * 64,
            contract="currency",
            function="transfer",
            kwargs={"to": "receiver", "amount": 1},
        )

        assert isinstance(result, dict)
        assert result["submitted"] is True
        assert result["status"] == "pending"
        assert result["admission"] == "unknown"
        assert result["finalized"] is False
        assert result["tx_hash"] == "abc"
        assert result["response"] == {"result": {"hash": "abc"}}

    @pytest.mark.asyncio
    async def test_get_token_balances_normalizes_sdk_page(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_token_balances(
                self,
                address,
                *,
                limit,
                offset,
                include_zero,
            ):
                assert address == "wallet123"
                assert limit == 50
                assert offset == 10
                assert include_zero is True
                return TokenBalancePage.from_dict(
                    {
                        "available": True,
                        "address": address,
                        "total": 1,
                        "limit": limit,
                        "offset": offset,
                        "items": [
                            {
                                "contract": "currency",
                                "balance": "123.45",
                                "name": "Xian",
                                "symbol": "XIAN",
                            }
                        ],
                    }
                )

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await get_token_balances(
            address="wallet123",
            limit=50,
            offset=10,
            include_zero=True,
        )

        assert result["available"] is True
        assert result["address"] == "wallet123"
        assert result["items"][0]["contract"] == "currency"
        assert result["items"][0]["balance"] == "123.45"

    @pytest.mark.asyncio
    async def test_get_token_balances_rejects_invalid_pagination(self):
        result = await get_token_balances(address="wallet123", limit=0)
        assert result == "❌ Error: Limit must be positive"

        result = await get_token_balances(address="wallet123", offset=-1)
        assert result == "❌ Error: Offset must be zero or greater"

    @pytest.mark.asyncio
    async def test_send_tokens_defaults_to_currency(self, monkeypatch):
        class FakeWallet:
            def __init__(self, private_key):
                self.private_key = private_key
                self.public_key = "sender"

        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def send(self, amount, to_address, token, **_options):
                assert amount == 5
                assert to_address == TEST_RECEIVER_PUBLIC_KEY
                assert token == "currency"
                return TransactionSubmission.from_dict(
                    {
                        "submitted": True,
                        "admission": "accepted",
                        "finalized": False,
                        "tx_hash": "def",
                        "mode": "checktx",
                        "nonce": 8,
                        "chi_supplied": 55,
                        "chi_estimated": 50,
                        "message": None,
                        "response": {"result": {"hash": "def"}},
                    }
                )

        monkeypatch.setattr(xian_server, "Wallet", FakeWallet)
        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        result = await send_tokens(
            private_key="1" * 64,
            to_address=f" {TEST_RECEIVER_PUBLIC_KEY} ",
            amount=5,
        )

        assert isinstance(result, dict)
        assert result["tx_hash"] == "def"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "recipient", ["alice", "Alice", "a" * 63, "A" * 64, "currency", "con_Token"]
    )
    async def test_never_pays_a_text_that_is_no_account(self, monkeypatch, recipient):
        monkeypatch.setattr(xian_server, "XianAsync", None)
        dex_call = {"account": TEST_RECEIVER_PUBLIC_KEY, "recipient": recipient}
        results = [
            await send_tokens(private_key="1" * 64, to_address=recipient, amount=5),
            await dex_tools.dex_plan_swap(
                **dex_call, token_in="currency", token_out="con_a", amount="1"
            ),
            await dex_tools.dex_plan_add_liquidity(**dex_call, token_a="currency", token_b="con_a"),
            await dex_tools.dex_plan_remove_liquidity(
                **dex_call, token_a="currency", token_b="con_a"
            ),
        ]
        for result in results:
            assert "resolve" in str(result) and "is not an account" in str(result), result

    @pytest.mark.asyncio
    async def test_buy_and_sell_defaults_match_tool_schema(self, monkeypatch):
        calls = []

        async def fake_send_transaction(**kwargs):
            calls.append(kwargs)
            return {"tx_hash": "ok"}

        monkeypatch.setattr(xian_server, "_submit_transaction", fake_send_transaction)
        _fixed_trade_bounds(monkeypatch)

        buy_result = await buy_on_dex(
            private_key="1" * 64,
            buy_token="con_token",
            amount=1,
        )
        sell_result = await sell_on_dex(
            private_key="1" * 64,
            sell_token="con_token",
            amount=1,
        )

        assert buy_result["tx_hash"] == "ok"
        assert sell_result["tx_hash"] == "ok"
        assert calls[0]["contract"] == "con_dex_helper"
        assert calls[1]["contract"] == "con_dex_helper"
        assert calls[0]["kwargs"]["sell_token"] == "currency"
        assert calls[1]["kwargs"]["buy_token"] == "currency"
        assert "deadline" in calls[0]["kwargs"]
        assert "deadline" in calls[1]["kwargs"]
        assert "deadline_min" not in calls[0]["kwargs"]
        assert "deadline_min" not in calls[1]["kwargs"]

    @pytest.mark.asyncio
    async def test_buy_on_dex_uses_decimal_payload_and_xian_deadline(
        self,
        monkeypatch,
    ):
        class FixedDateTime:
            @classmethod
            def now(cls, tz):
                assert tz is UTC
                return datetime(2026, 5, 21, 12, 0, 30, 123456, tzinfo=UTC)

        calls = []

        async def fake_send_transaction(**kwargs):
            calls.append(kwargs)
            return {"tx_hash": "buy"}

        monkeypatch.setattr(xian_server, "datetime", FixedDateTime)
        monkeypatch.setattr(xian_server, "_submit_transaction", fake_send_transaction)
        _fixed_trade_bounds(monkeypatch, max_input="1.3")

        result = await buy_on_dex(
            private_key="1" * 64,
            buy_token=" con_token ",
            sell_token=" currency ",
            amount="1.25",
            slippage="0.95",
            deadline_min=2,
        )

        assert result == {
            "tx_hash": "buy",
            "trade_bounds": {"quoted_input": "1.9", "max_input": "1.3"},
        }
        assert calls[0]["contract"] == "con_dex_helper"
        assert calls[0]["function"] == "buy"
        assert calls[0]["kwargs"] == {
            "buy_token": "con_token",
            "sell_token": "currency",
            "amount": Decimal("1.25"),
            "max_input": Decimal("1.3"),
            "deadline": {"__time__": [2026, 5, 21, 12, 2, 30, 123456]},
        }

    @pytest.mark.asyncio
    async def test_get_dex_price_uses_sorted_pair_key_and_maps_reserves(
        self,
        monkeypatch,
    ):
        keys = []

        async def fake_get_state(key):
            keys.append(key)
            if key == "con_pairs.toks_to_pair:con_base:con_token":
                return {"state_value": "PAIR-1"}
            if key == "con_pairs.pairs:PAIR-1:reserve0":
                return {"state_value": Decimal("10")}
            if key == "con_pairs.pairs:PAIR-1:reserve1":
                return {"state_value": Decimal("2")}
            raise AssertionError(f"unexpected state key: {key}")

        monkeypatch.setattr(xian_server, "get_state", fake_get_state)

        result = await get_dex_price("con_token", "con_base")

        assert keys == [
            "con_pairs.toks_to_pair:con_base:con_token",
            "con_pairs.pairs:PAIR-1:reserve0",
            "con_pairs.pairs:PAIR-1:reserve1",
        ]
        assert result == {
            "token": "con_token",
            "base": "con_base",
            "price": "5",
            "pair_id": "PAIR-1",
            "reserve_token": "2",
            "reserve_base": "10",
        }


class TestIndexedReadTools:
    @pytest.mark.asyncio
    async def test_indexed_reads_keep_canonical_tx_hash_and_strip_raw(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_indexed_tx(self, tx_hash):
                assert tx_hash == "tx-1"
                return {
                    "tx_hash": "tx-1",
                    "created": None,
                    "raw": {
                        "created_at": "2026-05-21T14:00:00+00:00",
                    },
                    "events": [
                        {
                            "tx_hash": "tx-1",
                            "raw": {},
                            "data": {"raw": {"created_at": "contract data"}},
                        }
                    ],
                }

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)
        monkeypatch.delenv("XIAN_INCLUDE_RAW", raising=False)

        result = await xian_server._call_indexed_read("get_indexed_tx", "tx-1")

        assert result["tx_hash"] == "tx-1"
        assert result["created"] == "2026-05-21T14:00:00+00:00"
        assert result["events"][0]["tx_hash"] == "tx-1"
        assert "raw" not in result
        assert "raw" not in result["events"][0]
        assert result["events"][0]["data"] == {"raw": {"created_at": "contract data"}}

    @pytest.mark.asyncio
    async def test_bds_and_developer_reward_reads(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_bds_status(self):
                return {
                    "available": True,
                    "synced": True,
                    "latest_height": 123,
                }

            async def get_developer_rewards(self, recipient_key):
                assert recipient_key == "dev-key"
                return {
                    "recipient_key": recipient_key,
                    "total_rewards": 42,
                }

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        status = await get_bds_status()
        rewards = await get_developer_rewards("dev-key")

        assert status["available"] is True
        assert status["latest_height"] == 123
        assert rewards["recipient_key"] == "dev-key"
        assert rewards["total_rewards"] == 42

    @pytest.mark.asyncio
    async def test_block_and_transaction_indexed_reads(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def list_blocks(self, *, limit, offset):
                assert limit == 2
                assert offset == 1
                return [{"height": 100}, {"height": 101}]

            async def get_indexed_tx(self, tx_hash):
                assert tx_hash == "tx-1"
                return {"tx_hash": tx_hash, "sender": "alice"}

            async def list_txs_for_block(self, block_ref):
                assert block_ref == 100
                return [{"tx_hash": "tx-1"}]

            async def list_txs_by_sender(self, sender, *, limit, offset):
                assert sender == "alice"
                assert limit == 5
                assert offset == 2
                return [{"tx_hash": "tx-2", "sender": sender}]

            async def list_txs_by_contract(self, contract, *, limit, offset):
                assert contract == "currency"
                assert limit == 3
                assert offset == 0
                return [{"tx_hash": "tx-3", "contract": contract}]

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        encoded = b64encode(b'{"height":100,"block_hash":"ABC"}').decode()
        query = AsyncMock(return_value={"result": {"response": {"value": encoded}}})
        monkeypatch.setattr(xian_server, "abci_query_async", query)
        blocks = await list_blocks(limit=2, offset=1)
        block = await get_block(100)
        block_by_hash = await get_block_by_hash("0xabc")
        indexed_tx = await get_indexed_tx("tx-1")
        txs_for_block = await list_txs_for_block("100")
        txs_by_sender = await list_txs_by_sender("alice", limit=5, offset=2)
        txs_by_contract = await list_txs_by_contract("currency", limit=3)

        assert [item["height"] for item in blocks] == [100, 101]
        assert block["block_hash"] == "ABC"
        assert block_by_hash["height"] == 100
        assert indexed_tx["sender"] == "alice"
        assert indexed_tx["tx_hash"] == "tx-1"
        assert txs_for_block[0]["tx_hash"] == "tx-1"
        assert txs_by_sender[0]["sender"] == "alice"
        assert txs_by_contract[0]["contract"] == "currency"

    @pytest.mark.asyncio
    async def test_event_and_state_indexed_reads(self, monkeypatch):
        class FakeXianAsync:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get_events_for_tx(self, tx_hash):
                assert tx_hash == "tx-1"
                return [{"event": "Transfer", "tx_hash": tx_hash}]

            async def list_events(
                self,
                contract,
                event,
                *,
                limit,
                offset,
                after_id,
            ):
                assert contract == "currency"
                assert event == "Transfer"
                assert limit == 10
                assert offset == 0
                assert after_id == 25
                return [{"id": 26, "contract": contract, "event": event}]

            async def get_state_history(self, key, *, limit, offset):
                assert key == "currency.balances:alice"
                assert limit == 10
                assert offset == 5
                return [{"key": key, "value": "100"}]

            async def get_state_for_tx(self, tx_hash):
                assert tx_hash == "tx-1"
                return [{"key": "currency.balances:alice", "value": "100"}]

            async def get_state_for_block(self, block_ref):
                assert block_ref == "block-100"
                return [{"key": "currency.balances:bob", "value": "5"}]

        monkeypatch.setattr(xian_server, "XianAsync", FakeXianAsync)

        tx_events = await get_events_for_tx("tx-1")
        events = await list_events(
            contract="currency",
            event="Transfer",
            limit=10,
            after_id=25,
        )
        state_history = await get_state_history(
            "currency.balances:alice",
            limit=10,
            offset=5,
        )
        state_for_tx = await get_state_for_tx("tx-1")
        state_for_block = await get_state_for_block("block-100")

        assert tx_events[0]["event"] == "Transfer"
        assert events[0]["id"] == 26
        assert state_history[0]["key"] == "currency.balances:alice"
        assert state_for_tx[0]["key"] == "currency.balances:alice"
        assert state_for_block[0]["key"] == "currency.balances:bob"

    @pytest.mark.asyncio
    async def test_list_blocks_reads_at_most_one_page_without_an_index(self, monkeypatch):
        requested = []

        async def rpc(method, params=None):
            if method == "status":
                return {"result": {"sync_info": {"latest_block_height": "5000000"}}}
            requested.append(int(params["limit"]))
            first = int(params["after_height"]) + 1
            blocks = [
                {
                    "block": {"header": {"height": str(h), "time": "t"}, "data": {"txs": []}},
                    "block_id": {"hash": "AB"},
                    "block_results": {
                        "height": str(h),
                        "app_hash": b64encode(bytes(32)).decode(),
                    },
                }
                for h in range(first, first + requested[-1])
            ]
            if sum(requested) > 1000:
                raise AssertionError("reads the whole chain")
            return {"result": {"blocks": blocks}}

        monkeypatch.setattr(
            xian_server, "_call_indexed_read", AsyncMock(side_effect=AbciError("no index"))
        )
        monkeypatch.setattr(xian_server, "_fetch_rpc_json", rpc)

        blocks = await list_blocks(limit=4_000_000)

        assert [blocks[0]["height"], blocks[-1]["height"], len(blocks)] == [5000000, 4999001, 1000]

    @pytest.mark.asyncio
    async def test_indexed_read_tools_validate_inputs(self):
        assert await get_developer_rewards("") == "❌ Error: Recipient key is required"
        assert await list_blocks(limit=0) == "❌ Error: Limit must be positive"
        assert await get_block("abc") == "❌ Error: Height must be an integer"
        assert await list_txs_for_block("") == "❌ Error: Block reference is required"
        assert await list_events("currency", "") == "❌ Error: Event is required"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("height", [12.5, float("inf")])
    async def test_block_height_requires_an_exact_integer(self, monkeypatch, height):
        lookup = AsyncMock(return_value={"height": 12})
        monkeypatch.setattr("xian_server._indexed_block", lookup)

        assert await get_block(height) == "❌ Error: Height must be an integer"
        lookup.assert_not_awaited()

        assert await get_block("12") == {"height": 12}
        lookup.assert_awaited_once_with("/block/12")


class TestTransportSerialization:
    def test_format_success_response_strips_raw_payloads(self):
        result = format_success_response(
            TransactionSubmission.from_dict(
                {
                    "submitted": True,
                    "admission": "accepted",
                    "finalized": True,
                    "tx_hash": "abc",
                    "mode": "checktx",
                    "nonce": 1,
                    "chi_supplied": 2,
                    "chi_estimated": 1,
                    "message": None,
                    "response": {"result": {"hash": "abc"}},
                    "receipt": TransactionReceipt.from_lookup(
                        {
                            "success": True,
                            "result": {"hash": "abc"},
                            "transaction": {"payload": {"contract": "currency"}},
                        }
                    ),
                }
            )
        )

        assert '"submitted": true' in result[0].text.lower()
        assert '"receipt"' in result[0].text
        assert '"raw"' not in result[0].text

    def test_contract_time_values_cross_as_wire_json(self):
        # Simulation payloads decode deadlines into runtime Datetime objects.
        from xian_runtime_types.time import Datetime, Timedelta

        payload = {
            "kwargs": {
                "deadline": Datetime(2026, 11, 12, 0, 37, 31, 618226),
                "window": Timedelta(days=1, seconds=5),
            }
        }

        assert normalize_for_transport(payload) == {
            "kwargs": {
                "deadline": {"__time__": [2026, 11, 12, 0, 37, 31, 618226]},
                "window": {"__delta__": [1, 5]},
            }
        }
        assert json.loads(format_success_response(payload)[0].text) == normalize_for_transport(
            payload
        )

    def test_normalize_for_transport_can_include_raw_payloads(self, monkeypatch):
        receipt = TransactionReceipt.from_lookup({"success": True, "result": {"hash": "abc"}})
        monkeypatch.delenv("XIAN_INCLUDE_RAW", raising=False)
        assert "raw" not in normalize_for_transport(receipt)
        monkeypatch.setenv("XIAN_INCLUDE_RAW", "true")

        assert normalize_for_transport(receipt)["raw"] == receipt.raw

    def test_normalize_for_transport_preserves_raw_contract_data(self, monkeypatch):
        monkeypatch.delenv("XIAN_INCLUDE_RAW", raising=False)

        data = {"result": [{"raw": {"raw": b"\xff"}}]}
        expected = {"result": [{"raw": {"raw": {"__bytes__": "ff"}}}]}

        assert normalize_for_transport(data) == expected
        assert json.loads(format_success_response(data)[0].text) == expected


class TestSubmissionToolDescriptions:
    @pytest.mark.asyncio
    async def test_checktx_tools_tell_the_client_to_confirm_execution(self, monkeypatch):
        # These tools return the CheckTx submission, not the execution result:
        # the description is all an MCP client sees, so it must say so.
        monkeypatch.setenv("XIAN_MCP_MODE", "local")

        tools = {tool.name: tool for tool in await xian_server.list_tools()}

        for name in ("send_transaction", "send_tokens", "buy_on_dex", "sell_on_dex"):
            description = tools[name].description
            assert "rejected, pending, or committed" in description, name
            assert "get_transaction" in description, name


class TestModes:
    @pytest.mark.asyncio
    async def test_list_tools_hides_tools_with_keys_in_public_mode(self, monkeypatch):
        monkeypatch.setenv("XIAN_MCP_MODE", "public")

        tools = await xian_server.list_tools()
        tool_names = {tool.name for tool in tools}

        assert "create_wallet" not in tool_names
        assert "send_transaction" not in tool_names
        assert "sign_message" not in tool_names
        assert "get_balance" in tool_names

    @pytest.mark.asyncio
    async def test_call_tool_rejects_tools_with_keys_in_public_mode(self, monkeypatch):
        monkeypatch.setenv("XIAN_MCP_MODE", "public")

        result = await xian_server.call_tool("create_wallet", {})

        assert result.isError is True
        assert len(result.content) == 1
        assert "off in public mode" in result.content[0].text

    @pytest.mark.asyncio
    async def test_call_tool_flags_structured_dex_refusals_as_errors(self, monkeypatch):
        monkeypatch.setenv("XIAN_MCP_MODE", "local")

        result = await xian_server.call_tool(
            "dex_submit_swap",
            {
                "private_key": TEST_PRIVATE_KEY,
                "plan_id": "unknown-plan",
                "recipient": TEST_SENDER_PUBLIC_KEY,
                "token_in": "currency",
                "amount_in": "10",
                "token_out": "con_token",
                "minimum_output": "9",
            },
        )

        assert result.isError is True
        assert json.loads(result.content[0].text)["ok"] is False

    @pytest.mark.asyncio
    async def test_list_tools_exposes_tools_with_keys_in_local_mode(self, monkeypatch):
        monkeypatch.setenv("XIAN_MCP_MODE", "local")

        tools = await xian_server.list_tools()
        tool_names = {tool.name for tool in tools}

        assert "create_wallet" in tool_names
        assert "send_transaction" in tool_names
        assert "sign_message" in tool_names

    @pytest.mark.asyncio
    async def test_mcp_catalog_publishes_buy_amount_as_desired_output(
        self,
        monkeypatch,
    ):
        monkeypatch.setenv("XIAN_MCP_MODE", "local")

        tools = await xian_server.list_tools()
        buy_tool = next(tool for tool in tools if tool.name == "buy_on_dex")

        assert buy_tool.inputSchema["properties"]["amount"] == {
            "type": ["string", "integer"],
            "description": "Desired amount of buy_token to receive (output amount)",
        }


@pytest.mark.asyncio
async def test_sell_preserves_requested_decimal_and_transport_precision(monkeypatch):
    amount = "1.123456789123456789123456789123"

    async def observe(**kwargs):
        return kwargs["kwargs"]

    monkeypatch.setattr(xian_server, "_submit_transaction", observe)
    _fixed_trade_bounds(monkeypatch)
    result = await sell_on_dex(private_key="1" * 64, sell_token="con_token", amount=amount)
    assert normalize_for_transport(result)["amount"] == amount


def _rejected_submission(reason):
    return TransactionSubmission.from_dict(
        {
            "submitted": True,
            "admission": "rejected",
            "finalized": False,
            "tx_hash": "rejected",
            "mode": "checktx",
            "nonce": 0,
            "chi_supplied": 138,
            "chi_estimated": 120,
            "message": reason,
            "response": {"result": {"code": 1, "log": reason}},
        }
    )


class _RejectingXianAsync:
    reason = "sender has too few chi"

    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def send_tx(self, *_args, **_kwargs):
        return _rejected_submission(self.reason)

    async def send(self, *_args, **_kwargs):
        return _rejected_submission(self.reason)


_INDEXED_TX = prepare_transaction({"payload": {"nonce": 7}})


class TestToolErrorFlags:
    @pytest.mark.parametrize(
        ("receipt_hash", "height", "valid"),
        [
            (_INDEXED_TX.tx_hash.lower(), "12", True),
            ("B" * 64, "12", False),
            (_INDEXED_TX.tx_hash, "0", False),
        ],
    )
    async def test_get_transaction_requires_matching_committed_receipt(
        self, monkeypatch, receipt_hash, height, valid
    ):
        receipt = {
            "hash": receipt_hash,
            "height": height,
            "tx": b64encode(_INDEXED_TX.submitted_bytes).decode(),
            "tx_result": {"code": 0, "data": None},
        }
        monkeypatch.setattr(
            "xian_py.transaction.request_json_async", AsyncMock(return_value={"result": receipt})
        )

        result = await xian_server.get_transaction(_INDEXED_TX.tx_hash)
        if valid:
            assert result["tx_hash"].upper() == _INDEXED_TX.tx_hash
            assert result["success"] is True
        else:
            assert isinstance(result, str) and result.startswith("❌ Error retrieving transaction")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("receipt_hash", "status"), [("TX", "committed"), ("OTHER", "pending")]
    )
    async def test_only_a_matching_receipt_establishes_execution(self, receipt_hash, status):
        async def submit():
            return TransactionSubmission.from_dict(
                {
                    "submitted": True,
                    "admission": "accepted",
                    "finalized": True,
                    "tx_hash": "TX",
                    "receipt": {"tx_hash": receipt_hash, "success": False},
                }
            )

        outcome = await xian_server._submission_result(submit())
        assert outcome["status"] == status
        if status == "committed":
            assert outcome["receipt"]["success"] is False
        else:
            assert outcome["receipt"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            (
                "send_transaction",
                {"contract": "currency", "function": "transfer", "kwargs": {"amount": 1}},
            ),
            ("send_tokens", {"to_address": TEST_RECEIVER_PUBLIC_KEY, "amount": "5"}),
            ("buy_on_dex", {"buy_token": TEST_DEX_TOKEN, "amount": "1"}),
            ("sell_on_dex", {"sell_token": TEST_DEX_TOKEN, "amount": "1"}),
        ],
    )
    async def test_checktx_rejections_have_a_structured_outcome_with_the_reason(
        self, monkeypatch, tool, arguments
    ):
        monkeypatch.setenv("XIAN_MCP_MODE", "local")
        monkeypatch.setattr(xian_server, "XianAsync", _RejectingXianAsync)
        _fixed_trade_bounds(monkeypatch)

        result = await xian_server.call_tool(tool, {"private_key": TEST_PRIVATE_KEY, **arguments})

        assert isinstance(result, list)
        outcome = json.loads(result[0].text)
        assert outcome["status"] == "rejected"
        assert outcome["message"] == "sender has too few chi"

    @pytest.mark.asyncio
    async def test_missing_broadcast_reply_reports_the_exact_prepared_hash(self, monkeypatch):
        from xian_py.exception import TransportError

        tx_hash = "A" * 64

        class NoReply(_RejectingXianAsync):
            async def send_tx(self, *args, **kwargs):
                assert kwargs["wait_for_tx"] is False
                raise TransportError("connection lost", details={"tx_hash": tx_hash, "nonce": 9})

        monkeypatch.setattr(xian_server, "XianAsync", NoReply)
        outcome = await send_transaction(TEST_PRIVATE_KEY, "currency", "transfer", {"amount": 1})
        assert outcome["status"] == "pending"
        assert outcome["admission"] == "unknown"
        assert outcome["tx_hash"] == tx_hash
        assert outcome["nonce"] == 9

    @pytest.mark.asyncio
    async def test_missing_dex_pair_is_a_tool_error(self, monkeypatch):
        async def fake_get_state(key):
            return {"state_key": key, "state_value": None}

        monkeypatch.setattr(xian_server, "get_state", fake_get_state)

        result = await xian_server.call_tool(
            "get_dex_price", {"token_contract": "con_token", "base_contract": "currency"}
        )

        assert result.isError is True
        assert result.content[0].text == (
            "Error: get_dex_price: Error: No DEX pair exists for con_token/currency"
        )


@dataclass(frozen=True)
class _Quote:
    amount: Decimal
    raw: dict


class TestExplicitTransport:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, None),
            (True, True),
            (7, 7),
            (2**60, {"__big_int__": str(2**60)}),
            (1.5, 1.5),
            ("text", "text"),
            (Decimal("1E+3"), "1000"),
            ((1, "a"), [1, "a"]),
            ({"k": [Decimal("0.10")]}, {"k": ["0.1"]}),
            (_Quote(amount=Decimal("2.50"), raw={"x": 1}), {"amount": "2.5"}),
        ],
    )
    def test_every_supported_type_has_an_explicit_encoding(self, value, expected):
        assert normalize_for_transport(value) == expected

    @pytest.mark.parametrize("value", [object(), {"nested": object()}])
    def test_unknown_types_fail_loudly_instead_of_becoming_str(self, value):
        with pytest.raises(TypeError, match="no MCP transport encoding"):
            format_success_response(value)

    @pytest.mark.asyncio
    async def test_unserialisable_tool_results_are_tool_errors(self, monkeypatch):
        class Opaque:
            pass

        async def handler():
            return {"value": Opaque()}

        monkeypatch.setitem(xian_server.TOOL_REGISTRY, "get_bds_status", handler)

        result = await xian_server.call_tool("get_bds_status", {})

        assert result.isError is True
        assert "no MCP transport encoding for Opaque" in result.content[0].text


def _pair_state(states):
    async def fake_get_state(key):
        return states[key]

    return fake_get_state


class TestDexPrice:
    @pytest.mark.asyncio
    async def test_price_is_quoted_per_token_when_token_sorts_first(self, monkeypatch):
        monkeypatch.setattr(
            xian_server,
            "get_state",
            _pair_state(
                {
                    "con_pairs.toks_to_pair:con_a:con_b": {"state_value": 3},
                    "con_pairs.pairs:3:reserve0": {"state_value": Decimal("4")},
                    "con_pairs.pairs:3:reserve1": {"state_value": {"__big_int__": "10"}},
                }
            ),
        )

        result = await get_dex_price("con_a", "con_b")

        assert result == {
            "token": "con_a",
            "base": "con_b",
            "price": "2.5",
            "pair_id": 3,
            "reserve_token": "4",
            "reserve_base": "10",
        }

    @pytest.mark.asyncio
    async def test_empty_token_reserve_prices_at_zero(self, monkeypatch):
        monkeypatch.setattr(
            xian_server,
            "get_state",
            _pair_state(
                {
                    "con_pairs.toks_to_pair:con_a:con_b": {"state_value": 3},
                    "con_pairs.pairs:3:reserve0": {"state_value": 0},
                    "con_pairs.pairs:3:reserve1": {"state_value": 5},
                }
            ),
        )

        result = await get_dex_price("con_a", "con_b")

        assert result["price"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failing",
        [
            "con_pairs.toks_to_pair:con_a:con_b",
            "con_pairs.pairs:3:reserve0",
            "con_pairs.pairs:3:reserve1",
        ],
    )
    async def test_state_read_failures_are_returned(self, monkeypatch, failing):
        states = {
            "con_pairs.toks_to_pair:con_a:con_b": {"state_value": 3},
            "con_pairs.pairs:3:reserve0": {"state_value": 1},
            "con_pairs.pairs:3:reserve1": {"state_value": 1},
            failing: "❌ Error: state unavailable",
        }
        monkeypatch.setattr(xian_server, "get_state", _pair_state(states))

        assert await get_dex_price("con_a", "con_b") == "❌ Error: state unavailable"

    @pytest.mark.asyncio
    async def test_unexpected_failures_become_error_text(self, monkeypatch):
        async def broken(_key):
            raise RuntimeError("node down")

        monkeypatch.setattr(xian_server, "get_state", broken)

        assert await get_dex_price("con_a") == "❌ Error getting DEX price: node down"
        assert await get_dex_price("  ") == "❌ Error: Token contract is required"


class TestCallToolFailures:
    @pytest.mark.asyncio
    async def test_unknown_tool(self):
        result = await xian_server.call_tool("no_such_tool", {})

        assert result.isError is True
        assert result.content[0].text == "Error: Unknown tool: no_such_tool"

    @pytest.mark.asyncio
    async def test_invalid_arguments(self):
        result = await xian_server.call_tool("get_bds_status", {"unexpected": 1})

        assert result.isError is True
        assert result.content[0].text.startswith("Error: Invalid arguments for get_bds_status:")

    @pytest.mark.asyncio
    async def test_handler_exceptions(self, monkeypatch):
        async def handler():
            raise RuntimeError("boom")

        monkeypatch.setitem(xian_server.TOOL_REGISTRY, "get_bds_status", handler)

        result = await xian_server.call_tool("get_bds_status", {})

        assert result.isError is True
        assert result.content[0].text == "Error: boom"
