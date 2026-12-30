# Database timing suite

Measure the real CGC indexing pipeline and materialized Cypher queries on the same
source tree. All seven backend identifiers are supported: `relate`, `falkordb`,
`kuzudb`, `ladybugdb`, `falkordb-remote`, `neo4j` and `nornic`. The suite refuses
backend substitution, checks indexing errors, and compares node/relationship
identity hashes. Each native backend runs in a separate interpreter.
The suite also requires identical query row counts and result hashes. Direct
caller/callee queries project the call-site line so parallel call edges retain
their multiplicity on every engine; the imports workload lists distinct pairs.

## Run the embedded engines

From the repository root, in a Python 3.12+ environment:

```bash
python -m pip install -e '.[dev,relate]' psutil
python benchmarks/databases/run.py --project tests/fixtures/sample_projects \
  --backend relate --backend falkordb --backend kuzudb --backend ladybugdb \
  --output ./database-timings --repeats 3 --query-repeats 15
```

Use a new output directory for every invocation. The default project is the full
multi-language fixture corpus. Prepare the parser grammar cache before timing;
first-use downloads otherwise inflate the first run. On Windows, select Relate,
Kuzu (where available) and Ladybug; FalkorDB Lite runs on Linux/macOS/WSL.

`--lite-transport tcp` explicitly uses the **same installed Lite engine binaries
and production CGC query wrapper**, with a benchmark-only local TCP launcher.
Use it only when Unix sockets are unavailable and label results accordingly. The
default is the production Unix-socket launcher; a failed launch never switches
to another engine.

## Compare embedded engines on ARM64

In GitHub Actions, select **Database timing smoke** and choose **Run workflow**.
Select the ref to test and set **architecture** to `arm64`. Repeat on `x64`
using the same commit and fixture. Pull requests keep the x64 default.

Each run verifies the runner architecture and compares graph identities and
query results across the four embedded engines. Inspect `provenance.json`
for the recorded machine and versions, then compare `results.json` and the
per-engine logs. A missing native dependency fails that run. Parity within
each machine does not establish parity between architectures.

## Include server backends

Supply dedicated, empty benchmark databases. The suite uses the ordinary CGC
connection settings:

| Backend | Required environment settings |
| --- | --- |
| Neo4j | `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`; optional `NEO4J_DATABASE` |
| Nornic | `NORNIC_URI`, `NORNIC_USERNAME`, `NORNIC_PASSWORD`; optional `NORNIC_DATABASE` |
| FalkorDB Remote | `FALKORDB_HOST`, `FALKORDB_PORT`; optional password, SSL and `FALKORDB_GRAPH_NAME` |

Run without `--backend` to select all seven:

```bash
python benchmarks/databases/run.py --project tests/fixtures/sample_projects \
  --output ./all-database-timings --repeats 3 --query-repeats 15 --reset-servers
```

`--reset-servers` deletes the graph in each selected server before each repetition.
Use it only with dedicated benchmark instances. Without this option, populated
servers are refused. Embedded runs always receive a new store. Record server
versions using `CGC_BENCH_NEO4J_VERSION`, `CGC_BENCH_NORNIC_VERSION` and
`CGC_BENCH_FALKOR_REMOTE_VERSION`; record resource settings alongside the report.

## Large-project runs

Clone any repository at a fixed commit, then pass its checkout as `--project`.
For example, the earlier three-project study used:

| Repository | Commit |
| --- | --- |
| scikit-learn/scikit-learn | `5f8d767e4c65cf91f55486738ddbed226d71c7db` |
| django/django | `6627fe5101667a292bc47f62f37edc49eb593207` |
| pandas-dev/pandas | `4e25e60b8bf6b16f6c871a757c8b6d55f54f8629` |

```bash
python benchmarks/databases/run.py --project /path/to/scikit-learn \
  --symbol check_array --symbol check_is_fitted --symbol clone \
  --output ./sklearn-database-timings --repeats 3 --reset-servers
```

Use the same symbols, commits, machine and server settings for every engine. A
large graph export can exceed an engine's result-size guard; that run is reported
as failed rather than accepted on counts alone. Server startup/provisioning is
outside the indexing timer.

## Evidence and interpretation

- `summary.md`: indexing medians, completed-run counts and graph parity.
- `results.json`: all per-run summaries and per-case query samples, row counts,
  identity digests, Cypher and parameters, errors, startup/close times and worker
  process-tree peak RSS. Failed runs remain in the file and make the command fail.
- `provenance.json`: Python, platform, available memory, package versions, source
  commits, workload settings and declared server versions.
- `<backend>-<repeat>/worker.log` and `result.json`: independent raw run evidence.

The primary indexing total adds native store/schema opening to the complete CGC
pipeline. Pipeline-only time includes GraphBuilder's schema work; Kuzu/Ladybug
initialize their native schema earlier during opening. Server process boot and
closing/checkpointing are separate. All runs use source and
variables enabled, four parser workers, and SCIP/vector/inheritance post-resolution
disabled. Kuzu/Ladybug use a fixed 1 GiB buffer pool. Native engine defaults still
differ; this measures the supported CGC adapters, not identically tuned engines.

Queries cover symbol lookup, direct callers/callees, two-hop impact, complexity
ranking and imports. Each case receives two warmups and 15 timed executions by
default, with deterministic randomized execution order. Results are fully
materialized. An overall query median mixes workloads; compare categories and
nonempty cases in the raw evidence. This measures warm serial latency, not cold
disk access or concurrent MCP throughput. Backend order rotates across repetitions;
the OS page cache is not cleared. External server memory is excluded from worker
RSS, so that metric cannot rank server and embedded memory consumption.

Correctness validation maps native node IDs to full natural identities before
hashing relationship endpoints. Native IDs are excluded from the fingerprints;
this avoids projecting all endpoint properties across the entire typed schema.
