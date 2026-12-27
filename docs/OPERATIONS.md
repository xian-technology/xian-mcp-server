# Operating the Server

The HTTP mode, the switch for tools that touch keys, signing with a hybrid account, and
logs. The [README](../README.md) shows how to start the server.

## HTTP Mode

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

### Enabling Unsafe Tools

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

## Signing with a Hybrid Account

On a trusted local server with unsafe wallet tools enabled, `XIAN_ACTIVE_BACKUP_FILE` and `XIAN_BACKUP_PASSWORD` select an encrypted active credential for transaction submission. The account may be new: it needs only a balance, and its first transaction carries the keys. Supply an empty `private_key` tool argument in this mode. Set `XIAN_SIGNER_ADDRESS` to enforce an expected address. Requests using this signer have the operator account’s spending authority. The standard locked install includes hybrid signing support.

For a historical credential without a wire-policy marker, set `XIAN_ACCOUNT_POLICY_VERSION` to the confirmed chain policy (`1` or `2`). A native credential generated for policy 2 carries its own marker. Keep the offline master and recovery material separate from the active signer.

## Logs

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
