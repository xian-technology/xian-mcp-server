"""Exercise both transports against a simulated HTTP origin."""

import base64
import hashlib
import io
import json
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

import xian_server
from http_server import HTTP_TOKEN_ENV, create_app
from tool_policy import UNSAFE_WALLET_TOOLS_ENV

PIN = {"slug": "market", "version": "2.0.0+build.2"}
CODE = "def demo():\r\n    return '€'\r\n"
BASE = "/api/v1/packages"
PATH = BASE + "/market/releases/2.0.0+build.2"


def digest(data):
    return hashlib.sha256(data).hexdigest()


MEMBER = {"name": "con_swap", "path": "src/swap.py", "sha256": digest(CODE.encode())}
SOURCE = {
    **MEMBER,
    "package": "market",
    "release": PIN["version"],
    "version": "1.0.0",
    "source_code": CODE,
}
GET_SOURCE = {**PIN, "name": MEMBER["name"], "expected_sha256": MEMBER["sha256"]}


def bundle(path=MEMBER["path"], code=CODE, extra=False, slug="market"):
    manifest = json.dumps(
        {
            "schema": "xian.contract_bundle.v1",
            "schema_version": 1,
            "name": slug,
            "version": PIN["version"],
            "contracts": [{**MEMBER, "path": path}],
        }
    ).encode()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("contract-bundle.json", manifest)
        archive.writestr(path, code)
        if extra:
            archive.writestr("other.py", "surprise")
    return data.getvalue(), {**PIN, "expected_manifest_sha256": digest(manifest)}


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.delenv(UNSAFE_WALLET_TOOLS_ENV, raising=False)
    monkeypatch.delenv(HTTP_TOKEN_ENV, raising=False)
    monkeypatch.setenv("XIAN_HUB_URL", "http://localhost:8378/")
    routes = {}

    async def serve(self, request):
        assert request.method == "GET"
        assert request.url.host == "localhost" and request.url.port == 8378
        response = routes[request.url.path]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve)
    return routes


async def call(name, params):
    result = await xian_server.call_tool("hub_" + name, params)
    assert isinstance(result, list), result
    return json.loads(result[0].text)


async def test_browse_and_pin_without_wallet(hub):
    tools = {t.name for t in await xian_server.list_tools()}
    assert {
        "hub_search_packages",
        "hub_get_release",
        "hub_get_source",
        "hub_download_package",
    } <= tools
    page = {"items": [PIN], "offset": 1, "total": 2}
    hub[BASE] = httpx.Response(200, json=page)
    args = {"query": "demo & swap", "kind": "product", "limit": 1, "offset": 1}
    assert await call("search_packages", args) == page
    assert dict(hub[BASE].request.url.params) == {k: str(v) for k, v in args.items()}
    release = {**PIN, "versions": [PIN["version"]], "contracts": [MEMBER]}
    hub[BASE + "/market"] = httpx.Response(200, json=release)
    hub[PATH] = httpx.Response(200, json=release)
    assert await call("get_release", {"slug": "market"}) == release
    assert await call("get_release", PIN) == release
    hub[PATH + "/contracts/con_swap"] = httpx.Response(200, json=SOURCE)
    assert await call("get_source", GET_SOURCE) == SOURCE


def test_download_http(hub):
    data, args = bundle()
    hub[PATH + "/archive"] = httpx.Response(200, content=data)
    response = TestClient(create_app()).post("/tools/hub_download_package", json=args)
    assert response.status_code == 200
    result = response.json()["result"]
    assert base64.b64decode(result["archive_base64"]) == data
    assert result["manifest_sha256"] == args["expected_manifest_sha256"]
    assert result["filename"] == "market-2.0.0+build.2.zip"


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "con_other"},
        {"source_code": "modified"},
        {"release": "1.0.0"},
        {"sha256": "0" * 64},
    ],
)
async def test_source_integrity(hub, changes):
    hub[PATH + "/contracts/con_swap"] = httpx.Response(200, json={**SOURCE, **changes})
    result = await xian_server.call_tool("hub_get_source", GET_SOURCE)
    assert result.isError and "integrity" in result.content[0].text


@pytest.mark.parametrize(
    "options",
    [
        {"code": "wrong"},
        {"path": "../escape.py"},
        {"extra": True},
        {"slug": "other"},
        {"path": "/abs.py"},
        {"path": "a\\b.py"},
        {"path": "a/./b.py"},
        {"path": "a.txt"},
    ],
)
async def test_archive_integrity(hub, options):
    data, args = bundle(**options)
    hub[PATH + "/archive"] = httpx.Response(200, content=data)
    result = await xian_server.call_tool("hub_download_package", args)
    assert result.isError and "integrity" in result.content[0].text


async def test_independent_pins(hub):
    data, args = bundle()
    hub[PATH + "/archive"] = httpx.Response(200, content=data)
    hub[PATH + "/contracts/con_swap"] = httpx.Response(200, json=SOURCE)
    for name, params, key in [
        ("download_package", args, "expected_manifest_sha256"),
        ("get_source", GET_SOURCE, "expected_sha256"),
    ]:
        result = await xian_server.call_tool("hub_" + name, {**params, key: "0" * 64})
        assert result.isError and "integrity" in result.content[0].text


@pytest.mark.parametrize(
    "tool,args",
    [
        ("search_packages", {"limit": True}),
        ("search_packages", {"limit": 101}),
        ("search_packages", {"kind": "unknown"}),
        ("get_release", {"slug": "../bad"}),
        ("get_release", {**PIN, "version": "../bad"}),
        ("get_source", {**GET_SOURCE, "name": "con_a/../../x"}),
        ("download_package", PIN),
        ("search_packages", {"url": "https://example.com"}),
    ],
)
def test_bad_input_never_reaches_hub(hub, tool, args):
    response = TestClient(create_app()).post("/tools/hub_" + tool, json=args)
    assert response.status_code == 400
    assert "Invalid" in response.json()["error"]


@pytest.mark.parametrize(
    "reply,expected",
    [
        (httpx.Response(404), "404"),
        (httpx.Response(409), "409"),
        (httpx.Response(302, headers={"Location": "https://example.com"}), "302"),
        (httpx.ReadTimeout("private detail"), "unreachable"),
        (httpx.Response(200, text="<html>"), "invalid"),
        (httpx.Response(200, json={}), "invalid"),
    ],
)
async def test_remote_errors(hub, reply, expected):
    hub[BASE] = reply
    result = await xian_server.call_tool("hub_search_packages", {})
    assert result.isError and expected in result.content[0].text
    assert "private detail" not in result.content[0].text


@pytest.mark.parametrize(
    "origin",
    [
        "file:///tmp",
        "http://",
        "http://user:secret@localhost",
        "http://localhost/api",
        "https://localhost/#fragment",
        "http://localhost:bad",
    ],
)
async def test_invalid_configuration(hub, monkeypatch, origin):
    monkeypatch.setenv("XIAN_HUB_URL", origin)
    result = await xian_server.call_tool("hub_search_packages", {})
    assert result.isError and "Invalid XIAN_HUB_URL" in result.content[0].text
    assert "secret" not in result.content[0].text


async def test_unexpected_lists(hub):
    hub[BASE] = httpx.Response(200, json={"items": {}})
    hub[PATH] = httpx.Response(200, json={**PIN, "contracts": {}, "versions": [PIN["version"]]})
    for tool, args in [("hub_search_packages", {}), ("hub_get_release", PIN)]:
        result = await xian_server.call_tool(tool, args)
        assert result.isError and "invalid" in result.content[0].text


async def test_bounded_download(hub, monkeypatch):
    page = {"items": [], "total": 0, "offset": 0}
    body = json.dumps(page).encode()
    monkeypatch.setattr("hub_tools.MAX_BYTES", len(body))
    hub[BASE] = httpx.Response(200, content=body)
    assert await call("search_packages", {}) == page
    assert "kind" not in hub[BASE].request.url.params
    hub[BASE] = httpx.Response(200, content=body + b" ")
    result = await xian_server.call_tool("hub_search_packages", {})
    assert result.isError and "size limit" in result.content[0].text


async def test_archive_rejects_symlink_and_limits_uncompressed_bytes(hub, monkeypatch):
    import stat

    data, args = bundle()
    with zipfile.ZipFile(io.BytesIO(data)) as original:
        linked = io.BytesIO()
        with zipfile.ZipFile(linked, "w") as archive:
            for info in original.infolist():
                if info.filename.endswith(".py"):
                    info.external_attr = stat.S_IFLNK << 16
                archive.writestr(info, original.read(info))
    path = PATH + "/archive"
    hub[path] = httpx.Response(200, content=linked.getvalue())
    result = await xian_server.call_tool("hub_download_package", args)
    assert result.isError and "integrity" in result.content[0].text
    # Use compressible source to exercise the separate uncompressed size bound.
    monkeypatch.setitem(MEMBER, "sha256", digest(b"a" * 4096))
    data, args = bundle(code="a" * 4096)
    with zipfile.ZipFile(io.BytesIO(data)) as original:
        limit = sum(f.file_size for f in original.infolist())
    hub[path] = httpx.Response(200, content=data)
    monkeypatch.setattr("hub_tools.MAX_BYTES", limit)
    assert (await call("download_package", args))["manifest_sha256"] == args[
        "expected_manifest_sha256"
    ]
    monkeypatch.setattr("hub_tools.MAX_BYTES", limit - 1)
    result = await xian_server.call_tool("hub_download_package", args)
    assert result.isError and "integrity" in result.content[0].text


async def test_archive_accepts_uppercase_member_hash_like_hub_importer(hub, monkeypatch):
    monkeypatch.setitem(MEMBER, "sha256", MEMBER["sha256"].upper())
    data, args = bundle()
    hub[PATH + "/archive"] = httpx.Response(200, content=data)
    result = await call("download_package", args)
    assert base64.b64decode(result["archive_base64"]) == data
