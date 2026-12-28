TEST_PRIVATE_KEY = "b93ffd38047268fd0f6c56fe1f529d6f87432b0b23f4cc8cfe67bfa63b340224"
TEST_ADDRESS = "c4fe8a0bf7a23d5830dde3781abbf2c64ed9f2a6bf052ca1ee48c0ea78e9a724"

TEST_MNEMONIC = (
    "donor drink mushroom cave pull hunt execute middle assault group "
    "airport middle evidence umbrella almost heart coin volume swap "
    "pill husband defy mango equal"
)

TEST_TX_HASH = "E18080A7ABD51EC135CD0ADD8836F10807700DEF7AF920592F4D81E68CA5E548"
TEST_CONTRACT = "currency"
TEST_STATE_KEY = (
    "currency.balances:c4fe8a0bf7a23d5830dde3781abbf2c64ed9f2a6bf052ca1ee48c0ea78e9a724"
)
TEST_RECIPIENT_ADDRESS = "081e233f4e122a5fd79ff3c44f9d58848c3214f7110130936661394403100a9a"

TEST_MESSAGE = "Hello XIAN Testnet"

TEST_SENDER_PUBLIC_KEY = "c4fe8a0bf7a23d5830dde3781abbf2c64ed9f2a6bf052ca1ee48c0ea78e9a724"
TEST_SENDER_PRIVATE_KEY = "b93ffd38047268fd0f6c56fe1f529d6f87432b0b23f4cc8cfe67bfa63b340224"
TEST_RECEIVER_PUBLIC_KEY = "d1cb00bd98f59a72f10516adf49f1b280e4d20dffbeeaa53e63c37d940555a1c"
TEST_RECEIVER_PRIVATE_KEY = "e77263bd53c54fc446ac620d71efb2197745d2b113be861afd18040a33e11104"

TEST_TOKEN_SYMBOL = "XIAN"
TEST_TOKEN_CONTRACT = "currency"
TEST_DEX_TOKEN = "con_test_token"
TEST_DEX_BASE = "currency"


def use_network_with_policy(
    monkeypatch, policy: dict | None, *, listed: tuple = (), record: tuple = ()
) -> None:
    """Let a key meet a network with this account policy, or an ordinary one.

    ``listed`` and ``record`` are addresses of the old network: before and after their upgrade.
    """

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_state(self, contract, name, *keys):
            assert contract == "_accounts"
            if name == "policy":
                return policy
            if name == "records":
                return {"epoch": 1} if keys[0] in record else None
            return True if keys[-1] in listed else None

    monkeypatch.setattr("transaction_signer.XianAsync", Client)
