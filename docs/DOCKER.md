# Docker Guide

The image packages the Python CLI and built website assets. Use consistent source and configuration mounts so separate invocations can reopen the same graph.

## Select an image

The default is `codegraphcontext/codegraphcontext:latest`. Check the available
manifests without starting a container.

```bash
docker manifest inspect codegraphcontext/codegraphcontext:latest
docker manifest inspect ghcr.io/codegraphcontext/codegraphcontext:latest
```

A missing tag or an authorization error can prevent a pull. To use a checkout
you trust, run these commands at its repository root in a Unix shell.

```bash
docker build -t cgc-local:dev .
export CGC_IMAGE=cgc-local:dev
docker run --rm --pull=never "$CGC_IMAGE" cgc --version
```

The build still downloads its base images and dependencies. Both the CLI and
visualization services in Compose use `CGC_IMAGE`. Set it in the shell or
Compose's `.env` file. Standalone `docker run` examples read the shell value.
For an MCP client with a JSON argument list, replace the image argument with
the literal tag `cgc-local:dev`.

## Index and query

```bash
docker run --rm \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  "${CGC_IMAGE:-codegraphcontext/codegraphcontext:latest}" cgc index .

docker run --rm \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  "${CGC_IMAGE:-codegraphcontext/codegraphcontext:latest}" cgc list
```

The named `cgc-data` volume persists graph data and configuration after the container exits. The source path inside the container is `/workspace`; MCP tool paths must use container-visible paths too. These mount examples use Unix shell syntax; adapt host paths for your shell.

The publish workflow also targets `ghcr.io/codegraphcontext/codegraphcontext`. Docker Hub publishing depends on configured repository credentials. `latest` and `edge` follow successful builds of the default branch; neither name guarantees a stable release. Version/major/minor tags are produced for matching release tags. Check the registry for available tags or follow the local build steps above.

## Compose

The application service in `docker-compose.yml` is **`codegraphcontext`**, not `cgc`. The file loads `.env` and interpolates `NEO4J_PASSWORD`; create `.env` from the tracked example and replace its placeholders before running Compose. Review the selected backend and use service names as database hosts inside the Compose network.

```bash
cp .env.example .env
# Edit .env before starting services.
docker compose run --rm codegraphcontext cgc index .
```

For a local build, confirm the image names with `docker compose --profile viz config --images`, then use `docker compose run --rm --pull never codegraphcontext cgc index .`.

For remote FalkorDB, start only its service and explicitly route the application to it:

```bash
docker compose --profile falkordb up -d falkordb
docker compose run --rm \
  -e DEFAULT_DATABASE=falkordb-remote -e FALKORDB_HOST=falkordb \
  codegraphcontext cgc index .
```

For Neo4j, use the password configured in `.env`:

```bash
docker compose --profile neo4j up -d neo4j
docker compose run --rm \
  -e DEFAULT_DATABASE=neo4j -e NEO4J_URI=bolt://neo4j:7687 \
  codegraphcontext cgc index .
```

Starting a database profile does not change the application's backend selection automatically. Database availability depends on successful startup and configured credentials.

## MCP stdio

Pass the full command explicitly, keeping stdin open without a pseudo-terminal:

```bash
docker run -i --rm \
  -v "/path/to/project:/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  "${CGC_IMAGE:-codegraphcontext/codegraphcontext:latest}" cgc mcp start
```

A client using an `mcpServers` configuration can launch that command as:

```json
{
  "mcpServers": {
    "CodeGraphContext": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "-v", "/path/to/project:/workspace",
        "-v", "cgc-data:/home/cgc/.codegraphcontext",
        "codegraphcontext/codegraphcontext:latest",
        "cgc", "mcp", "start"
      ]
    }
  }
}
```

Use the client's own schema and host-path syntax. Do not add `-t` to a stdio protocol transport. The client owns the container process; avoid opening the same embedded store in another container while it runs.

## Local viewer and watcher

```bash
docker run --rm \
  -p 127.0.0.1:8080:8080 \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  "${CGC_IMAGE:-codegraphcontext/codegraphcontext:latest}" cgc visualize --host 0.0.0.0 --port 8080
```

Open `http://127.0.0.1:8080`. The viewer is separate from the HTTP gateway; replace the command with `cgc api start --host 0.0.0.0 --port 8080` if you need the gateway instead.

For the checked-in Compose `viz` service, override its mode and command explicitly:

```bash
docker compose --profile viz run --rm --service-ports \
  -e CGC_MODE=cli viz cgc visualize --host 0.0.0.0 --port 8080
```

The entrypoint's `CGC_MODE=mcp`/`viz` branches append the image command to their launch arguments. The examples above use explicit commands to avoid inheriting the image's default `cgc help` as extra arguments.

Use `cgc watch --poll /workspace` inside the container when bind-mounted source edits do not produce native filesystem events. `--sync-on-start` also reconciles changes made while the watcher was stopped. See [indexing](docs/guides/indexing.md), [backends](docs/concepts/backends.md), and [HTTP API](docs/reference/api.md).
