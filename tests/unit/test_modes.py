"""What the server offers on the user's own computer, and what everywhere else."""

import pytest
from fastapi.testclient import TestClient

import xian_server
from http_server import HTTP_TOKEN_ENV, create_app
from tool_policy import MODE_ENV, server_mode

KEY_TOOLS = {"create_wallet", "send_tokens", "sign_message", "dex_submit_swap"}


@pytest.fixture(autouse=True)
def unset(monkeypatch):
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv(HTTP_TOKEN_ENV, raising=False)


async def _stdio_tools():
    return {tool.name for tool in await xian_server.list_tools()}


async def test_an_assistant_on_the_same_computer_gets_every_tool():
    assert KEY_TOOLS <= await _stdio_tools()


async def test_public_mode_offers_no_tool_that_touches_a_key(monkeypatch):
    monkeypatch.setenv(MODE_ENV, " Public ")

    names = await _stdio_tools()
    refused = await xian_server.call_tool("create_wallet", {})

    assert not KEY_TOOLS & names
    assert {"get_balance", "dex_plan_swap", "verify_signature"} <= names
    assert refused.isError and f"{MODE_ENV}=local" in refused.content[0].text
    for spec in xian_server.TOOL_SPECS:
        if spec["name"] in names:
            assert not {"private_key", "mnemonic"} & set(spec["schema"]["properties"]), spec["name"]


def test_http_is_public_until_somebody_says_that_it_is_local(monkeypatch):
    listed = {tool["name"] for tool in TestClient(create_app()).get("/tools").json()}
    assert "get_balance" in listed and not KEY_TOOLS & listed

    monkeypatch.setenv(MODE_ENV, "local")
    assert TestClient(create_app()).get("/tools").status_code == 503

    monkeypatch.setenv(HTTP_TOKEN_ENV, "secret")
    answer = TestClient(create_app()).get("/tools", headers={"Authorization": "Bearer secret"})
    assert KEY_TOOLS <= {tool["name"] for tool in answer.json()}


@pytest.mark.parametrize("value", ["privat", "1", "true"])
def test_a_mode_that_does_not_exist_starts_nothing(monkeypatch, value):
    monkeypatch.setenv(MODE_ENV, value)
    with pytest.raises(ValueError, match="local or public"):
        server_mode("local")


@pytest.mark.parametrize("value", ["0", "1", "false"])
def test_the_old_switch_is_not_ignored_silently(monkeypatch, value):
    monkeypatch.setenv("XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS", value)
    with pytest.raises(ValueError, match=MODE_ENV):
        server_mode("local")


@pytest.mark.parametrize("start", ["xian_server.run_cli", "http_server.run_http_server"])
def test_a_wrong_mode_ends_the_start_with_one_readable_line(monkeypatch, start):
    import importlib

    module, name = start.split(".")
    monkeypatch.setenv(MODE_ENV, "everything")
    with pytest.raises(SystemExit, match="local or public"):
        getattr(importlib.import_module(module), name)()
