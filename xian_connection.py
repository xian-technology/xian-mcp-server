"""Connection settings shared by MCP and HTTP tools for the fresh chain."""

import logging
import os
import re

import aiohttp
from xian_py import XianClientConfig
from xian_py.exception import RpcError, TransportError, TxTimeoutError, XianException

from logging_setup import exception_context

CHAIN_ID = os.environ.get("XIAN_CHAIN_ID", "xian-local-1")
NODE_URL = os.environ.get("XIAN_NODE_URL", "http://127.0.0.1:26657")
GRAPHQL_URL = os.environ.get("XIAN_GRAPHQL", "http://127.0.0.1:5000/graphql")
CLIENT_CONFIG = XianClientConfig(vm_profile="xian_vm_v2", graphql_url=GRAPHQL_URL)

logger = logging.getLogger(__name__)


SUBMISSION_ERRORS = (TransportError, RpcError, TxTimeoutError)


def tool_error_message(exc: Exception) -> str:
    """Keep operator URLs and request payloads out of transport failures."""
    if not isinstance(exc, (TransportError, aiohttp.ClientError, TimeoutError)):
        return str(exc)
    source = exc.__cause__ if isinstance(exc, TransportError) else exc
    if isinstance(source, aiohttp.ClientResponseError) and type(source.status) is int:
        return f"Upstream request failed (HTTP {source.status})"
    return "Upstream request failed"


def pending_tx_hash(exc: XianException) -> str | None:
    """Only expose a usable recovery hash from a failed submission."""
    value = exc.details.get("tx_hash")
    if isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{64}", value):
        return value
    return None


async def fetch_graphql(
    query: str,
    variables: dict | None = None,
    endpoint: str | None = None,
    headers: dict | None = None,
    timeout: float = 5.0,
) -> dict:
    """
    Execute a GraphQL query and return the results.
    """
    variables = variables or {}
    endpoint = endpoint or GRAPHQL_URL

    default_headers = {"Content-Type": "application/json"}
    if headers:
        default_headers.update(headers)

    payload = {"query": query, "variables": variables}

    async with aiohttp.ClientSession() as session:
        try:
            async with session.post(
                endpoint,
                json=payload,
                headers=default_headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                response.raise_for_status()
                result = await response.json()

                if "errors" in result:
                    error_msg = ", ".join(err.get("message", str(err)) for err in result["errors"])
                    raise Exception(f"GraphQL errors: {error_msg}")

                return result.get("data", {})

        except Exception as ex:
            logger.error("Error fetching GraphQL", extra=exception_context(ex))
            raise
