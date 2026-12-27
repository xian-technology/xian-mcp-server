# Changelog

The headings set the next version, see the
[changelog rules](https://github.com/xian-technology/xian-meta/blob/main/docs/REPO_CONVENTIONS.md#changelog).
Earlier releases are on [GitHub](https://github.com/xian-technology/xian-mcp-server/releases).

## Unreleased

### Fixed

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
