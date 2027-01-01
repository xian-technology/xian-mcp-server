# Tool Behavior

What the tools guarantee beyond their schemas. [CLAUDE.md](../CLAUDE.md) is the full
reference for AI assistants, with every tool and its parameters.

## Amounts

Token and DEX tools accept a decimal string or an integer for an amount.
Use `"1.000000000000000000000000000001"` to retain all 30 fractional places.
For generic transaction and simulation arguments use
`{"amount":{"__fixed__":"1.25"}}`. An ordinary string in a generic argument
stays a string. Returned decimal values use plain strings and integers outside
the JSON safe integer range use the `__big_int__` wrapper. DEX plans expose
the exact typed calls passed to simulation and signing.

## Transaction Results

The single-transaction tools return `rejected`, `pending`, or `committed`.
A pending outcome includes the exact signed transaction hash. Look up that
hash before signing another transaction. A committed receipt reports whether
execution succeeded. A submitted DEX plan advances to each following
call only after the preceding call has a successful finalized receipt. If a
call fails or remains unresolved, the plan stops and returns the transactions
observed so far. A timeout, transport failure, or RPC error can also return
`pending_tx_hash` for the unresolved call. Check its receipt before starting
another plan.

## Text From the Chain

`get_state`, `get_state_history` and `list_events` use the exact key or event
name supplied, including spaces. When a node cannot serve event history,
the SDK queries `XIAN_GRAPHQL`. Point it at the same chain as `XIAN_NODE_URL`.

Token names, contract source, state values, event data and contract errors are written
by whoever deployed or called a contract. The server tells the model in its description
to treat them as data. This does not replace the user's look at what gets signed.

Long texts are limited, and `truncated` in the result says what is missing:

| Value | At most | Read the rest |
| --- | --- | --- |
| `source` of `get_contract_source` | 40,000 characters | repeat with the `offset` that `truncated` names |
| a text in `state_value` of `get_state` | 10,000 characters | the same |
| a text among the state values of a transaction, block, simulation, history or token | 10,000 characters | `get_state` for the current value |
| a list or dictionary in state | whole entries up to 10,000 characters of JSON | no tool |

Numbers are never cut, and a list keeps its beginning. The `raw` fields that
`XIAN_INCLUDE_RAW=1` adds are complete.

## DEX Plans

Use each pair at most once in a quote or swap, even in reverse. To return to
the starting token, supply an explicit `path` through distinct pairs. Automatic
route discovery searches between different tokens.

DEX discovery, quotes, and plans are read-only and available in both modes. The
three `dex_submit_*` tools move value and, like sends and the legacy DEX helpers,
exist only in local mode. Each planner stores an immutable canonical plan in a
process-local registry and returns its complete audit JSON with an opaque
`plan_id`, SHA-256 digest, issue time, and expiry. After confirmation, pass the
private key, that `plan_id` and every field of the plan's `confirm` object to the
matching submitter. The object holds the recipient, the tokens, what is spent and
the least that comes back, so an approval dialog shows them. A value that differs
from the plan is refused before anything is signed. Submission claims
the stored plan exactly once before wallet validation or network work, simulates
calls by default, then submits its required approvals and exact router call.
If submission fails after the SDK returns any transaction results, the error
includes those results in `transactions` in submission order. Use their
receipts or transaction hashes to check which calls took effect.
The slippage of a plan must be below 10000 basis points (100 percent).
Plans expire after five minutes by default, may be evicted at the registry
bound, and do not survive a server restart; create a fresh plan in those cases.

### Single-Pair Helpers

`buy_on_dex` and `sell_on_dex` call `con_dex_helper` on the direct pair. Each
quotes the pair first and signs its own price bound: `buy_on_dex` signs
`max_input` (quoted input plus the `slippage` percentage, rounded up) and
`sell_on_dex` signs `min_out` (quoted output minus `slippage`, rounded down).
The contract reverts when execution would cross that bound. The result carries
the quote and bound under `trade_bounds`. Both need a `sell_token` allowance to
`con_dex_helper` (at least `max_input` for a buy, `amount` for a sell).

### Event Replay

`dex_list_events` returns newest-first events for browsing. Start replay
with `after_id: 0` or an existing cursor to get ascending events. Commit
`next_after_id` only for a response with `complete: true`. A partial
response retains the input cursor so a temporary source failure can be
retried. Wide cursors are returned as decimal strings.

`dex_wait_live_event` subscribes to the node directly. Indexed reads with
`dex_list_events` use BDS.

## Mnemonic Wallets

`create_hd_wallet(account_index=0)` and
`create_hd_wallet_from_mnemonic(mnemonic, account_index=0)` open the account that the
Xian wallets show for the same phrase and index. The phrase has another address on a
strict network, so all four wallet tools ask the node first:

| Network | Account | Private key |
| --- | --- | --- |
| accepts Ed25519 keys | `Wallet.from_mnemonic` of `xian-tech-py` | Ed25519 key |
| strict | `AccountWallet.from_mnemonic`: free, nothing to register | `master_seed` of the account; a Xian wallet opens it only with the phrase |

An account of the old network has no usable key on a strict one until its owner gives it
new keys in a Xian wallet. The tools refuse its private key and name it beside the new
account of its phrase. After the change, use its active backup file
(`XIAN_ACTIVE_BACKUP_FILE`).

The optional integer index starts at 0 and ends at 4294967295, on a strict network at
2147483647. Save the phrase and selected index to restore the same address.
Results include numeric `account_index`, the normalized phrase, and Xian and
Ethereum keys. The Ethereum helper keeps its default account 0, identified by
numeric `ethereum_account_index: 0` in the result. These tools
exist only in local mode, and their results contain secret key material.

## Blocks and the Index

When BDS is unavailable, `get_block` and `list_blocks` read Malachite's
retained committed history. The application hash belongs to the returned
height. Block hash lookup requires BDS. Check `get_bds_status` for availability,
history verification (`index_ready`), and height lag. When the index cannot
be queried, `node_catching_up` describes consensus sync only.

## Finding a Contract in Xian Hub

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

## Read-Only DEX Research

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
