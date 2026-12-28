# Portable CGC Bundles and Registries

A `.cgc` bundle is a portable snapshot of indexed graph data. Importing it reconstructs nodes and relationships without parsing the source again. Loading time and compatibility depend on bundle size, format, CGC version, and target backend.

## Export and inspect

```bash
# Export one repository, or omit --repo to export the active graph
cgc bundle export my-project.cgc --repo /path/to/project
cgc bundle inspect my-project.cgc
cgc bundle inspect my-project.cgc --json
cgc bundle verify my-project.cgc
```

`cgc export` is a shortcut for `cgc bundle export`. Export supports `--no-stats`, `--exclude-labels`, and `--context`. Use the full `bundle export` command for signing and encryption options.

An unencrypted bundle is a ZIP archive containing `metadata.json`, `schema.json`, `nodes.jsonl`, `edges.jsonl`, and descriptive/statistical files where included. Metadata records the format and source package version. Node properties use the [stored graph model](../concepts/graph-model.md); edges reference exported node IDs. Treat IDs as graph identities, not stable semantic identifiers across arbitrary source edits.

Use `bundle inspect` rather than assuming every envelope is an ordinary ZIP: password-encrypted bundles require decryption first. `bundle verify` checks structure, checksums, and any supplied signing key. It does not prove source correctness or publisher identity without a trusted key.

## Import a local bundle

```bash
cgc bundle import my-project.cgc
# Equivalent local-file shortcut:
cgc load ./my-project.cgc
```

Import adds to the active graph by default. To replace its existing graph data, explicitly request a clear:

```bash
cgc bundle import my-project.cgc --clear
# For intentional replacement in non-interactive automation:
cgc bundle import my-project.cgc --clear --yes
```

`--clear` deletes existing graph data before import; it is broader than replacing one copy of a bundle. Confirm the context and keep a backup. A failed import can leave partial data. Verify repository paths and representative queries after import, especially on another machine or backend.

To move an entire graph into an empty backend while retaining a checkpoint, use [Migrate Between Backends](migrate-between-backends.md). Engine data files themselves are not interchangeable.

## Registry discovery and loading

```bash
cgc registry list --unique
cgc registry search flask
cgc registry download flask --output ./bundles
cgc bundle load flask
```

Use names returned by the current registry. `cgc bundle load` (or `cgc load`) accepts a registry name or local file. It downloads a registry bundle when needed, then imports it. `cgc registry download --load` combines download and import.

Browse the [public registry](https://cgc.codes/#bundle-registry) for available bundles. Availability, age, source commit, and download size come from the registry metadata.

A weekly job indexes [well-known repositories](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/website/src/data/popular-repos.json) at their latest release and replaces the bundle it made for the previous one. Every other bundle stays as it was when somebody generated or uploaded it.

Request generation for a missing public GitHub repository:

```bash
cgc registry request https://github.com/pallets/flask
```

Generation depends on the hosted service and its build queue. The CLI's `--wait` option is reserved and does not implement completion polling; check the returned service information and registry instead. A submitted request is not a completed bundle.

## Signing and encryption

The full bundle commands support HMAC signing and password encryption. Configure the keys through the environment, then use:

```bash
# Reads CGC_BUNDLE_SIGN_KEY and CGC_BUNDLE_PASSWORD when set
cgc bundle export private.cgc --repo /path/to/project

# Reads CGC_BUNDLE_VERIFY_KEY and CGC_BUNDLE_PASSWORD when set
cgc bundle verify private.cgc
cgc bundle inspect private.cgc
cgc bundle import private.cgc
```

`CGC_BUNDLE_VERIFY_KEY` must match the export signing key. Equivalent options are `--sign-key`/`--encrypt-password` on export and `--verify-key`/`--password` on verification, inspection, and import. Run the command's `--help` for details. HMAC verification relies on a shared trusted secret; it is not a public-key signature system.

Bundles contain stored source and property values. `INDEX_SOURCE` and `REDACT_SECRETS` are separate settings. If preparing a shareable graph, set the intended indexing policy, rebuild the intended repository, and inspect the resulting bundle before distributing it. Redaction is heuristic and does not remove values from previously indexed data retroactively.

## Diff and merge

```bash
cgc bundle diff before.cgc after.cgc
cgc bundle diff before.cgc after.cgc --json
cgc bundle merge api.cgc web.cgc --output combined.cgc
```

Diff compares exported node and edge identities; moving a declaration can appear as a removal and addition. Merge combines bundle records and deduplicates graph identities. It does not resolve semantic conflicts between two versions of a source repository. Compare separate snapshots before importing them into one shared graph.

## Python API

```python
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.cgc_bundle import CGCBundle

# Assumes the desired CGC configuration is already loaded into this process.
manager = get_database_manager()
try:
    bundle = CGCBundle(manager)
    success, message = bundle.export_to_bundle(
        Path("my-project.cgc"),
        repo_path=Path("/path/to/project"),
        include_stats=True,
    )
    if not success:
        raise RuntimeError(message)
finally:
    manager.close_driver()
```

Use the CLI for normal context/configuration resolution. The Python factory itself does not run the CLI credential-loading chain.

## Troubleshooting

- **Verification fails:** retain the original bundle and inspect the reported checksum, format, signing-key, or password error. Download a fresh copy from its known source if appropriate.
- **Import fails:** check the actual backend, supported format, source/target paths, permissions, and available memory. Do not automatically retry with `--clear`.
- **Registry name is missing:** run `cgc registry search` and use a returned identifier, or request generation. Website fallback examples do not prove a bundle is available.
- **Imported source cannot be opened:** inspect stored repository/file paths and local source availability. A graph snapshot does not install the original checkout.

For the complete option set, run `cgc bundle --help` and the relevant subcommand's `--help`.
