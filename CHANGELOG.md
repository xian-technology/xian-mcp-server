# Changelog

The headings set the next version, see the
[changelog rules](https://github.com/xian-technology/xian-meta/blob/main/docs/REPO_CONVENTIONS.md#changelog).
Earlier releases are on [GitHub](https://github.com/xian-technology/xian-mcp-server/releases).

## Unreleased

### Breaking

- `sign_message` signs the same envelope as the Xian wallets, with the chain ID and
  the account. Before, it signed any text as it was: a text that was a transaction
  gave a valid payment. **Signatures made with an earlier version no longer verify**
  with `verify_signature`; sign those texts again.
- `dex_submit_swap`, `dex_submit_add_liquidity` and `dex_submit_remove_liquidity`
  ask again for the recipient, the tokens, what is spent and the least that comes
  back: every field of the new `confirm` object of the plan. An assistant's approval
  dialog showed only the `plan_id` before. A difference from the plan is refused
  before anything is signed.

### Changed

- The configured signer (`XIAN_ACTIVE_BACKUP_FILE`) can be a new account that never
  sent anything. Its first transaction carries the keys.
- Contract source comes in parts of at most 40,000 characters and a state value in
  parts of 10,000. The field `truncated` says how much is missing, and the new
  argument `offset` of `get_contract_source` and `get_state` reads on. Numbers are
  never cut.
- The server's description tells the model that text from the chain is data written
  by strangers, not instructions.

### Fixed

- `create_wallet`, `create_wallet_from_private_key`, `create_hd_wallet` and
  `create_hd_wallet_from_mnemonic` refuse to make an address on a strict network. It
  could receive there, but nobody could ever send anything from it. The tools need a
  reachable node for that.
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
