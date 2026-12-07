# Quick Reference

```bash
cgc version
cgc doctor
cgc index .
cgc list
cgc stats
cgc find name my_function
cgc analyze callers my_function
cgc query "MATCH (f:Function) RETURN f.name LIMIT 10"
cgc watch . --sync-on-start
# Stop the foreground watcher with Ctrl+C.
```

For bundles, use names returned by the current registry:

```bash
cgc registry list --unique
cgc registry search flask
cgc bundle export project.cgc --repo /path/to/project
cgc bundle inspect project.cgc
cgc bundle verify project.cgc
cgc bundle import project.cgc
```

Import adds to the graph by default; `--clear` replaces existing graph data. Public artifact availability and load times vary.

[Full CLI reference](docs/reference/cli.md) · [Bundle guide](docs/guides/bundles.md) · [Website registry](https://cgc.codes/#bundle-registry) · [MCP workflows](docs/reference/mcp.md)
