# Roadmap and Planning History

This page separates the current implementation from future work. Package behavior is documented in the guides and generated references; dates and milestone numbers in older planning documents are not release commitments.

## Present in the source

| Area | Current entry point | Practical boundary |
| --- | --- | --- |
| Source indexing | [Indexing guide](guides/indexing.md) | Language/construct coverage varies; SCIP needs external toolchains. |
| Graph storage | [Database backends](concepts/backends.md), [Relate guide](guides/relate.md) | Seven configured identifiers. Relate defaults on Windows and Python 3.10/3.11; FalkorDB Lite on Linux/macOS with Python 3.12+. Native availability and query support differ. |
| CLI, stdio MCP, and HTTP | [CLI](reference/cli.md), [MCP](reference/mcp.md), [HTTP](reference/api.md) | Client versions, process ownership, and transport behavior require separate validation. |
| Bundles and migration | [Bundles](guides/bundles.md), [migration](guides/migrate-between-backends.md) | Verification, signing, encryption, diff, and merge already exist; engine files are not interchangeable. |
| Watchers and hooks | [Indexing](guides/indexing.md), [CLI hooks](reference/cli.md#git-hooks-hook) | Watchers belong to their process; cross-process CLI control is unsupported. |
| Website playground | [Playground](guides/playground.md) | Browser extraction differs from Python/server indexing. |
| Frameworks and datasources | [Graph model](concepts/graph-model.md), [Wails, Go RPC, and cgo](guides/wails-rpc-cgo.md), [datasources](guides/datasource-indexing.md) | Static mappings cover supported constructs, not general runtime dataflow. |
| Architectural simulation | `cgc simulate --help` | In-memory graph mutations and implementation-defined metrics; not a substitute for executing the application. |

## Areas for further work

- Broader language/construct coverage, measured with positive and negative source fixtures.
- Native backend/platform parity, including ownership, recovery, memory, and query behavior.
- Persistent job state and stronger lifecycle guarantees across process restarts.
- General writes through a long-lived embedded database owner; current CLI gateway delegation covers supported reads.
- More repeatable repository benchmarks with actual engine identity and resource measurements.
- Smaller components and generated references that reduce code/documentation drift.

Prioritization and acceptance depend on the relevant issue or pull request. Use the [issue tracker](https://github.com/CodeGraphContext/CodeGraphContext/issues) and [pull requests](https://github.com/CodeGraphContext/CodeGraphContext/pulls) to check current work.

## Historical proposals

The repository's [master roadmap](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/ROADMAP.md) and [architecture snapshot](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/docs/ARCHITECTURE.md) retain the earlier 0.4.x planning baseline. Their inventories, line counts, proposed command names, schedules, and unchecked milestones can predate implemented features. Consult the current guides and source before treating an item as missing or complete.
