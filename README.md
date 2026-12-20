# xian-mcp-server

`xian-mcp-server` is a Model Context Protocol (MCP) server that exposes the
Xian blockchain to AI assistants and HTTP clients. It wraps `xian-tech-py`
to offer wallet management, transactions, smart-contract reads and writes,
indexed BDS reads, token discovery, DEX trading, and
cryptographic operations through a single tool catalog.

The server speaks two transports:

| Mode             | Transport                       | Use case                                  |
| ---------------- | ------------------------------- | ----------------------------------------- |
| **MCP (stdio)**  | JSON-RPC over `stdin` / `stdout` | Claude Desktop, LM Studio, MCP clients    |
| **HTTP (REST)**  | JSON over HTTP                  | Web apps, AI tool-calling loops, scripts  |

> ⚠️ **LOCAL USE ONLY.** The server handles private keys. Do not expose it
> to the internet or use it with production wallets.

See [CLAUDE.md](CLAUDE.md) for the full AI-facing tool reference and
chain-specific concepts (chi, state-key format, address vs. public key,
DEX workflow, error patterns).

Token and DEX tools accept a decimal string or an integer for an amount.
Use `"1.000000000000000000000000000001"` to retain all 30 fractional places.
For generic transaction and simulation arguments use
`{"amount":{"__fixed__":"1.25"}}`. An ordinary string in a generic argument
stays a string. Returned decimal values use plain strings and integers outside
the JSON safe integer range use the `__big_int__` wrapper. DEX plans expose
the exact typed calls passed to simulation and signing.

## Request Shape

```mermaid
flowchart LR
  Assistant["AI assistant or script"] --> Transport["MCP stdio or HTTP REST"]
  Transport --> Catalog["Shared tool catalog"]
  Catalog --> SDK["xian-tech-py"]
  SDK --> Node["Xian node RPC"]
  SDK --> Live["Xian live events"]
  SDK --> BDS["BDS indexed APIs"]
  Catalog --> Wallets["Local wallet operations"]
  Catalog --> Crypto["Local crypto helpers"]
  Catalog --> DEX["DEX helper tools"]
```

## Quick Start

Build the Docker image (recommended):

```bash
git clone https://github.com/xian-technology/xian-mcp-server.git
cd xian-mcp-server
docker build --target pypi -t xian-mcp-server .
```

This standalone build uses the dependency revisions in `uv.lock`. To build against
sibling SDK checkouts instead, use `docker compose build` or:

```bash
docker buildx build --target local --load -t xian-mcp-server \
  --build-context xian_py=../xian-py \
  --build-context xian_accounts=../xian-contracting/packages/xian-accounts \
  --build-context xian_runtime_types=../xian-contracting/packages/xian-runtime-types \
  .
```

For `dex_wait_live_event` on a native Malachite localnet, use the sibling
SDK build above or the [local Python override](#validation). The PyPI
release of `xian-tech-py` 0.7.1 lacks the `xian.event='Tx'` subscription
used by the node. Indexed reads with `dex_list_events` use BDS.

Smoke-test the MCP handshake:

```bash
docker run --rm xian-mcp-server python scripts/smoke_stdio.py
# or, without Docker:
uv run python scripts/smoke_stdio.py
```

The smoke test completes the handshake, verifies the simulation tool is available,
and prints the number of advertised tools.

### Use with Claude Desktop

Edit your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json`
on macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows,
`~/.config/Claude/claude_desktop_config.json` on Linux):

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

Quit Claude Desktop fully and restart it; the Xian tools will be available.

### Use with LM Studio

In LM Studio's **Program** sidebar, choose **Install → Edit mcp.json** and
add:

```json
{
  "xian": {
    "command": "docker",
    "args": ["run", "-i", "--rm", "xian-mcp-server"]
  }
}
```

LM Studio reloads MCP servers automatically when the file is saved.

### Run the HTTP Server

```bash
uv run xian-mcp-http                               # bare-metal
export XIAN_MCP_HTTP_TOKEN="$(openssl rand -hex 32)"
# Optional: publish Docker Compose HTTP on IPv6 loopback instead of IPv4.
# export HTTP_PUBLISH_HOST="::1"
docker compose up xian-mcp-http
docker run -p 127.0.0.1:8100:8100 \
  -e HTTP_HOST=0.0.0.0 \
  -e XIAN_MCP_HTTP_TOKEN="${XIAN_MCP_HTTP_TOKEN}" \
  xian-mcp-server xian-mcp-http
```

Endpoints:

| Method | Path                | Description                                     |
| ------ | ------------------- | ----------------------------------------------- |
| `GET`  | `/tools`            | List all tools with their JSON-Schema params    |
| `POST` | `/tools/{name}`     | Call a tool by name with a JSON body            |
| `GET`  | `/health`           | Health check                                    |

```bash
curl http://localhost:8100/tools
curl -X POST http://localhost:8100/tools/get_balance \
     -H "Content-Type: application/json" \
     -d '{"address": "your_address_here"}'
```

HTTP binds to `127.0.0.1` by default in bare-metal mode. Docker examples bind
the host port to `127.0.0.1` by default while the process listens on `0.0.0.0`
inside the container. With Compose, set `HTTP_PUBLISH_HOST=::1` to publish the
host port on IPv6 loopback, then call `http://[::1]:8100/tools`.

Unsafe wallet/signing tools are hidden from `GET /tools` and rejected by
`POST /tools/{name}` unless `XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS=1` is set.
When unsafe tools are enabled, or when HTTP binds to a non-loopback address, set
`XIAN_MCP_HTTP_TOKEN` and send it as a bearer token. IPv4 loopback,
`localhost`, and IPv6 loopback binds such as `::1` or `[::1]` do not require a
token unless unsafe tools are enabled or a token is explicitly configured. IPv6
wildcard `::` and other non-loopback IPv6 binds require a token.

DEX discovery, quotes, and plans are read-only and remain available with the
unsafe gate disabled. The three `dex_submit_*` tools are value-moving tools and
use the same unsafe-wallet gate and HTTP bearer-token requirements as sends and
legacy DEX helpers. Each planner stores an immutable canonical plan in a
process-local registry and returns its complete audit JSON with an opaque
`plan_id`, SHA-256 digest, issue time, and expiry. After confirmation, pass only
that `plan_id` and the private key to the matching submitter. Submission claims
the stored plan exactly once before wallet validation or network work, simulates
calls by default, then submits its required approvals and exact router call.
If submission fails after the SDK returns any transaction results, the error
includes those results in `transactions` in submission order. Use their
receipts or transaction hashes to check which calls took effect.
Plans expire after five minutes by default, may be evicted at the registry
bound, and do not survive a server restart; create a fresh plan in those cases.

```bash
export XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS=1
export XIAN_MCP_HTTP_TOKEN="$(openssl rand -hex 32)"

curl http://localhost:8100/tools \
     -H "Authorization: Bearer ${XIAN_MCP_HTTP_TOKEN}"
curl -X POST http://localhost:8100/tools/create_wallet \
     -H "Authorization: Bearer ${XIAN_MCP_HTTP_TOKEN}"
```

Browser CORS is disabled by default. To allow a local browser client, list exact
origins with `XIAN_MCP_HTTP_CORS_ORIGINS`; wildcard CORS is rejected:

```bash
export XIAN_MCP_HTTP_CORS_ORIGINS="http://localhost:3000,http://127.0.0.1:3000"
```

The HTTP wrapper (`http_server.py`) is designed to be reusable with any MCP
server that uses the `TOOL_SPECS` pattern; see the source for the
`create_app(tool_specs=...)` helper.

## Find a reusable contract

Start [Xian Hub](https://github.com/xian-technology/xian-hub-web) with a
populated catalog. Set `XIAN_HUB_URL` in the MCP server environment to the Hub
backend origin, for example `http://127.0.0.1:8001` for the single-port
example. Containers need an origin reachable from inside the container.
Both transports support these read-only tools without a node or wallet.

1. Call `hub_search_packages` with `{"query":"con_pairs","kind":"product"}`.
   Use `limit` and `offset` to page through results.
2. Call `hub_get_release` with `{"slug":"xian-dex"}`. Inspect `versions`, status,
   deployment order and platform dependencies. Pass `version` to select an
   exact release and use the same slug and package version in the next calls.
3. For one file, pass `name` and its `sha256` as `expected_sha256` to
   `hub_get_source`. The response contains `source_code`.
4. For a full ZIP, pass `manifest_sha256` as `expected_manifest_sha256` to
   `hub_download_package` when `archive_available` is true. Decode
   `archive_base64` in the client. The server verifies the manifest, exact
   file set and each source digest without writing or executing any file.

The client rejects redirects and limits each response and expanded ZIP to
8 MiB. Prefer the Hub's binary archive endpoint for large downloads. Use a
trusted pin for reproducibility, review the code and verify any on-chain
deployment separately. The Hub is only contacted when a Hub tool is called.

## Read-only DEX research example

From a source checkout, choose a direct pair from `dex_list_pairs`. Use the
same local network for `XIAN_NODE_URL` and `XIAN_GRAPHQL`. Replace the example
output token and pair ID with values from that network.

```bash
uv run --frozen python -m scripts.dex_research currency con_example_token 100 1
```

The script calls the two read handlers directly. It exports a single-pool
exact-input quote at the default fee tier and the age of the last indexed
trade. Price impact includes the fee. The quote and history are separate
reads and the index may lag. A null age means no indexed trade was available.
A missing quote, a conflicting pool identity or a future trade time stops
the export. No wallet, signing tool or model is required.

To try [TradingAgents](https://github.com/TauricResearch/TradingAgents) with a
configured local model, pass the same public JSON to its optional CLI. Keep
private account information out of the prompt. The CLI retains sessions.

```bash
snapshot=$(uv run --frozen python -m scripts.dex_research currency con_example_token 100 1) &&
  TRADINGAGENTS_SYNC=off tradingagents -p "Use only this Xian snapshot.
  Report the amount in output tokens and price impact in basis points.
  Flag impact of at least 500 bps and last trade ages over 300 seconds.
  Treat null age as unknown.
  Explain the limits of the data. Do not propose a trade. $snapshot"
```

## Principles

- **Local-only by default.** The server is built around private-key
  custody. It must not be exposed to the internet or paired with production
  wallets.
- **Two transports, one tool catalog.** Stdio MCP and HTTP REST expose the
  exact same tools and schemas. The transport is a thin shell.
- **AI-friendly safety conventions.** Errors return human-readable strings.
  Diagnostics omit private keys. Unsafe wallet creation/import tools return
  secret material by design; protect their results. Confirmation is
  expected for any value-moving operation; see [CLAUDE.md](CLAUDE.md).
- **`xian-tech-py` is the only SDK.** Live DEX waits use its
  WebSocket watcher on the Malachite node, while indexed reads use BDS.
- **Read-mostly indexed surface.** BDS-backed reads (blocks, txs, events,
  state history) are read-only and most useful when pointed
  at a node with BDS-backed indexed APIs enabled.

When BDS is unavailable, `get_block` and `list_blocks` read Malachite's
retained committed history. The application hash belongs to the returned
height. Block hash lookup requires BDS. Check `get_bds_status` for availability,
history verification (`index_ready`), and height lag. When the index cannot
be queried, `node_catching_up` describes consensus sync only.

## Tool Surface

| Group              | Tools (representative)                                                                                                  |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------- |
| Xian Hub           | `hub_search_packages`, `hub_get_release`, `hub_get_source`, `hub_download_package` |
| Wallets            | `create_wallet`, `create_wallet_from_private_key`, `create_hd_wallet`, `create_hd_wallet_from_mnemonic`                 |
| Balances / txs     | `get_balance`, `get_token_balances`, `send_tokens`, `send_transaction`, `get_transaction`, `simulate_transaction`        |
| Contracts / state  | `get_contract_source`, `get_state`                                                                                              |
| Token discovery    | `get_token_contract_by_symbol`, `get_token_data_by_contract`                                                             |
| DEX discovery / planning | `dex_list_pairs`, `dex_get_pair`, `dex_quote_exact_in`, `dex_quote_exact_out`, `dex_plan_swap`, `dex_plan_add_liquidity`, `dex_plan_remove_liquidity` |
| DEX events        | `dex_wait_live_event` for bounded low-latency waits; `dex_list_events` for indexed history and replay |
| DEX market data   | `dex_market_history` resolves two token contracts and returns indexed pool fills and OHLCV from `XIAN_GRAPHQL` |

`dex_list_events` returns newest-first events for browsing. Start replay
with `after_id: 0` or an existing cursor to get ascending events. Commit
`next_after_id` only for a response with `complete: true`. A partial
response retains the input cursor so a temporary source failure can be
retried. Wide cursors are returned as decimal strings.
| DEX submission     | `dex_submit_swap`, `dex_submit_add_liquidity`, `dex_submit_remove_liquidity`; legacy single-pair helpers: `buy_on_dex`, `sell_on_dex` |
| Indexed / BDS      | `get_bds_status`, `get_developer_rewards`, `list_blocks`, `get_block`, `get_block_by_hash`, `get_indexed_tx`, `list_txs_for_block`, `list_txs_by_sender`, `list_txs_by_contract`, `get_events_for_tx`, `list_events`, `get_state_history`, `get_state_for_tx`, `get_state_for_block` |
| Crypto             | `sign_message`, `verify_signature`, `encrypt_message`, `decrypt_message`                                                 |

Use `tools/list` (see `test_requests.jsonl`) to discover the full schema.

The single-transaction tools return `rejected`, `pending`, or `committed`.
A pending outcome includes the exact signed transaction hash. Look up that
hash before signing another transaction. A committed receipt reports whether
execution succeeded. A submitted DEX plan advances to each following
call only after the preceding call has a successful finalized receipt. If a
call fails or remains unresolved, the plan stops and returns the transactions
observed so far. A timeout, transport failure, or RPC error can also return
`pending_tx_hash` for the unresolved call. Check its receipt before starting
another plan.

`buy_on_dex` and `sell_on_dex` call `con_dex_helper` on the direct pair. Each
quotes the pair first and signs its own price bound: `buy_on_dex` signs
`max_input` (quoted input plus the `slippage` percentage, rounded up) and
`sell_on_dex` signs `min_out` (quoted output minus `slippage`, rounded down).
The contract reverts when execution would cross that bound. The result carries
the quote and bound under `trade_bounds`. Both need a `sell_token` allowance to
`con_dex_helper` (at least `max_input` for a buy, `amount` for a sell).

`create_hd_wallet(account_index=0)` and
`create_hd_wallet_from_mnemonic(mnemonic, account_index=0)` use the same indexed
Xian mnemonic derivation as the browser/mobile wallets and Python's
`Wallet.from_mnemonic`. The optional integer index ranges from 0 through
4294967295. Save the phrase and selected index to restore the same address.
Results include numeric `account_index`, the normalized phrase, and Xian and
Ethereum keys. The Ethereum helper keeps its default account 0, identified by
numeric `ethereum_account_index: 0` in the result. These tools remain
behind the unsafe-wallet opt-in, and their results contain secret key material.

## Configuration

| Variable           | Purpose                                                | Default                                |
| ------------------ | ------------------------------------------------------ | -------------------------------------- |
| `XIAN_HUB_URL`     | Hub backend origin, without a path                     | `http://127.0.0.1:8000`             |
| `XIAN_NODE_URL`    | Node RPC URL                                           | `http://127.0.0.1:26657`             |
| `XIAN_CHAIN_ID`    | Chain ID                                               | `xian-local-1`                      |
| `XIAN_GRAPHQL`     | GraphQL endpoint                                       | `http://127.0.0.1:5000/graphql`     |
| `XIAN_INCLUDE_RAW` | Include SDK `raw` metadata in MCP / HTTP responses     | `false`                                |
| `XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS` | Enable wallet creation/import, signing, encryption/decryption, sends, and DEX trade helpers | `false` |
| `HTTP_HOST`        | HTTP bind address                                      | `127.0.0.1`                            |
| `HTTP_PORT`        | HTTP bind port                                         | `8100`                                 |
| `HTTP_PUBLISH_HOST` | Docker Compose host interface for publishing HTTP mode | `127.0.0.1`                            |
| `XIAN_MCP_HTTP_TOKEN` | Bearer token for HTTP tools; required for unsafe tools or non-loopback binds | unset |
| `XIAN_MCP_HTTP_CORS_ORIGINS` | Comma-separated browser origins allowed to call HTTP mode | unset |
| `XIAN_MCP_DEX_PLAN_TTL_SECONDS` | Process-local DEX plan lifetime (bounded to 30-900 seconds) | `300` |
| `XIAN_MCP_DEX_PLAN_MAX_ENTRIES` | Maximum stored DEX plans before oldest-first eviction (bounded to 1-1000) | `256` |

The defaults target a local current-code stack. Drop overrides into a `.env`
file (template in `.env.example`) when using `docker-compose`.

## Key Files

- `xian_server.py` — stdio MCP server entrypoint.
- `dex_plan_registry.py` — bounded process-local storage for immutable,
  expiring, single-use DEX plans.
- `http_server.py` — reusable HTTP REST wrapper around the same tool specs.
- `serialization.py` — explicit tool-result serialization; types without an
  encoding raise `TypeError` and surface as tool errors. Contract bytes,
  bytearrays, sets, and frozen sets retain their standard Xian wire tags.
- `mcp.json`, `custom_catalog.yaml` — example client configurations.
- `test_requests.jsonl` — sample MCP handshake messages.
- `tests/` — `unit/` (deterministic) and `integration/` (live-network)
  coverage; shared fixtures in `tests/shared.py`.
- `Dockerfile`, `docker-compose.yml` — container build and runtime
  topology.
- `CLAUDE.md` — AI assistant integration guide and detailed tool
  reference.

## Hybrid Xian accounts

On a trusted local server with unsafe wallet tools enabled, `XIAN_ACTIVE_BACKUP_FILE` and `XIAN_BACKUP_PASSWORD` select an encrypted active credential for transaction submission. Supply an empty `private_key` tool argument in this mode. Set `XIAN_SIGNER_ADDRESS` to enforce an expected address. Requests using this signer have the operator account’s spending authority. The standard locked install includes hybrid signing support.

For a historical credential without a wire-policy marker, set `XIAN_ACCOUNT_POLICY_VERSION` to the confirmed chain policy (`1` or `2`). A native credential generated for policy 2 carries its own marker. Keep the offline master and recovery material separate from the active signer.

## Validation

The standard setup uses locked dependencies and works without sibling
checkouts. The lockfile pins the SDK and account packages from PyPI and
verifies their distribution hashes. Mnemonic tools use the SDK’s
`Wallet.from_mnemonic` API for canonical indexed Xian accounts.

```bash
uv sync --frozen --extra dev
uv run pytest -q                       # deterministic unit tests
docker run --rm xian-mcp-server python scripts/smoke_stdio.py   # MCP handshake smoke test
```

To test an unreleased sibling SDK explicitly after the standard setup:

```bash
uv pip install \
  -e ../xian-contracting/packages/xian-runtime-types \
  -e ../xian-contracting/packages/xian-accounts \
  -e "../xian-py[eth,hd,hybrid]"
uv run --no-sync pytest -q
uv run --no-sync python scripts/smoke_stdio.py
```

Use `--no-sync` while testing sibling overrides. Run `uv sync --frozen --extra dev`
to return to the locked package versions. Docker Compose and the
`local` Docker target retain their explicit sibling build contexts.

Live-network integration tests are opt-in and submit small transactions against
the configured dev node:

```bash
export XIAN_NODE_URL=http://127.0.0.1:27657
export XIAN_CHAIN_ID=xian-localnet-1
export XIAN_MCP_LIVE_PRIVATE_KEY=<funded-dev-private-key>
export XIAN_MCP_LIVE_TOKEN_SYMBOL=XDT
export XIAN_MCP_LIVE_TOKEN_CONTRACT=con_dex_demo_token
export XIAN_MCP_LIVE_DEX_TOKEN=con_dex_demo_token
export XIAN_MCP_LIVE_DEX_BASE=currency
# Optional: also add and remove a small liquidity position.
export XIAN_MCP_LIVE_DEX_LIQUIDITY=1

uv run pytest -q tests/integration/test_live_tool_surface.py
```

CI runs unit tests and the MCP handshake smoke test on every push and PR.
Live integration tests run on a daily schedule and via manual
`workflow_dispatch`.

## Related Docs

- [CLAUDE.md](CLAUDE.md) — AI-assistant integration guide, full tool
  reference, security guidelines, common workflows
- [test_requests.jsonl](test_requests.jsonl) — sample MCP handshake messages
  smoke input
- `xian-tech-py` — the underlying Python SDK

## Operational logs

Both entrypoints write bounded, single-line UTC diagnostics to stderr using
`timestamp | LEVEL | mcp/component | message | key=value` records. Stdio stdout
is reserved for MCP JSON-RPC. Failed tools carry a generated request ID, tool
name, safe reason, exception type and stack locations; tool arguments, exception
messages, locals, signing material and credential-bearing endpoints are omitted.
Routine reads and fallback diagnostics are DEBUG; HTTP access logging is disabled.

The server creates no log files. Docker or the host supervisor owns retention of
stderr: workspace Docker defaults are 50 MiB segments, five segments per
container, with no age guarantee. Host capture expires files after seven days and
caps its aggregate at 250 MiB, discarding older entries sooner when necessary.
