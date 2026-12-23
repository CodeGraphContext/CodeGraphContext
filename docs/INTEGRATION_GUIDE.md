# Integrating the CGC HTTP Gateway

The gateway exposes CGC's Python tools through REST and MCP Streamable HTTP. Local stdio clients use `cgc mcp start` instead. The gateway is separate from the website's hosted services and `cgc visualize`.

## Start the gateway

```bash
cgc api start --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` for the REST schema. `CGC_API_KEY` enables API-key authentication through a Bearer or `X-API-Key` header; with an empty key the tool endpoints are unauthenticated. Configure it for both server and client when using authenticated access. MCP Origin/Host checks have separate runtime settings. See the [HTTP API reference](docs/reference/api.md).

### Local CLI reads while the gateway owns an embedded database

On macOS and Linux, `cgc list`, `cgc stats`, and `cgc stats <repository-path>`
automatically use a matching local gateway started with `cgc api start`. This
allows reads while that gateway owns a LadybugDB or KùzuDB database. The CLI
prints `Reading through local CGC Gateway...` and retains the ordinary tables,
overall extended-type counts, scoped DISTINCT counts, and empty/missing-repository
messages. Repository paths and `--context` still select the intended context.

Discovery uses the gateway's actual configured port, including non-default ports.
It is published only after the shared REST/MCP server successfully opens its
database, not by `/health` alone. The backend, canonical database path, and
resolved global/per-repo/named context must all match; an implicit fallback to a
different backend is not guessed. Runtime database/path overrides must match too.

If `CGC_API_KEY` is configured, use the same key configuration in the gateway and
CLI. Internal read requests prove possession of the key without transmitting the
key itself. Ordinary REST/MCP authentication remains unchanged. A verified live
gateway's authentication failure, database-read failure, or concurrent context
change produces a CLI error; it does not silently bypass that gateway. Retry a
context-change error after selecting the intended context.

Missing, malformed, unsafe, stale, or unreachable discovery falls back to the
normal direct CLI path. Discovery uses owner-only POSIX state under
`~/.codegraphcontext/gateways/`, a per-instance key, signed requests/responses,
and a fresh request nonce. A live PID by itself is not trusted. The CLI connects
only to `127.0.0.1` or `::1`, uses no HTTP proxy/netrc credentials or redirects,
and bounds connection establishment to 0.3 seconds and the whole HTTP exchange
to five seconds. The response is limited to 4 MiB.

New POSIX CLI configurations create `~/.codegraphcontext` with owner-only
permissions, even under umask `0002`. Existing permissions are left unchanged.
If a gateway warns that this directory allows group or other writes, check
`ls -ld ~/.codegraphcontext`. If it is your own private directory, is not a
symlink, and other users do not need write access, run
`chmod go-w ~/.codegraphcontext` and restart the gateway. For intentionally
shared directories, keep discovery disabled and use the running gateway API.

Context switches take the same lock as delegated read collection. The old
identity is withdrawn before database teardown, and a new generation is
published only after successful initialization. Failed switches leave no usable
old record. Shutdown removes only the current instance's record; a crashed
gateway's leftover record can be rejected without opening its database first.

Automatic discovery currently requires a regular `cgc api start` process, a
fixed nonzero port, and a loopback or wildcard bind. Wildcard binds map to the
matching loopback address. Windows, `--reload`, direct `uvicorn` launches,
non-loopback-specific binds, and other database backends keep their existing
direct CLI behavior. Mutation commands such as `update`, `index`, and `delete`
also keep the existing single-owner policy: use the running server's interface
or stop it before opening the embedded database from another process.

## Remote MCP clients

Use the complete `/api/v1/mcp` endpoint with a client that supports MCP Streamable HTTP. The older `/api/v1/mcp/sse` and `/api/v1/mcp/messages` pair remains for deprecated SSE integrations. A bare gateway URL or REST tool-call object is not a complete MCP connection.

A hosted client needs a reachable endpoint and an authentication method it supports. Verify the installed client's current requirements; client availability, remote MCP support, and API-key support are not established by a successful local gateway build. Avoid assuming a particular ChatGPT or Claude UI path works for every account/version.

## REST tool bridge

```python
import os
import requests

key = os.environ.get("CGC_API_KEY")
headers = {"Authorization": f"Bearer {key}"} if key else {}
response = requests.post(
    "http://127.0.0.1:8000/api/v1/tools/call",
    headers=headers,
    json={"name": "find_code", "arguments": {"query": "MyClass"}},
    timeout=60,
)
response.raise_for_status()
print(response.json())
```

Inspect the result's status and tool payload. Indexing returns an asynchronous job: poll `check_job_status` until completion before querying. See [MCP workflows](docs/reference/mcp.md), the [cookbook](https://codegraphcontext.github.io/cookbook/), and [generated tool schemas](https://codegraphcontext.github.io/reference/mcp-catalog/).
