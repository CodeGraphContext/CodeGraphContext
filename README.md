# 🏗️ CodeGraphContext (CGC)

**Turn code repositories into a queryable graph for AI agents.**

🌐 **Languages:**
- 🇬🇧 [English](README.md)
- 🇨🇳 [中文](docs/translations/README.zh-CN.md)
- 🇰🇷 [한국어](docs/translations/README.kor.md)
- 🇺🇦 [Українська](docs/translations/README.uk.md)
- 🇷🇺 [Русский](docs/translations/README.ru-RU.md)
- 🇯🇵 [日本語](docs/translations/README.ja.md)
- 🇮🇳 [தமிழ்](docs/translations/README.ta.md)
- 🇮🇳 [हिन्दी](docs/translations/README.hi.md)
- 🇪🇸 [Español (parcial)](./docs/translations/README.es.md)
- 🇧🇷 [Português (Brasil)](docs/translations/README.pt-BR.md)

🌍 **Help translate CodeGraphContext to your language by raising an issue & PR on [GitHub Issues](https://github.com/CodeGraphContext/CodeGraphContext/issues)!**

<p align="center">
  <br>
  <b>Bridge the gap between deep code graphs and AI context.</b>
  <br><br>
  <a href="https://pypi.org/project/codegraphcontext/">
    <img src="https://img.shields.io/pypi/v/codegraphcontext?style=flat-square&logo=pypi" alt="PyPI Version">
  </a>
  <a href="https://pypi.org/project/codegraphcontext/">
    <img src="https://img.shields.io/pypi/dm/codegraphcontext?style=flat-square" alt="PyPI Downloads">
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/CodeGraphContext/CodeGraphContext?style=flat-square" alt="License">
  </a>
  <img src="https://img.shields.io/badge/MCP-Compatible-green?style=flat-square" alt="MCP Compatible">
  <a href="https://discord.com/invite/dR4QY32uYQ">
    <img src="https://img.shields.io/discord/1421769154507309150?label=Discord&logo=discord&logoColor=white&style=flat-square">
  </a>
  <br><br>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext">
    <img src="https://img.shields.io/github/stars/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Stars">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/network/members">
    <img src="https://img.shields.io/github/forks/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Forks">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/issues">
    <img src="https://img.shields.io/github/issues-raw/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Issues">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/pulls">
    <img src="https://img.shields.io/github/issues-pr/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="PRs">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/graphs/contributors">
    <img src="https://img.shields.io/github/contributors/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Contributors">
  </a>
<br><br>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/test.yml">
    <img src="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/test.yml/badge.svg" alt="Tests">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/e2e-tests.yml">
    <img src="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/e2e-tests.yml/badge.svg" alt="E2E Tests">
  </a>
  <a href="https://cgc.codes/">
    <img src="https://img.shields.io/badge/website-up-brightgreen?style=flat-square" alt="Website">
  </a>
  <a href="https://codegraphcontext.github.io/">
    <img src="https://img.shields.io/badge/docs-GitHub%20Pages-blue?style=flat-square" alt="Docs">
  </a>
  <a href="https://youtu.be/KYYSdxhg1xU">
    <img src="https://img.shields.io/badge/YouTube-Watch%20Demo-red?style=flat-square&logo=youtube" alt="YouTube Demo">
  </a>
</p>


CodeGraphContext indexes source code into a property graph of files, symbols, calls, imports, and inheritance. Query it from the **CLI**, connect an AI assistant through **MCP**, or use the **HTTP gateway** and interactive graph viewer.

[Website & playground](https://cgc.codes/) · [Documentation](https://codegraphcontext.github.io/) · [CLI reference](docs/docs/reference/cli.md) · [MCP tool schemas](https://codegraphcontext.github.io/reference/mcp-catalog/) · [Troubleshooting](docs/docs/reference/troubleshooting.md)

## Sponsors

<a href="https://neon.com"><picture><source media="(prefers-color-scheme: dark)" srcset="https://neon.com/badges/open-source/sponsored-by-neon-dark.svg"><img src="https://neon.com/badges/open-source/sponsored-by-neon-light.svg" alt="Sponsored by Neon" height="32"></picture></a>

## Quick navigation

- [Quick start](#quick-start)
- [Connect an AI assistant](#connect-an-ai-assistant)
- [Features and workflows](#features-and-workflows)
- [Supported languages and formats](#supported-languages-and-formats)
- [Wails, Go RPC, and cgo](#wails-go-rpc-and-cgo)
- [Database options](#database-options)
- [SCIP indexing](#scip-indexing-optional)
- [Portable bundles](#portable-bundles)
- [Visualization and HTTP API](#visualization-and-http-api)
- [Docker](#docker)
- [Development and contributing](#development-and-contributing)

## Quick start

Relate support and the default database policy below require **CodeGraphContext
0.6.14 or later**. PyPI 0.6.13 does not include Relate; upgrade older installations.

Use **Python 3.10+**. Install in an active virtual environment:

```bash
pip install --upgrade 'codegraphcontext>=0.6.14'
cgc version
cgc doctor

cd /path/to/your/project
cgc index .
cgc list
cgc stats
cgc find name main
cgc analyze callers main
```

Replace `main` with a symbol in your project. `codegraphcontext` and `cgc` are equivalent entry points. For an isolated CLI installation use `pipx install codegraphcontext`; the installed MCP server still launches with `cgc mcp start`. For one-off execution use `uvx codegraphcontext --help`. See the [installation guide](docs/docs/getting-started/installation.md).

A standard install includes and selects **Relate** on Windows and on Python 3.10/3.11. Linux/macOS with Python 3.12+ default to usable **FalkorDB Lite**, with available KuzuDB, LadybugDB, or configured servers as fallbacks. Saved backend selections and existing contexts keep their engine. Run `cgc doctor` to check your environment; see the [default matrix](#database-options) and [selection rules](docs/docs/concepts/backends.md#selection-and-fallback-order).

If your shell cannot find `cgc`, check the active environment and its scripts directory (`command -v cgc` on Linux/macOS, `where cgc` in Windows Command Prompt). IDEs may need the executable's absolute path.

## Connect an AI assistant

Run the interactive client setup:

```bash
cgc mcp setup
```

The client normally starts the stdio server itself. Its launch command is:

```bash
cgc mcp start
```

For clients using an `mcpServers` configuration (such as Cursor or Claude Desktop), merge this entry into the client's existing configuration:

```json
{
  "mcpServers": {
    "CodeGraphContext": {
      "command": "cgc",
      "args": ["mcp", "start"]
    }
  }
}
```

Use an absolute `command` path if the client cannot find your installation. VS Code and other clients can use different configuration schemas; follow the [MCP setup guide](docs/docs/getting-started/mcp-setup.md) for the correct destination. Database credentials are needed only for the selected server backend.

Try these requests in the connected assistant:

- “Index `/absolute/path/to/project`, wait for the indexing job to finish, and show the repository statistics.”
- “Find `process_payment` and show its direct callers in this repository.”
- “Trace the call chain from `main` to `save_record`.”
- “Watch this repository for changes.”

An indexing job ID acknowledges work; poll `check_job_status` before querying the completed graph. Watchers and jobs belong to their running server. See [MCP workflows](docs/docs/reference/mcp.md) and the [generated input schemas](https://codegraphcontext.github.io/reference/mcp-catalog/).

## Features and workflows

| Task | Example |
| --- | --- |
| Index or refresh source | `cgc index .`, `cgc update .` |
| Search symbols and source | `cgc find name MyClass`, `cgc find content payment` |
| Trace calls | `cgc analyze callers my_function`, `cgc analyze calls my_function` |
| Trace a call chain | `cgc analyze chain main save_record` |
| Inspect imports or inheritance | `cgc analyze deps my_module`, `cgc analyze tree BaseController` |
| Review complexity or unused-code candidates | `cgc analyze complexity --threshold 10`, `cgc analyze dead-code` |
| Keep an index current | `cgc watch . --sync-on-start` |
| Generate a scoped report | `cgc report --repo . --output CGC_REPORT.md` |
| Export a diagram | `cgc diagram . --format mermaid --output architecture.mmd` |
| Isolate workspaces | `cgc context create my-project`, `cgc index . --context my-project` |
| Ingest database schemas | `cgc datasource --help` |
| Explore architectural metrics | `cgc simulate --help` |

`cgc watch` runs in the foreground; press **Ctrl+C in its terminal** to stop it. Use `--poll` for Docker bind mounts or network filesystems when native events do not arrive. `cgc unwatch` and `cgc watching` cannot manage a separate CLI process; MCP clients use `unwatch_directory` and `list_watched_paths` on the owning server.

Tree-sitter extraction and reference resolution vary by language and construct. Dynamic calls can be unresolved, inferred links can be ambiguous, and “dead code” means a candidate without indexed callers. Confirm findings against source and tests. See [operating notes](docs/docs/reference/mcp-operating-notes.md).

### Ignoring files

CGC applies default exclusions, `.gitignore`, and `.cgcignore` rules. For example, place this in the repository root:

```gitignore
build/
dist/
node_modules/
.venv/
*.log
```

Context-level ignore files and configuration also affect scope. See the [indexing guide](docs/docs/guides/indexing.md).

## Supported languages and formats

The Python indexing pipeline dispatches the following parsers:

| Language / format | Language / format | Language / format |
| --- | --- | --- |
| Python (including Jupyter notebooks) | JavaScript | TypeScript |
| TSX | Java | C |
| C++ | C# | Go |
| Rust | Ruby | PHP |
| Swift | Kotlin | Dart |
| Perl | Lua | Scala |
| Haskell | Elixir | Emacs Lisp (`elisp`) |
| HTML | CSS | Svelte |
| Vue | Solidity | HCL (Terraform / Terragrunt) |

Build metadata extraction also handles Maven `pom.xml` and Gradle build files. The website's browser parser has its own WASM grammar set and does not provide the full Python/SCIP indexing pipeline. See [language support and extension guidance](docs/docs/contributing_languages.md).

**HCL notes:** `.tf`, `.tfvars` and `.hcl` cover Terraform, OpenTofu and Terragrunt. HCL declares
rather than calls, so it contributes blocks, variables and cross-configuration imports but no
function calls. See [HCL coverage](docs/docs/contributing_languages.md#hcl-limitations-v1).

**Solidity notes:** `.sol` uses Tree-sitter via `tree-sitter-language-pack` (no SCIP). Supports Foundry remappings, modifier invocations, `using Lib for T`, and `emit` / custom-error `revert` as CALLS. See [Solidity coverage](docs/docs/contributing_languages.md#solidity-limitations-v1).

**Kotlin notes:** Annotations are recorded on functions and classes as `decorators`, retaining
their arguments (`@Preview(showBackground = true)`). This makes `find_dead_code`'s
`exclude_decorated_with` usable on Kotlin and Android codebases — for example excluding
`Composable`, `Preview`, `Test` and `Provides`. That filter matches on functions, so class-level
annotations do not affect it. Annotations on interfaces, objects, constructors, parameters and
properties are not yet recorded.

### Wails, Go RPC, and cgo

Calls are also followed where they leave the language or the process:

| Supported | What is linked |
| --- | --- |
| **Wails v2** | Functions generated in `wailsjs` → bound Go methods; models in `models.ts` → Go structs |
| **Wails v3** | Functions generated in `frontend/bindings` and `Call.ByName(...)` → methods of the services; models → Go structs |
| **Go RPC** (`net/rpc` and libraries with the same API) | `client.Call("Service.Method", args, &reply)` → the method of the registered service, with the fields of both sides compared |
| **cgo** | `C.name(...)` → C functions and C++ functions declared `extern "C"`; C and C++ code → Go functions with `//export` |

No configuration and no Go toolchain is needed. See the [guide with examples, queries, and limits](docs/docs/guides/wails-rpc-cgo.md).

---

## Database options

Fresh installations and new global, named, or per-repository contexts use these defaults unless a backend is configured:

| Platform | Python 3.10 / 3.11 | Python 3.12+ |
| --- | --- | --- |
| Windows | **Relate** | **Relate** |
| Linux | **Relate** | **FalkorDB Lite** |
| macOS | **Relate** | **FalkorDB Lite** |

Relate is included in the standard install wherever it is the default. On Linux/macOS with Python 3.12+, install `pip install 'codegraphcontext[relate]'` to opt in. Existing contexts and explicit saved choices, including KuzuDB, are preserved; changing the default does not migrate an existing graph.

| Backend | Identifier | Deployment and availability |
| --- | --- | --- |
| Relate | `relate` | Native in-process Cypher graph; default on Windows and Python 3.10/3.11. Optional elsewhere through the `relate` extra. |
| FalkorDB Lite | `falkordb` | Local worker; typical default on Linux/macOS with Python 3.12+ and a usable `falkordblite` installation. |
| KuzuDB | `kuzudb` | Local native alternative or fallback where its driver is available. CGC excludes it on macOS/Windows with Python 3.14+. |
| LadybugDB | `ladybugdb` | Local native property graph; an explicit option or fallback when Kuzu is unavailable. |
| FalkorDB Remote | `falkordb-remote` | FalkorDB server selected with its host, port, authentication, and graph settings. |
| Neo4j | `neo4j` | Bolt server; configure an existing instance or run `cgc neo4j setup`. |
| Nornic DB | `nornic` | Neo4j-compatible Bolt server configured through `NORNIC_*` settings. |

Select a default with `cgc config db <identifier>`. Use root options before the command for a temporary override:

```bash
cgc --database relate --db-path ./code-graph index ./src
cgc --database relate --db-path ./code-graph analyze callers my_function
```

Engine storage formats differ; use [bundle migration](docs/docs/guides/migrate-between-backends.md) to move an indexed graph. Relate uses a persistent directory, permits one writer with concurrent read-only snapshots, and requires the graph to fit in memory. See the [Relate guide](docs/docs/guides/relate.md), [change-impact example](examples/relate_impact/README.md), and [reproducible database timing suite](benchmarks/databases/README.md). For KuzuDB/LadybugDB, `CGC_EMBEDDED_BUFFER_POOL_MB` defaults to `4096` MiB; `0` uses the library default. This controls the native buffer pool, not total process memory.

**See it working:** the [narrated Relate demonstration](https://codegraphcontext.github.io/guides/relate-hackathon/) traces a shared function through CGC's own source. The [judge quick start](examples/relate_hackathon/README.md) includes the native graph, raw MCP responses, and commands to reproduce the source and persistence checks without an LLM API key.

See [Database Backends](docs/docs/concepts/backends.md), [Configuration](docs/docs/reference/config.md), and [contexts](docs/docs/guides/contexts.md) for fallback rules, connection keys, and storage paths. Performance depends on the workload and environment; the backend list is not a speed ranking.

## SCIP indexing (optional)

Enable compiler-backed symbol resolution for eligible languages:

```bash
cgc config set SCIP_INDEXER true
cgc setup-scip
cgc index .
```

External SCIP tools require their own language toolchains. C/C++ use `scip-clang` with a real `compile_commands.json` (for example, generated by CMake with `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` or [Bear](https://github.com/rizsotto/Bear)). CGC also searches `build/` and `cmake-build-*/`. If it is missing, CGC warns and falls back to Tree-sitter. C# uses `scip-dotnet` and normal `.csproj`/`.sln` restore requirements. SCIP selection is independent of the graph backend. See the [indexing guide](docs/docs/guides/indexing.md).

## Portable bundles

Share or load an indexed graph without parsing the source again:

```bash
cgc bundle export my-project.cgc --repo /path/to/project
cgc bundle inspect my-project.cgc
cgc bundle verify my-project.cgc
cgc bundle import my-project.cgc

cgc registry list
cgc registry search flask
# Use a name returned by the registry:
cgc bundle load flask
```

Import adds to the active graph by default. `--clear` replaces existing graph data and asks for confirmation; use `--yes` only when that replacement is intended. Verification, HMAC signing, password encryption, diffing, merging, and migration are available under `cgc bundle --help`. Availability and age of public bundles depend on the registry; no refresh schedule or fixed load time is guaranteed.

See the [bundle guide](docs/docs/guides/bundles.md) for supported options and the [public bundle browser](https://cgc.codes/#bundle-registry).

## Visualization and HTTP API

```bash
# Local interactive viewer (default: http://127.0.0.1:8000)
cgc visualize --repo /path/to/project

# Visualize results from a specific query
cgc analyze calls my_function --viz

# HTTP gateway, REST bridge, and MCP Streamable HTTP
cgc api start --host 127.0.0.1 --port 8080
```

The local viewer and HTTP gateway are separate servers; choose distinct ports if running both. The gateway exposes `/docs`, `/health`, and `/api/v1/mcp`. `CGC_API_KEY` enables API-key authentication. See [visualization](docs/docs/guides/visualization.md) and the [HTTP API reference](docs/docs/reference/api.md).

The [web playground](https://cgc.codes/explore) can inspect uploaded code or bundles without installing Python. Browser parsing and server-generated bundles have different capabilities; see the [playground guide](docs/docs/guides/playground.md).

### Optional GCF output

```bash
pip install "codegraphcontext[gcf]"
CGC_OUTPUT_FORMAT=gcf cgc mcp start
```

This enables GCF serialization for stdio tool responses. JSON remains the default and the fallback when the optional encoder is unavailable. Savings vary with the response; HTTP responses use JSON.

## Docker

Persist both the source mount and graph configuration across invocations:

```bash
docker run --rm \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  codegraphcontext/codegraphcontext:latest cgc index .

docker run --rm \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  codegraphcontext/codegraphcontext:latest cgc list
```

The Compose service is named `codegraphcontext`. See the [Docker guide](docs/DOCKER.md) for Compose profiles, server connection settings, MCP transport, and image tags.

## Development and contributing

```bash
git clone https://github.com/CodeGraphContext/CodeGraphContext.git
cd CodeGraphContext
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cgc --help
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. See [contributing](.github/CONTRIBUTING.md), the [code tour](docs/docs/guides/onboarding-codebase.md), [testing](docs/TESTING.md), and [updating the documentation](docs/UPDATING_DOCS.md).

Translations are community maintained and may trail the current English README. The documentation header shows its source version; use `cgc version` for your installed package and [PyPI](https://pypi.org/project/codegraphcontext/) for the published release.

## Maintainer and community

Created and maintained by **Shashank Shekhar Singh**.

- [GitHub](https://github.com/Shashankss1205) · [LinkedIn](https://www.linkedin.com/in/shashank-shekhar-singh-a67282228/) · [Email](mailto:shashankshekharsingh1205@gmail.com)
- [Discord](https://discord.com/invite/dR4QY32uYQ) · [Issues](https://github.com/CodeGraphContext/CodeGraphContext/issues) · [Demo video](https://youtu.be/KYYSdxhg1xU)
- [Roadmap](docs/docs/roadmap.md) · [MIT License](LICENSE)
