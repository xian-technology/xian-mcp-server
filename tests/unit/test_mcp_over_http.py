"""MCP clients that connect to an address instead of starting the server themselves."""

from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

import xian_server
from http_server import HTTP_TOKEN_ENV, create_app
from tool_policy import CHAIN_TEXT_NOTE, MODE_ENV

LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(autouse=True)
def unset(monkeypatch):
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv(HTTP_TOKEN_ENV, raising=False)


@asynccontextmanager
async def _assistant(token=None):
    app = create_app()

    headers = {"Authorization": f"Bearer {token}"} if token else None
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), headers=headers) as client,
        streamable_http_client("http://127.0.0.1:8100/mcp", http_client=client) as (
            reader,
            writer,
            _,
        ),
        ClientSession(reader, writer) as session,
    ):
        yield session, await session.initialize()


async def test_an_assistant_connects_and_calls_a_tool(monkeypatch):
    async def balance(address="", token_contract="currency"):
        return {"address": address, "balance": "5"}

    monkeypatch.setitem(xian_server.TOOL_REGISTRY, "get_balance", balance)
    async with _assistant() as (session, greeting):
        answer = await session.call_tool("get_balance", {"address": "a" * 64})

    assert greeting.serverInfo.name == "xian"
    assert greeting.instructions == CHAIN_TEXT_NOTE
    assert not answer.isError and '"balance": "5"' in answer.content[0].text


async def test_strangers_get_no_tool_that_touches_a_key():
    async with _assistant() as (session, _):
        names = {tool.name for tool in (await session.list_tools()).tools}
        refused = await session.call_tool("create_wallet", {})

    listed = {tool["name"] for tool in TestClient(create_app()).get("/tools").json()}
    assert "get_balance" in names and names == listed
    assert refused.isError and f"{MODE_ENV}=local" in refused.content[0].text


async def test_the_own_server_offers_the_keys_only_with_the_token(monkeypatch):
    monkeypatch.setenv(MODE_ENV, "local")
    monkeypatch.setenv(HTTP_TOKEN_ENV, "secret")

    async with _assistant(token="secret") as (session, _):
        assert "create_wallet" in {tool.name for tool in (await session.list_tools()).tools}
    with TestClient(create_app()) as stranger:
        assert stranger.post("/mcp", json=LIST, headers=HEADERS).status_code == 401


def test_nothing_is_kept_open_between_two_requests():
    with TestClient(create_app()) as client:
        assert client.get("/mcp", headers=HEADERS).status_code == 405
        answer = client.post("/mcp", json=LIST, headers=HEADERS)
        assert answer.status_code == 200 and "mcp-session-id" not in answer.headers


def test_other_servers_that_reuse_the_wrapper_do_not_get_the_tools_of_xian():
    assert TestClient(create_app([])).post("/mcp", json=LIST, headers=HEADERS).status_code == 404
