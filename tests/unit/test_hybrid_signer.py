import pytest
from xian_py.account_master import MasterAccountTransitionDraft
from xian_py.hybrid import AccountTransitionDraft
from xian_py.transaction import prepare_transaction
from xian_py.wallet import Wallet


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
    tx = signer.sign_transaction({
        "chain_id": "local-test", "sender": signer.public_key, "nonce": 0,
        "chi_supplied": 500, "contract": "currency", "function": "transfer",
        "kwargs": {"to": "b" * 64, "amount": 1},
    }, vm_profile="xian_vm_v2")
    assert prepare_transaction(tx).submitted_bytes.startswith(b"XIAN\x01")
