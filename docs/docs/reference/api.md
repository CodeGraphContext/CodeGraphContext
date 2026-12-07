# HTTP API Reference

The CGC Gateway exposes the Python MCP tool surface over HTTP and a REST bridge. It is separate from the local visualization server and the website's hosted serverless APIs.

## Start and configure

```bash
cgc api start --host 127.0.0.1 --port 8080
```

The CLI defaults to host `0.0.0.0`, port `8000`; pass an explicit loopback host for a local-only service. `--reload` enables development reload. The gateway loads the CLI configuration/context chain and opens its database when the shared tool server is needed.

`CGC_API_KEY` enables API-key authentication for the tool endpoints and both MCP HTTP transports. Clients send either `Authorization: Bearer <key>` or `X-API-Key`. With an empty key, authentication is disabled. `/health` remains an unauthenticated liveness check.

MCP HTTP transports validate browser Origin headers against local origins by default. Configure additional allowed origins with `CGC_MCP_ALLOWED_ORIGINS`, and opt into Host checking with `CGC_MCP_ALLOWED_HOSTS`. These are comma-separated runtime environment settings. See `api/auth.py` for matching rules; CORS and API-key authentication serve different purposes.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness: `{"status":"ok"}`. Does not establish database readiness. |
| `GET` | `/` | Gateway landing page |
| `GET` | `/docs` | Interactive OpenAPI reference |
| `GET` | `/openapi.json` | REST schema |
| `GET` | `/api/v1/status` | Connectivity and resolved context's database label; check startup diagnostics for fallback |
| `GET` | `/api/v1/tools` | Registered tools and input schemas |
| `POST` | `/api/v1/tools/call` | Invoke a tool by `name` and `arguments` |
| `POST` | `/api/v1/index` | Submit source indexing; poll the returned job |
| `POST` | `/api/v1/query` | Execute read-only Cypher with optional named parameters |
| `GET` | `/api/v1/repositories` | Indexed repositories in the active context |
| `POST` | `/api/v1/mcp` | MCP Streamable HTTP endpoint |
| `GET` | `/api/v1/mcp/sse` | Deprecated HTTP+SSE transport |
| `POST` | `/api/v1/mcp/messages` | Deprecated SSE message ingress |

New MCP integrations should use `/api/v1/mcp`. This is a protocol endpoint: use an MCP client that performs initialization and sends the appropriate protocol headers. A REST `/tools/call` request body is not a complete MCP protocol exchange.

## REST examples

```bash
curl -s http://127.0.0.1:8080/health

# When CGC_API_KEY is set in this shell and on the server:
curl -s -H "Authorization: Bearer $CGC_API_KEY" \
  http://127.0.0.1:8080/api/v1/tools

curl -s -X POST http://127.0.0.1:8080/api/v1/tools/call \
  -H "Authorization: Bearer $CGC_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"find_code","arguments":{"query":"process_payment","repo_path":"/work/project"}}'

curl -s -X POST http://127.0.0.1:8080/api/v1/query \
  -H "Authorization: Bearer $CGC_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"MATCH (f:Function) RETURN f.name, f.path LIMIT 10","params":{}}'
```

The REST bridge wraps results in `status`, `data`, `message`, and/or `error`. Inspect both the wrapper and tool result; an HTTP response alone does not establish that a query or job succeeded.

`POST /api/v1/index` accepts a local filesystem `path` accessible to the server. The request model also exposes `repo_name`, `branch`, and `force`, but the current bridge forwards only the path to indexing; those extra fields do not select a Git branch, rename a repository, or force a rebuild. Poll jobs through `check_job_status` on `/api/v1/tools/call`.

## Ownership and client integration

The gateway owns its server's database connection. Keep competing writers from opening the same embedded store. Pure-read Relate commands can open a snapshot beside its writer; Kuzu/Ladybug stores require one owning process. On supported POSIX systems, `cgc list` and `cgc stats` can read through an authoritative local gateway with matching context, backend, path, and API-key configuration. This does not provide general write delegation. See the [integration guide](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/docs/INTEGRATION_GUIDE.md#local-cli-reads-while-the-gateway-owns-an-embedded-database).

For MCP argument schemas and workflows, see the [generated catalog](mcp-catalog.md) and [cookbook](../cookbook.md). Hosted client support and authentication methods depend on that client; verify its current remote-MCP requirements before exposing the gateway.
