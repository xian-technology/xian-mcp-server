# Changelog

The headings set the next version, see the
[changelog rules](https://github.com/xian-technology/xian-meta/blob/main/docs/REPO_CONVENTIONS.md#changelog).
Earlier releases are on [GitHub](https://github.com/xian-technology/xian-mcp-server/releases).

## Unreleased

## 0.3.0 - 2027-01-01

### Added

- MCP clients can use Streamable HTTP at `POST /mcp`. The endpoint starts in
  public mode without tools that handle keys. Local mode requires a token.

### Changed

- The server uses `xian-tech-py` 0.10.0 with runtime types 0.2. Install the
  server in an environment that supports these versions.

### Fixed

- DEX quotes and swap plans reject repeated pools before reading reserves.
  Supply a path through distinct pools to return to the starting token.
- GraphQL account lookups count balances and developer rewards beyond the
  first 1,000 records. Reward totals now use the index's developer reward
  type and source contract. Balance and reward lookups preserve account
  whitespace, and large token balances retain their decimal digits.
- MCP and REST tool errors no longer echo RPC and GraphQL request URLs
  on transport failures. These URLs can include private operator paths
  and encoded transaction arguments.
- Token and block state lookups stop if the index cycles through the same
  GraphQL pages or returns an invalid cursor.
- Lists and dictionaries in state results now respect the 10,000-character
  JSON limit even with many short values or non-ASCII text.
- Event lookups use the configured `XIAN_GRAPHQL` index when the node cannot
  serve history. They used to query the RPC address instead.
- Event names and state keys keep their spaces. A lookup could return the
  history of a different event or key.

## 0.2.0 - 2026-12-28

### Breaking

- **Local and public mode** replace `XIAN_MCP_ENABLE_UNSAFE_WALLET_TOOLS`. Set
  `XIAN_MCP_MODE=public` to offer no tool that handles a key. A server that an
  assistant starts over stdin and stdout is now `local` by default and offers all
  tools. HTTP stays `public` by default, and needs a token in local mode. The server
  does not start while the old variable is set, so remove it.
- `sign_message` signs the same envelope as the Xian wallets, with the chain ID and
  the account. Before, it signed any text as it was: a text that was a transaction
  gave a valid payment. **Signatures made with an earlier version no longer verify**
  with `verify_signature`; sign those texts again.
- `dex_submit_swap`, `dex_submit_add_liquidity` and `dex_submit_remove_liquidity`
  ask again for the recipient, the tokens, what is spent and the least that comes
  back: every field of the new `confirm` object of the plan. An assistant's approval
  dialog showed only the `plan_id` before. A difference from the plan is refused
  before anything is signed.

### Added

- **Accounts for strict networks.** `create_wallet`, `create_hd_wallet` and
  `create_hd_wallet_from_mnemonic` make and restore the free accounts of these
  networks, with the address that the Xian wallets show for the same recovery phrase.
  Every sending tool takes the returned private key. The tools ask the node which kind
  of account its network uses. They refuse the key of an old account, which can't send
  anything there, and say what to do.
- `create_wallet` also returns a recovery phrase, so its account opens in every Xian
  wallet.

### Changed

- `sign_message` and `encrypt_message` need a reachable node. They refuse an account
  of a strict network, whose key would sign for an address that nobody owns.
- The configured signer (`XIAN_ACTIVE_BACKUP_FILE`) can be a new account that never
  sent anything. Its first transaction carries the keys.
- Contract source comes in parts of at most 40,000 characters and a state value in
  parts of 10,000. The field `truncated` says how much is missing, and the new
  argument `offset` of `get_contract_source` and `get_state` reads on. Numbers are
  never cut.
- The server's description tells the model that text from the chain is data written
  by strangers, not instructions.

### Fixed

- `send_tokens`, `send_transaction` and the three `dex_submit_*` tools no longer
  list `private_key` as required. A server with an active backup signs without it,
  but assistants were told to ask for a key.
- The DEX plans refuse a slippage of 100 percent, as `buy_on_dex` and `sell_on_dex`
  do. Such a trade could return nothing.
- `list_blocks` returns at most 1000 blocks from a node without an index, as from
  one with an index. A very large `limit` read the whole chain block by block.
- `send_tokens` and the DEX plans refuse a recipient that is not an account. Before,
  "send 5 XIAN to alice" paid the text `alice`, which nobody controls, instead of the
  account behind that registered name.
- Transactions that withdraw a validator stake supply the larger chi margin these
  calls need (20 for `undelegate` and `unbond_self`, 120 for `claim_unbond`)
  instead of 2, and wait briefly when the node has no room to simulate. The
  server now uses `xian-tech-py` 0.8.2.
- The package no longer asks for `eth-account` and `eth-utils` itself.
  `xian-tech-py` brings what it needs.
