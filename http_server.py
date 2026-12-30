#!/usr/bin/env python3
"""
Generic HTTP wrapper for MCP tool servers.

Exposes any MCP server's TOOL_SPECS as a simple REST API:

    GET  /tools              → list available tools with schemas
    POST /tools/{tool_name}  → call a tool with JSON body
    POST /mcp                → the Xian tools for MCP clients (Streamable HTTP)

This allows MCP tools to be consumed by HTTP clients (web apps,
other APIs, AI tool-calling loops) without needing stdio.

Usage:
    # Standalone
    python http_server.py

    # Or import and mount in your own FastAPI app
    from http_server import create_app
    app = create_app()

Environment:
    HTTP_HOST  — bind address (default: 127.0.0.1)
    HTTP_PORT  — bind port    (default: 8100)
    XIAN_MCP_HTTP_TOKEN — optional bearer token; required in local mode
                          or for non-loopback binds
    XIAN_MCP_MODE — public (default) or local, which adds the tools that handle keys
    XIAN_MCP_HTTP_CORS_ORIGINS — comma-separated browser origins to allow
"""

from __future__ import annotations

import ipaddress
import logging
import os
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from inspect import signature
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from logging_setup import configure_logging, exception_context, request_context
from serialization import normalize_for_transport
from tool_policy import (
    CHAIN_TEXT_NOTE,
    MODE_ENV,
    server_mode,
    tool_is_available,
    tool_unavailable_message,
)

logger = logging.getLogger(__name__)

HTTP_HOST_ENV = "HTTP_HOST"
HTTP_PORT_ENV = "HTTP_PORT"
HTTP_TOKEN_ENV = "XIAN_MCP_HTTP_TOKEN"
HTTP_CORS_ORIGINS_ENV = "XIAN_MCP_HTTP_CORS_ORIGINS"
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = "8100"


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _configured_cors_origins() -> list[str]:
    origins = _split_csv(os.environ.get(HTTP_CORS_ORIGINS_ENV, ""))
    if "*" in origins:
        raise RuntimeError(
            f"{HTTP_CORS_ORIGINS_ENV} must list explicit origins; wildcard CORS is not allowed"
        )
    return origins


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _token_required_reason(bind_host: str) -> str | None:
    if os.environ.get(HTTP_TOKEN_ENV, ""):
        return f"{HTTP_TOKEN_ENV} is set"
    if server_mode("public") == "local":
        return f"{MODE_ENV}=local offers the tools that handle keys"
    if not _is_loopback_host(bind_host):
        return f"{HTTP_HOST_ENV}={bind_host} is not a loopback bind"
    return None


def _require_http_auth(request: Request, *, bind_host: str) -> None:
    reason = _token_required_reason(bind_host)
    if reason is None:
        return

    expected_token = os.environ.get(HTTP_TOKEN_ENV, "")
    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail=(
                f"{HTTP_TOKEN_ENV} is required because {reason}. "
                "Set a bearer token, or use public mode on 127.0.0.1."
            ),
        )

    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if (
        separator != " "
        or scheme.lower() != "bearer"
        or not secrets.compare_digest(token.encode(), expected_token.encode())
    ):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


class _McpEndpoint:
    """MCP over HTTP. Every request stands alone, so nothing is kept between two of them."""

    def __init__(self, server: Server, bind_host: str) -> None:
        self._server = server
        self._bind_host = bind_host

    @asynccontextmanager
    async def lifespan(self, _app: FastAPI) -> AsyncIterator[None]:
        self._sessions = StreamableHTTPSessionManager(
            self._server, json_response=True, stateless=True
        )
        async with self._sessions.run():
            yield

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        _require_http_auth(Request(scope), bind_host=self._bind_host)
        await self._sessions.handle_request(scope, receive, send)


async def _invoke_tool(tool_name: str, entry: dict[str, Any], body: dict[str, Any]) -> JSONResponse:
    with request_context(tool_name):
        try:
            entry["signature"].bind(**body)
        except TypeError as ex:
            logger.warning(
                "Invalid tool arguments",
                extra={
                    **exception_context(ex),
                    "tool": tool_name,
                    "reason": "invalid_arguments",
                },
            )
            raise HTTPException(
                status_code=422,
                detail=f"Invalid arguments for {tool_name}: {ex}",
            ) from ex

        try:
            result = await entry["handler"](**body)
        except Exception as ex:
            logger.error(
                "Tool execution failed",
                extra={
                    **exception_context(ex),
                    "tool": tool_name,
                    "reason": "tool_execution_failed",
                },
            )
            raise HTTPException(
                status_code=500,
                detail="Tool execution failed",
            ) from ex

    if isinstance(result, str) and result.startswith("❌"):
        return JSONResponse(
            status_code=400,
            content={"error": result[2:].strip()},
        )

    return JSONResponse(content={"result": normalize_for_transport(result)})


def create_app(
    tool_specs: list[dict[str, Any]] | None = None,
    *,
    bind_host: str | None = None,
) -> FastAPI:
    """Create the HTTP wrapper app.

    Parameters
    ----------
    tool_specs:
        List of tool spec dicts, each with ``name``, ``description``,
        ``schema``, and ``handler`` keys.  If *None*, imports
        ``TOOL_SPECS`` from ``xian_server`` (the default MCP server
        in this repo) and answers MCP clients at ``/mcp`` too.
    """
    bind_host = bind_host or os.environ.get(HTTP_HOST_ENV, DEFAULT_HTTP_HOST)
    mcp_endpoint = None
    if tool_specs is None:
        from xian_server import TOOL_SPECS, mcp_server

        tool_specs = TOOL_SPECS
        mcp_endpoint = _McpEndpoint(mcp_server("public"), bind_host)

    # Build lookup: name -> {spec, handler}
    registry: dict[str, dict[str, Any]] = {}
    for spec in tool_specs:
        registry[spec["name"]] = {
            "description": spec["description"],
            "schema": spec["schema"],
            "spec": spec,
            "handler": spec["handler"],
            "signature": signature(spec["handler"]),
        }

    app = FastAPI(
        title="MCP HTTP Bridge",
        summary="REST API bridge for MCP tool servers.",
        description=CHAIN_TEXT_NOTE,
        version="1.0.0",
        lifespan=mcp_endpoint and mcp_endpoint.lifespan,
    )
    if mcp_endpoint:
        app.router.routes.append(Route("/mcp", mcp_endpoint, methods=["POST"]))

    cors_origins = _configured_cors_origins()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["authorization", "content-type"],
        )

    @app.get("/tools")
    async def list_tools(request: Request) -> list[dict[str, Any]]:
        """List all available tools with their schemas."""
        _require_http_auth(request, bind_host=bind_host)
        mode = server_mode("public")
        return [
            {
                "name": name,
                "description": entry["description"],
                "parameters": entry["schema"],
            }
            for name, entry in registry.items()
            if tool_is_available(entry["spec"], mode)
        ]

    @app.post("/tools/{tool_name}")
    async def call_tool(
        request: Request,
        tool_name: str,
        body: dict[str, Any] | None = None,
    ) -> JSONResponse:
        """Call a tool by name with JSON arguments."""
        _require_http_auth(request, bind_host=bind_host)
        entry = registry.get(tool_name)
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown tool: {tool_name}. Use GET /tools to list available tools.",
            )
        if not tool_is_available(entry["spec"], server_mode("public")):
            raise HTTPException(
                status_code=403,
                detail=tool_unavailable_message(tool_name),
            )

        return await _invoke_tool(tool_name, entry, body or {})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "tools": str(len(registry))}

    return app


def run_http_server() -> None:
    import uvicorn

    configure_logging()
    try:
        logger.info("Mode: %s", server_mode("public"))
    except ValueError as ex:
        sys.exit(str(ex))

    host = os.environ.get(HTTP_HOST_ENV, DEFAULT_HTTP_HOST)
    port = int(os.environ.get(HTTP_PORT_ENV, DEFAULT_HTTP_PORT))

    logger.info("Starting MCP HTTP Bridge on %s:%d", host, port)
    uvicorn.run(create_app(bind_host=host), host=host, port=port, log_config=None, access_log=False)


if __name__ == "__main__":
    run_http_server()
