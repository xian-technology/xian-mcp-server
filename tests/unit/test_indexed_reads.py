"""MCP tools and the SDK must address the same indexed data."""

import json
import os
from base64 import b64encode
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from xian_py import transaction
from xian_py.exception import AbciError

import xian_server


async def test_event_fallback_reads_the_configured_index(monkeypatch):
    monkeypatch.setattr(xian_server, "NODE_URL", "http://127.0.0.1:38085")
    monkeypatch.setattr(
        transaction, "abci_query_async", AsyncMock(side_effect=AbciError("no index"))
    )

    async def body(size):
        yield b'{"data":{"allEvents":{"edges":[{"node":{"id":"16","event":"Paid"}}]}}}'

    response = MagicMock(content_length=None)
    response.content.iter_chunked = body
    post = MagicMock()
    post.return_value.__aenter__.return_value = response
    monkeypatch.setattr(aiohttp.ClientSession, "post", post)

    events = await xian_server.list_events("con_order", "Paid", after_id=15)

    assert events[0]["id"] == 16
    assert post.call_args.args[0] == os.environ["XIAN_GRAPHQL"]


async def test_event_and_state_reads_keep_exact_text(monkeypatch):
    paths = []

    async def query(url, path, **kwargs):
        paths.append(path)
        payload = "entry" if path.startswith("/get/") else []
        return {
            "result": {
                "response": {
                    "value": b64encode(json.dumps(payload).encode()).decode(),
                    "info": "json",
                }
            }
        }

    monkeypatch.setattr(transaction, "abci_query_async", query)
    key = "con_order.notes:invoice  "
    state = await xian_server.get_state(key)
    assert await xian_server.get_state_history(key) == []
    assert await xian_server.list_events("con_order", " Paid ") == []
    assert paths == [
        f"/get/{key}",
        f"/state_history/{key}/limit=100/offset=0",
        "/events/con_order/ Paid /limit=100/offset=0",
    ]
    assert state == {"state_key": key, "state_value": "entry"}


async def test_state_history_fallback_uses_the_same_key(monkeypatch):
    key = "con_order.notes:invoice  "
    monkeypatch.setattr(
        transaction, "abci_query_async", AsyncMock(side_effect=AbciError("no index"))
    )
    graphql = AsyncMock(return_value=[])
    monkeypatch.setattr(xian_server, "_graphql_get_state_changes", graphql)

    assert await xian_server.get_state_history(key) == []
    assert graphql.await_args.kwargs["condition"] == {"key": key}
