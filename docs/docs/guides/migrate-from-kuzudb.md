# Migrating CGC Graphs from KuzuDB

KuzuDB is deprecated in CGC because its upstream engine is archived. Normal
installs use maintained backends: FalkorDB Lite where available, LadybugDB for
cross-platform embedded use, or a configured graph server. Kuzu is no longer
selected implicitly or installed as a core dependency.

Existing Kuzu stores remain accessible by explicit `kuzudb` selection with
the optional `codegraphcontext[kuzu]` installation during the migration window.
No removal release is assigned yet. CGC retains the shared embedded adapter and
compatibility tests; it warns on legacy selection so existing users can plan
their move before runtime access is removed.

## Keep the Source and Target Separate

Stop servers, gateways, watchers, and other writers using either store. Back up
the Kuzu database before opening it with CGC, which may apply schema compatibility
updates. Identify its exact path from the active [configuration context](contexts.md),
`KUZUDB_PATH`, or your explicit `--db-path` override.

Kuzu and Ladybug use incompatible storage formats. Changing `DEFAULT_DATABASE`
or renaming the directory does not transfer the graph. Use a fresh target path
and retain the source until the new graph has been verified. CGC does not scan
for legacy stores or migrate them during startup.

## Export and Import with the Merged Migration Command

Use the [backend-neutral migration command](migrate-between-backends.md) to copy
the graph through a retained `.cgc` checkpoint without re-indexing:

```bash
cgc bundle migrate ./kuzu-to-ladybug.cgc \
  --from kuzudb --source-path /data/cgc/kuzudb \
  --to ladybugdb --target-path /data/cgc/ladybugdb
```

The target must be empty. Migration refuses overlapping paths and existing
checkpoints. Source export and target import run in separate processes so the
two native engines never share an interpreter. Import failures can leave a
partial target; the completed checkpoint remains available for recovery into
another empty target.

### Use an Older Interpreter for the Archived Driver

If the Kuzu driver cannot run in your main environment, install the same CGC
version with its `kuzu` extra in a separate compatible environment (e.g. Python
3.13). Kuzu 0.11.3 has no Python 3.14 wheels for macOS or Windows.

```bash
python3.13 -m venv /opt/cgc-kuzu
/opt/cgc-kuzu/bin/python -m pip install 'codegraphcontext[kuzu]==<CGC_VERSION>'
cgc bundle migrate ./kuzu-to-ladybug.cgc \
  --from kuzudb --source-path /data/cgc/kuzudb \
  --source-python /opt/cgc-kuzu/bin/python \
  --to ladybugdb --target-path /data/cgc/ladybugdb
```

Replace `<CGC_VERSION>` with the version running in the target environment.
On Windows, the source interpreter is `Scripts\python.exe` inside the venv.
A compatible container can also export with `cgc bundle export --all` when
no suitable local interpreter is available. Mount the source and checkpoint
directory, stop writers, and import the resulting bundle in the target
environment. Both environments must use the same CGC version.

## Verify Before Switching Configuration

```bash
cgc bundle inspect ./kuzu-to-ladybug.cgc
cgc --database ladybugdb --db-path /data/cgc/ladybugdb list
cgc --database ladybugdb --db-path /data/cgc/ladybugdb stats
cgc --database ladybugdb --db-path /data/cgc/ladybugdb cypher \
  'MATCH ()-[r]->() RETURN count(r) AS relationships'
```

Compare repositories, node and relationship counts, and representative queries
with the source. Then update the owning context's backend and database path.
For global configuration using the example paths:

```bash
cgc config set LADYBUGDB_PATH /data/cgc/ladybugdb
cgc config db ladybugdb
```

Named and per-repository contexts have their own path configuration; update
those following [Configuration Contexts](contexts.md). Keep the source backup
and checkpoint until verification is complete. Returning to the source after
new writes in the target does not copy those writes back.
