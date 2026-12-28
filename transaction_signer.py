"""The account behind a key, a recovery phrase or the configured backup file.

Nothing here registers an account or replaces its keys.
"""

import asyncio
import os

from xian_py import Wallet, XianAsync
from xian_py.hybrid import committed_policy_version

from xian_connection import CHAIN_ID, CLIENT_CONFIG, NODE_URL

SIGNING_KEY_SCHEMA = {
    "type": "string",
    "description": (
        "Private key for signing, as the wallet tools return it. Omit for a configured active backup."
    ),
}

NEEDS_NEW_KEYS = (
    "from the old network, whose key can't send anything here. Its owner gives it new keys in a "
    'Xian wallet ("Protect your account"). Then this server signs with its active backup file: '
    "set XIAN_ACTIVE_BACKUP_FILE."
)


def signer_available(private_key: str) -> bool:
    return bool(private_key.strip() or os.environ.get("XIAN_ACTIVE_BACKUP_FILE"))


def _network():
    return XianAsync(NODE_URL, chain_id=CHAIN_ID, config=CLIENT_CONFIG)


async def _is_strict(xian) -> bool:
    """On a strict network an Ed25519 address can receive, but nobody can move it from there."""
    policy = await xian.get_state("_accounts", "policy")
    return policy is not None and committed_policy_version(policy) == 2


async def _old_accounts(xian, secret: str) -> list[str]:
    from xian_py.account import account_to_show
    from xian_py.upgrade import old_wallets

    shown = (account_to_show(xian, address, None) for address in old_wallets(secret))
    return [address for address in await asyncio.gather(*shown) if address is not None]


async def account_of_key(private_key: str):
    """The account that this key opens on the network in use."""
    old = Wallet(private_key.strip())
    async with _network() as xian:
        if not await _is_strict(xian):
            return old
        if await _old_accounts(xian, old.private_key):
            raise ValueError(f"This is the key of the account {old.public_key} {NEEDS_NEW_KEYS}")
    return _account_wallet()(old.private_key)


async def account_of_phrase(phrase: str, index: int, *, restored: bool):
    """The account of a recovery phrase, and what its owner should know about it."""
    async with _network() as xian:
        if not await _is_strict(xian):
            return Wallet.from_mnemonic(phrase, account_index=index), None
        note = (
            "The recovery phrase opens this account in every Xian wallet: write it down, there is "
            "no other way back. The private key works in this server and xian-tech-py only."
        )
        for address in await _old_accounts(xian, phrase) if restored else ():
            note += f" The phrase also has the account {address} {NEEDS_NEW_KEYS}"
    return _account_wallet().from_mnemonic(phrase, index), note


def secret_of(wallet) -> str:
    """The private key as every tool here takes it back."""
    return wallet.private_key if isinstance(wallet, Wallet) else wallet.master_seed


def _account_wallet():
    from xian_py.account import AccountWallet

    return AccountWallet


async def transaction_wallet(private_key: str, chain_id: str):
    backup = os.environ.get("XIAN_ACTIVE_BACKUP_FILE")
    if not backup:
        return await account_of_key(private_key)
    from xian_py.signers import load_signing_wallet

    return load_signing_wallet(
        private_key=private_key.strip() or None,
        active_backup_file=backup,
        policy_version=os.environ.get("XIAN_ACCOUNT_POLICY_VERSION"),
        backup_password=os.environ.get("XIAN_BACKUP_PASSWORD"),
        expected_address=os.environ.get("XIAN_SIGNER_ADDRESS"),
        chain_id=chain_id,
    )
