import os

import pytest

os.environ.setdefault("XIAN_NODE_URL", "http://127.0.0.1:26657")
os.environ.setdefault("XIAN_CHAIN_ID", "xian-local-1")
os.environ.setdefault("XIAN_GRAPHQL", "http://127.0.0.1:5000/graphql")
os.environ.setdefault("XIAN_INCLUDE_RAW", "false")

from tests.shared import use_network_with_policy  # noqa: E402


@pytest.fixture(autouse=True)
def ordinary_network(request, monkeypatch):
    """Offline, a key meets a network that accepts Ed25519 accounts."""
    if request.path.parent.name == "unit":
        use_network_with_policy(monkeypatch, None)
