# CodeGraphContext Bundles

A `.cgc` bundle contains a pre-indexed graph snapshot. Import reconstructs the stored graph without parsing source again; time and compatibility depend on its size, format, and target backend.

```bash
cgc bundle export project.cgc --repo /path/to/project
cgc bundle inspect project.cgc
cgc bundle verify project.cgc
cgc bundle import project.cgc
```

See the maintained [bundle guide](docs/guides/bundles.md) for registry discovery, signing, encryption, diff, merge, Python APIs, and operational limits. For an entire graph migration into an empty backend, follow [Migrate Between Backends](docs/guides/migrate-between-backends.md).

`--clear` replaces existing graph data; ordinary import adds to it. Use `cgc bundle --help` for the installed command set.
