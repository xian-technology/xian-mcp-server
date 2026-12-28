"""Accounts of a strict network, made and used by an assistant."""

import pytest
from xian_py import Wallet, XianAsync
from xian_py.transaction import prepare_transaction

import xian_server
from tests.shared import use_network_with_policy

account = pytest.importorskip("xian_py.account", reason="needs the SDK in which accounts are free")

STRICT = {"version": 2, "transition_chi": 4096}
# Account 0 and 1 of this phrase in every Xian wallet (tests/fixtures/account.json of xian-py).
MNEMONIC = "legal winner thank year wave sausage worth useful legal winner thank yellow"
ADDRESSES = [
    "e6bfc2f1d27cc4e016a23b4426244acc820eb670ba16f831d2d7a7c78addcb4d",
    "417ce748ae0ce9d6e930c9bdda849ba4c2bcce7ff26ca569c8dd03c70d7d5f98",
]


@pytest.fixture(autouse=True)
def strict_network(monkeypatch):
    use_network_with_policy(monkeypatch, STRICT)


@pytest.mark.parametrize("make", [xian_server.create_wallet, xian_server.create_hd_wallet])
async def test_a_new_account_comes_with_the_phrase_that_opens_it_in_every_wallet(make):
    result = await make()

    assert isinstance(result, dict), result
    opened = account.AccountWallet.from_mnemonic(result["mnemonic"], result["account_index"])
    prefix = "xian_" if make is xian_server.create_hd_wallet else ""
    assert result[f"{prefix}public_key"] == opened.public_key
    assert "recovery phrase" in result["note"]
    assert result["mnemonic"] != (await make())["mnemonic"]

    # The key alone is enough for this server.
    again = await xian_server.create_wallet_from_private_key(result[f"{prefix}private_key"])
    assert again["public_key"] == opened.public_key


@pytest.mark.parametrize("index", [0, 1])
async def test_a_phrase_opens_the_account_that_the_wallets_show(index):
    result = await xian_server.create_hd_wallet_from_mnemonic(MNEMONIC, account_index=index)

    assert isinstance(result, dict), result
    assert result["xian_public_key"] == ADDRESSES[index]


async def test_the_key_of_a_new_account_signs_what_the_network_accepts(monkeypatch):
    created = await xian_server.create_wallet()
    records, sent = {}, []

    async def get_state(_client, _contract, name, *keys):
        return records.get(keys[0]) if keys else STRICT

    async def broadcast(_url, tx, **_options):
        prepared = prepare_transaction(tx)
        sent.append(prepared.submitted_bytes[:5])
        records[created["public_key"]] = account.AccountWallet(created["private_key"]).public_record
        return {"result": {"code": 0, "log": "", "hash": prepared.tx_hash}}

    async def value(result):
        return result

    nonces = iter([0, 1])
    estimate = {"estimated": 100, "suggested": 102, "simulation": {"status": 0}}
    monkeypatch.setattr(XianAsync, "get_state", get_state)
    monkeypatch.setattr(XianAsync, "estimate_chi", lambda *_a, **_k: value(estimate))
    monkeypatch.setattr(XianAsync, "get_chain_id", lambda *_a: value("local-test"))
    monkeypatch.setattr(
        "xian_py.transaction.get_nonce_async", lambda *_a, **_k: value(next(nonces))
    )
    monkeypatch.setattr("xian_py.transaction.broadcast_tx_wait_async", broadcast)
    monkeypatch.setattr("transaction_signer.XianAsync", XianAsync)
    monkeypatch.setattr("transaction_signer.CHAIN_ID", "local-test")
    monkeypatch.setattr(xian_server, "CHAIN_ID", "local-test")

    for _ in range(2):
        result = await xian_server.send_tokens(created["private_key"], "b" * 64, amount="1")
        assert isinstance(result, dict), result

    # The first transaction carries the keys, and the second one no longer does.
    assert sent == [b"XIAN\x02", b"XIAN\x01"]


@pytest.mark.parametrize("how", ["listed", "record"])
async def test_the_key_of_an_old_account_is_not_mistaken_for_a_new_one(monkeypatch, how):
    key = "11" * 32
    use_network_with_policy(monkeypatch, STRICT, **{how: (Wallet(key).public_key,)})

    for refusal in (
        await xian_server.create_wallet_from_private_key(key),
        await xian_server.send_tokens(key, "b" * 64, amount="1"),
        await xian_server.sign_message(key, "hello"),
    ):
        assert isinstance(refusal, str), refusal
        assert Wallet(key).public_key in refusal and "XIAN_ACTIVE_BACKUP_FILE" in refusal


async def test_a_phrase_with_an_old_account_says_so_beside_its_new_one(monkeypatch):
    # Wallets made this address of the phrase before June 2026.
    old = "d87ead42a13b3f19a9946a1defac104f72682b82cc1fa680a2a07feed15c705c"
    use_network_with_policy(monkeypatch, STRICT, listed=(old,))

    result = await xian_server.create_hd_wallet_from_mnemonic(MNEMONIC)

    assert result["xian_public_key"] == ADDRESSES[0]
    assert old in result["note"] and "XIAN_ACTIVE_BACKUP_FILE" in result["note"]


async def test_no_message_is_signed_or_encrypted_for_an_address_that_is_not_the_account():
    created = await xian_server.create_wallet()
    key = created["private_key"]

    signed = await xian_server.sign_message(key, "hello")
    encrypted = await xian_server.encrypt_message(key, Wallet().public_key, "hello")

    assert isinstance(signed, str) and "can't sign messages" in signed
    assert isinstance(encrypted, str) and "can't encrypt messages" in encrypted
