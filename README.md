# xian-mcp-server

[![CI](https://github.com/xian-technology/xian-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/xian-technology/xian-mcp-server/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

`xian-mcp-server` connects AI assistants to the Xian blockchain. Claude Desktop, LM Studio
and other clients of the Model Context Protocol (MCP) can read balances, contracts and
blocks through it, find contracts in Xian Hub, quote DEX trades, create accounts and sign
transactions. Scripts and web apps use the same tools over HTTP.

> **For your own computer.** In local mode the server handles private keys, and your
> assistant sees them. Do not expose it to the internet or use it with production wallets.
> Everywhere else, use [public mode](#local-and-public-mode).

The [guide on the docs site](https://docs.xian.technology/tools/mcp-server) introduces it.
[CLAUDE.md](CLAUDE.md) is the full tool reference, written for AI assistants.

## Overview

```mermaid
flowchart LR
  Assistant["AI assistant or script"] --> Transport["MCP or HTTP REST"]
  Transport --> Catalog["Shared tool catalog"]
  Catalog --> SDK["xian-tech-py"]
  SDK --> Node["Xian node RPC"]
  SDK --> Live["Xian live events"]
  SDK --> BDS["BDS indexed APIs"]
  Catalog --> Hub["Xian Hub"]
  Catalog --> Wallets["Local wallet operations"]
  Catalog --> Crypto["Local crypto helpers"]
  Catalog --> DEX["DEX tools"]
```

| Mode | Transport | For |
| --- | --- | --- |
| **MCP** | JSON-RPC over stdin and stdout | Claude Desktop, LM Studio, other MCP clients |
| **HTTP** | MCP at `/mcp`, and plain JSON | MCP clients that connect to an address, web apps, scripts |

| Tools | Names |
| --- | --- |
| Xian Hub | `hub_search_packages`, `hub_get_release`, `hub_get_source`, `hub_download_package` |
| Balances and transactions | `get_balance`, `get_token_balances`, `get_transaction`, `simulate_transaction`, `send_tokens`, `send_transaction` |
| Contracts and state | `get_contract_source`, `get_state` |
| Tokens | `get_token_contract_by_symbol`, `get_token_data_by_contract` |
| DEX discovery and planning | `dex_list_pairs`, `dex_get_pair`, `dex_quote_exact_in`, `dex_quote_exact_out`, `dex_plan_swap`, `dex_plan_add_liquidity`, `dex_plan_remove_liquidity` |
| DEX events and market data | `dex_wait_live_event`, `dex_list_events`, `dex_market_history` |
| DEX submission | `dex_submit_swap`, `dex_submit_add_liquidity`, `dex_submit_remove_liquidity`, and the single-pair helpers `buy_on_dex`, `sell_on_dex` |
| Indexed data (BDS) | `get_bds_status`, `get_developer_rewards`, `list_blocks`, `get_block`, `get_block_by_hash`, `get_indexed_tx`, `list_txs_for_block`, `list_txs_by_sender`, `list_txs_by_contract`, `get_events_for_tx`, `list_events`, `get_state_history`, `get_state_for_tx`, `get_state_for_block` |
| Wallets | `create_wallet`, `create_wallet_from_private_key`, `create_hd_wallet`, `create_hd_wallet_from_mnemonic` |
| Crypto | `sign_message`, `verify_signature`, `encrypt_message`, `decrypt_message` |

[docs/TOOLS.md](docs/TOOLS.md) explains amounts, transaction results, DEX plans and how to
replay events.

Balance and developer reward reads use the exact account key, including any surrounding
spaces. If the node cannot serve the indexed summary, the GraphQL fallback checks every
page before reporting totals. A reward belongs to its source contract, which may differ
from the contract that received the transaction.

## Quick Start

### Without Installing

`https://mcp.xian.technology` is this server in public mode. It reads the test network
`xian-devnet-1` and has no tool that needs a key. Add the address as a custom connector in
Claude, or in Claude Code:

```bash
claude mcp add --transport http xian https://mcp.xian.technology
```

To create accounts, sign or send, run the server on your own computer.

### On Your Computer

You need Docker, or Python 3.14 with [`uv`](https://docs.astral.sh/uv/). The tools read
from a node; without one, only the Hub tools, `verify_signature` and `decrypt_message` work.

```bash
git clone https://github.com/xian-technology/xian-mcp-server.git
cd xian-mcp-server
docker build --target pypi -t xian-mcp-server .
```

Check that it answers and lists its tools:

```bash
docker run --rm xian-mcp-server python scripts/smoke_stdio.py
# or, without Docker:
uv run python scripts/smoke_stdio.py
```

### Claude Desktop

Edit the configuration file:

| System | File |
| --- | --- |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

```json
{
  "mcpServers": {
    "xian": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "xian-mcp-server"]
    }
  }
}
```

Quit Claude Desktop completely and start it again.

### LM Studio

In the **Program** sidebar, choose **Install → Edit mcp.json** and add the entry below. LM
Studio reloads its servers when you save the file.

```json
{
  "xian": {
    "command": "docker",
    "args": ["run", "-i", "--rm", "xian-mcp-server"]
  }
}
```

### HTTP

```bash
uv run xian-mcp-http
```

Or in a container, which needs a token because it listens on all interfaces inside:

```bash
export XIAN_MCP_HTTP_TOKEN="$(openssl rand -hex 32)"
docker compose up xian-mcp-http
# or, with the image you built:
docker run -p 127.0.0.1:8100:8100 \
  -e HTTP_HOST=0.0.0.0 \
  -e XIAN_MCP_HTTP_TOKEN="${XIAN_MCP_HTTP_TOKEN}" \
  xian-mcp-server xian-mcp-http
```

| Route | Purpose |
| --- | --- |
| `GET /tools` | list the tools with their JSON Schema |
| `POST /tools/{name}` | call a tool with a JSON body |
| `POST /mcp` | the same tools for MCP clients (Streamable HTTP) |
| `GET /health` | health check |

```bash
curl http://localhost:8100/tools
curl -X POST http://localhost:8100/tools/get_balance \
     -H "Content-Type: application/json" \
     -d '{"address": "your_address_here"}'
```

Send `Authorization: Bearer <token>` when a token is set. To publish the Compose port on
IPv6 loopback, set `HTTP_PUBLISH_HOST=::1`.

### Building Against Sibling SDKs

The build above uses the versions in `uv.lock`. To use sibling checkouts instead, run
`docker compose build` or:

```bash
docker buildx build --target local --load -t xian-mcp-server \
  --build-context xian_py=../xian-py \
  --build-context xian_accounts=../xian-contracting/packages/xian-accounts \
  --build-context xian_runtime_types=../xian-contracting/packages/xian-runtime-types \
  .
```

## Local and Public Mode

| `XIAN_MCP_MODE` | Tools | Default for |
| --- | --- | --- |
| `local` | all, also those that create or open accounts, sign, encrypt, send or trade | MCP over stdin and stdout, which an assistant starts on your computer |
| `public` | everything that needs no key: balances, contracts, blocks, quotes, DEX plans, Hub | HTTP |

In public mode the other tools do not appear in the list and cannot be called. HTTP in
local mode needs `XIAN_MCP_HTTP_TOKEN`.

- `create_wallet` returns the recovery phrase and the private key. The phrase opens the
  account in every Xian wallet. The other tools take the private key.
- Quotes and DEX plans work in both modes. A plan is signed only by the matching
  `dex_submit_*` tool, once, and expires after five minutes. The tool asks again for the
  recipient and the amounts, so your assistant shows them when it asks for approval.
- Whoever can read the chat can use the accounts in it. Keep only small amounts there.
- A pending result contains the transaction hash. Look it up before you sign another one.

[docs/OPERATIONS.md](docs/OPERATIONS.md) covers tokens, CORS, hybrid accounts and logs.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `XIAN_NODE_URL` | `http://127.0.0.1:26657` | node RPC URL |
| `XIAN_CHAIN_ID` | `xian-local-1` | chain ID |
| `XIAN_GRAPHQL` | `http://127.0.0.1:5000/graphql` | GraphQL endpoint of the index |
| `XIAN_HUB_URL` | `http://127.0.0.1:8000` | Hub backend origin, without a path |
| `XIAN_INCLUDE_RAW` | `false` | include the SDK's `raw` metadata in responses |
| `XIAN_MCP_MODE` | `local`, over HTTP `public` | whether the tools that handle keys are offered |
| `HTTP_HOST`, `HTTP_PORT` | `127.0.0.1`, `8100` | bind address of HTTP mode |
| `HTTP_PUBLISH_HOST` | `127.0.0.1` | host interface that Docker Compose publishes on |
| `XIAN_MCP_HTTP_TOKEN` | unset | bearer token; required in local mode or with a non-loopback bind |
| `XIAN_MCP_HTTP_CORS_ORIGINS` | unset | comma-separated browser origins that may call HTTP mode |
| `XIAN_MCP_DEX_PLAN_TTL_SECONDS` | `300` | lifetime of a DEX plan, 30 to 900 seconds |
| `XIAN_MCP_DEX_PLAN_MAX_ENTRIES` | `256` | stored DEX plans before the oldest is dropped, 1 to 1000 |

The defaults fit a local stack. For Docker Compose, copy `.env.example` to `.env` and
change what you need.

## Principles

- **Keys stay local.** Tools that handle keys are for your own machine; public mode has none.
- **One catalog for every transport.** MCP and HTTP expose the same tools and schemas.
- **Confirm before value moves.** Every tool that sends or trades expects the user's
  confirmation; see [CLAUDE.md](CLAUDE.md).
- **Errors are readable and safe.** Tools return plain sentences, and diagnostics never
  contain private keys. Upstream transport failures report HTTP status when available
  and omit the operator's endpoint and request data.
- **`xian-tech-py` is the only SDK.** Live events come from the node's WebSocket, indexed
  reads from BDS.

## Key Directories

- `xian_server.py` — MCP server and tool catalog
- `http_server.py` — MCP over HTTP, and the HTTP wrapper, reusable with any server that has `TOOL_SPECS`
- `dex_tools.py`, `dex_plan_registry.py` — DEX tools, and the store of single-use plans
- `hub_tools.py` — Xian Hub client
- `tool_policy.py`, `transaction_signer.py` — which tools are allowed, and signing
- `serialization.py` — how results become JSON. A type without an encoding is an error;
  bytes, bytearrays, sets and frozen sets keep their Xian wire tags.
- `scripts/` — `smoke_stdio.py` and `dex_research.py`
- `mcp.json`, `custom_catalog.yaml` — example client configurations
- `test_requests.jsonl` — sample MCP messages
- `Dockerfile`, `docker-compose.yml` — container build and runtime
- `tests/` — `unit/` (offline) and `integration/` (against a node)
- `docs/` — tool behavior and operations

## Validation

```bash
uv sync --frozen --extra dev
uv run pytest -q
docker run --rm xian-mcp-server python scripts/smoke_stdio.py
```

A standalone checkout needs Git while the next Python SDK and runtime types
are awaiting publication. The lockfile pins their source commits and the matching
account package. No sibling checkout is required. After the packages ship on
PyPI, remove the temporary source and dependency overrides from
`pyproject.toml`, then regenerate `uv.lock`.

To test sibling SDK checkouts, override the locked versions and keep `--no-sync`:

```bash
uv pip install \
  -e ../xian-contracting/packages/xian-runtime-types \
  -e ../xian-contracting/packages/xian-accounts \
  -e "../xian-py[eth,hd,hybrid]"
uv run --no-sync pytest -q
uv run --no-sync python scripts/smoke_stdio.py
```

`uv sync --frozen --extra dev` returns to the locked versions.

Integration tests are opt-in and send small transactions to a development node:

```bash
export XIAN_NODE_URL=http://127.0.0.1:27657
export XIAN_CHAIN_ID=xian-localnet-1
export XIAN_MCP_LIVE_PRIVATE_KEY=<funded-dev-private-key>
export XIAN_MCP_LIVE_TOKEN_SYMBOL=XDT
export XIAN_MCP_LIVE_TOKEN_CONTRACT=con_dex_demo_token
export XIAN_MCP_LIVE_DEX_TOKEN=con_dex_demo_token
export XIAN_MCP_LIVE_DEX_BASE=currency
export XIAN_MCP_LIVE_DEX_LIQUIDITY=1   # optional: also add and remove liquidity

uv run pytest -q tests/integration/test_live_tool_surface.py
```

CI runs the unit tests and the handshake test on every push and pull request, and the
integration tests daily or on request.

## Related Docs

- [AGENTS.md](AGENTS.md) — guidance for AI agents and contributors
- [CLAUDE.md](CLAUDE.md) — full tool reference and workflows for AI assistants
- [docs/TOOLS.md](docs/TOOLS.md) — amounts, results, DEX plans, events, Hub and mnemonic wallets
- [docs/OPERATIONS.md](docs/OPERATIONS.md) — HTTP access, local mode, hybrid accounts and logs
- [`xian-py`](https://github.com/xian-technology/xian-py) — the SDK behind the tools
- [`xian-ai-skills`](https://github.com/xian-technology/xian-ai-skills) — skills that teach assistants how to work with Xian

## License

MIT, see [LICENSE](LICENSE).
