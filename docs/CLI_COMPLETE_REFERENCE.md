# CLI Command Reference

The maintained reference is [CLI Command Reference](docs/reference/cli.md), published at [codegraphcontext.github.io/reference/cli/](https://codegraphcontext.github.io/reference/cli/).

Run `cgc --help` and `cgc <command> --help` for your installed version. Root database/path flags precede the command; command-specific options follow it:

```bash
cgc --database ladybugdb --db-path /path/to/store index .
cgc analyze callers my_function --context my-workspace
```

See [installation](docs/getting-started/installation.md), [configuration](docs/reference/config.md), [MCP setup](docs/getting-started/mcp-setup.md), and [bundles](docs/guides/bundles.md) for complete workflows. This path remains as a compatibility entry point rather than maintaining a second command list.
