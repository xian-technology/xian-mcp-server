import json
from contextlib import asynccontextmanager

import pytest
from xian_py.account_master import MasterAccountTransitionDraft
from xian_py.hybrid import AccountTransitionDraft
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


def test_native_service_credential_produces_compact_spend(tmp_path, monkeypatch):
    from transaction_signer import transaction_wallet

    draft = MasterAccountTransitionDraft.create("local-test")
    path = tmp_path / "native.json"
    path.write_text(draft.export_backup("active", "native test password"))
    monkeypatch.setenv("XIAN_ACTIVE_BACKUP_FILE", str(path))
    monkeypatch.setenv("XIAN_BACKUP_PASSWORD", "native test password")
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
    assert prepare_transaction(tx).submitted_bytes.startswith(b"XIAN\x01")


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
