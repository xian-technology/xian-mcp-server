import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from xian_py import XianAsync
from xian_py.account_master import account_backup_from_master, create_account_master
from xian_py.hybrid import AccountTransitionDraft, encrypt_backup
from xian_py.transaction import prepare_transaction
from xian_py.wallet import Wallet

import dex_tools
import xian_server
from tests.shared import TEST_DEX_BASE, TEST_DEX_TOKEN


@pytest.fixture
def custody(tmp_path):
    legacy = Wallet()
    draft = AccountTransitionDraft("local-test", legacy.public_key, 0)
    path = tmp_path / "active.json"
    path.write_text(draft.export_backup("active", "backup test password"))
    return legacy, draft, path


def test_local_configured_signer_is_explicit_and_fail_closed(custody, monkeypatch):
    from transaction_signer import signer_available, transaction_wallet

    legacy, draft, path = custody
    monkeypatch.setenv("XIAN_ACTIVE_BACKUP_FILE", str(path))
    monkeypatch.setenv("XIAN_BACKUP_PASSWORD", "backup test password")
    assert signer_available("")
    assert transaction_wallet("", "local-test", Wallet).public_key == legacy.public_key
    with pytest.raises(ValueError, match="exactly one"):
        transaction_wallet(legacy.private_key, "local-test", Wallet)
    monkeypatch.setenv("XIAN_BACKUP_PASSWORD", "incorrect")
    with pytest.raises(Exception):
        transaction_wallet("", "local-test", Wallet)


@pytest.fixture
def native(tmp_path, monkeypatch):
    """The configured signer is an account of its own. Returns what its file holds."""
    master = create_account_master("local-test", policy_version=2)
    backup = account_backup_from_master(master, "active")
    path = tmp_path / "native.json"
    path.write_text(encrypt_backup(backup, "native test password"))
    monkeypatch.setenv("XIAN_ACTIVE_BACKUP_FILE", str(path))
    monkeypatch.setenv("XIAN_BACKUP_PASSWORD", "native test password")
    return backup


def test_native_service_credential_produces_compact_spend(native):
    from transaction_signer import transaction_wallet

    signer = transaction_wallet("", "local-test", Wallet)
    tx = signer.sign_transaction(
        {
            "chain_id": "local-test",
            "sender": signer.public_key,
            "nonce": 0,
            "chi_supplied": 500,
            "contract": "currency",
            "function": "transfer",
            "kwargs": {"to": "b" * 64, "amount": 1},
        },
        vm_profile="xian_vm_v2",
    )
    assert prepare_transaction(tx).submitted_bytes.startswith(b"XIAN")


async def test_a_signer_that_never_sent_anything_just_sends(native, monkeypatch):
    pytest.importorskip("xian_py.account", reason="needs the SDK in which accounts are free")
    records, sent = {}, []

    async def get_state(_client, _contract, name, *keys):
        return records.get(keys[0]) if keys else {"version": 2, "transition_chi": 4096}

    async def broadcast(_url, tx, **_options):
        prepared = prepare_transaction(tx)
        sent.append(prepared.submitted_bytes[:5])
        records[native["sender"]] = native["record"]
        return {"result": {"code": 0, "log": "", "hash": prepared.tx_hash}}

    estimate = {"estimated": 100, "suggested": 102, "simulation": {"status": 0}}
    monkeypatch.setattr(XianAsync, "get_state", get_state)
    monkeypatch.setattr(XianAsync, "estimate_chi", AsyncMock(return_value=estimate))
    monkeypatch.setattr(XianAsync, "get_chain_id", AsyncMock(return_value="local-test"))
    monkeypatch.setattr("xian_py.transaction.get_nonce_async", AsyncMock(side_effect=[0, 1]))
    monkeypatch.setattr("xian_py.transaction.broadcast_tx_wait_async", broadcast)
    monkeypatch.setattr(xian_server, "CHAIN_ID", "local-test")
    monkeypatch.setattr(xian_server, "NODE_URL", "http://node.invalid")
    for _ in range(2):
        result = await xian_server.send_tokens(to_address="b" * 64, amount="1")
        assert isinstance(result, dict), result
    # The first transaction carries the keys, and the second one no longer does.
    assert sent == [b"XIAN\x02", b"XIAN\x01"]


@pytest.mark.parametrize("side", ["buy", "sell"])
async def test_dex_helper_quotes_and_submits_with_configured_signer(custody, monkeypatch, side):
    legacy, _, path = custody
    monkeypatch.setenv("XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS", "1")
    monkeypatch.setenv("XIAN_ACTIVE_BACKUP_FILE", str(path))
    monkeypatch.setenv("XIAN_BACKUP_PASSWORD", "backup test password")
    monkeypatch.setattr(xian_server, "CHAIN_ID", "local-test")

    async def quote(**kwargs):
        assert kwargs["account"] == legacy.public_key
        # A credential rotation after the quote must not change its signer.
        monkeypatch.setenv("XIAN_ACTIVE_BACKUP_FILE", str(path.with_name("next.json")))
        return {"bound_name": "max_input" if side == "buy" else "min_out", "bound": 2}

    class Client:
        async def send_tx(self, contract, function, kwargs, **_options):
            assert (contract, function) == ("con_dex_helper", side)
            from xian_py.models import TransactionSubmission

            return TransactionSubmission.from_dict(
                {
                    "submitted": True,
                    "admission": "unknown",
                    "finalized": False,
                    "tx_hash": "trade",
                    "mode": "checktx",
                }
            )

    @asynccontextmanager
    async def connect(*args, wallet, **kwargs):
        assert wallet.public_key == legacy.public_key
        yield Client()

    monkeypatch.setattr(dex_tools, "helper_trade_bounds", quote)
    monkeypatch.setattr(xian_server, "XianAsync", connect)
    name = f"{side}_on_dex"
    result = await xian_server.call_tool(
        name, {"amount": "1", "buy_token": TEST_DEX_TOKEN, "sell_token": TEST_DEX_BASE}
    )

    assert isinstance(result, list), result
    assert json.loads(result[0].text)["tx_hash"] == "trade"
    tool = next(tool for tool in await xian_server.list_tools() if tool.name == name)
    assert "private_key" not in tool.inputSchema["required"]


async def test_no_signing_tool_demands_a_key_that_the_server_may_already_have(monkeypatch):
    monkeypatch.setenv("XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS", "1")
    tools = {tool.name: tool.inputSchema for tool in await xian_server.list_tools()}

    signing = {
        "send_transaction",
        "send_tokens",
        "buy_on_dex",
        "sell_on_dex",
        "dex_submit_swap",
        "dex_submit_add_liquidity",
        "dex_submit_remove_liquidity",
    }
    for name in signing:
        assert "private_key" not in tools[name]["required"], name
        assert "active backup" in tools[name]["properties"]["private_key"]["description"], name
