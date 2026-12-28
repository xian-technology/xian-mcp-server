"""Explicit local service custody; never enroll or generate recovery keys."""

import os

SIGNING_KEY_SCHEMA = {
    "type": "string",
    "description": "Private key for signing. Omit for a configured active backup.",
}


def signer_available(private_key: str) -> bool:
    return bool(private_key.strip() or os.environ.get("XIAN_ACTIVE_BACKUP_FILE"))


def transaction_wallet(private_key: str, chain_id: str, legacy_factory):
    backup = os.environ.get("XIAN_ACTIVE_BACKUP_FILE")
    if not backup:
        return legacy_factory(private_key.strip())
    from xian_py.signers import load_signing_wallet

    return load_signing_wallet(
        private_key=private_key.strip() or None,
        active_backup_file=backup,
        policy_version=os.environ.get("XIAN_ACCOUNT_POLICY_VERSION"),
        backup_password=os.environ.get("XIAN_BACKUP_PASSWORD"),
        expected_address=os.environ.get("XIAN_SIGNER_ADDRESS"),
        chain_id=chain_id,
    )
