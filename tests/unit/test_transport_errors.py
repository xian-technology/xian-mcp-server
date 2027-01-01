"""Transport diagnostics must not echo the operator's endpoint into a tool reply."""

from dataclasses import replace

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from xian_py.exception import TransportError

import dex_tools
import xian_connection
import xian_server
from http_server import HTTP_TOKEN_ENV, create_app
from tool_policy import MODE_ENV


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("get_balance", {"address": "alice"}),
        ("get_token_balances", {"address": "alice"}),
        ("list_events", {"contract": "currency", "event": "Transfer"}),
        ("dex_get_pair", {"pair_id": 1}),
    ],
)
async def test_public_tool_transport_errors_omit_upstream_urls(monkeypatch, name, arguments):
    async def unavailable(request):
        return web.json_response({}, status=503, reason="private-proxy")

    monkeypatch.setenv(MODE_ENV, "public")
    monkeypatch.delenv(HTTP_TOKEN_ENV, raising=False)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", unavailable)
    async with TestServer(app) as upstream:
        graphql = str(upstream.make_url("/operator-path/graphql"))
        monkeypatch.setattr(xian_connection, "GRAPHQL_URL", graphql)
        config = xian_connection.CLIENT_CONFIG
        config = replace(config, graphql_url=graphql, retry=replace(config.retry, max_attempts=1))
        for module in (xian_server, dex_tools):
            monkeypatch.setattr(module, "NODE_URL", str(upstream.make_url("/operator-path")))
            monkeypatch.setattr(module, "CLIENT_CONFIG", config)

        result = await xian_server.call_tool(name, arguments, default="public")
        assert result.isError
        transport = httpx.ASGITransport(app=create_app())
        async with httpx.AsyncClient(base_url="http://test", transport=transport) as client:
            response = await client.post(f"/tools/{name}", json=arguments)
        for reply in (result.content[0].text, response.text):
            assert "503" in reply
            assert "operator-path" not in reply
            assert "private-proxy" not in reply
            assert "127.0.0.1" not in reply


def test_plan_failure_keeps_recovery_hash_without_raw_transport_diagnostics():
    pending = "ab" * 32
    error = TransportError("operator-path", details={"tx_hash": pending})
    result = dex_tools._plan_submission_error(error, [])
    assert result["pending_tx_hash"] == pending
    assert "operator-path" not in result["error"]
