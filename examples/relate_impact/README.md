# CGC + Relate: small change-impact demo

This small terminal demo indexes three Python files with CGC's normal
Tree-sitter pipeline and stores the resulting graph in **Relate**. It needs no
LLM key, Docker container, or database server.

From the repository root, with Python 3.10 or later:

```bash
python -m pip install 'codegraphcontext[relate]==0.6.15' 'relate-db==1.5.0'
python examples/relate_impact/demo.py --output /tmp/cgc-relate-demo
```

Use a new output directory each time. On Windows, choose a writable local path
such as `./cgc-relate-demo`. First use of CGC's parser may download its grammar;
see the [offline grammar guidance](../../docs/docs/reference/mcp-operating-notes.md#first-use-grammars-and-offline-work).

The demo answers: **what code should I review if `apply_discount` changes?**

It verifies this connected path using CGC's caller and call-chain tools:

```text
handle_order -> checkout -> calculate_total -> apply_discount
```

It then closes Relate, reopens the persisted store read-only, and checks that
the same path is still present. The output directory contains the sample source,
the `graph/` store, and `results.json` with observed counts, timing and results.

To explore it manually after the demo:

```bash
cgc --database relate --db-path /tmp/cgc-relate-demo/graph analyze callers apply_discount
cgc --database relate --db-path /tmp/cgc-relate-demo/graph analyze chain handle_order apply_discount
cgc --database relate --db-path /tmp/cgc-relate-demo/graph query 'MATCH (a:Function)-[:CALLS]->(b:Function) RETURN a.name AS caller,b.name AS callee'
```

The graph gives static-analysis candidates for review, not an exhaustive proof
of runtime impact. For a demonstration using CGC's own production source, see
the [narrated video and judge evidence](../relate_hackathon/README.md).

Observed on Linux with Python 3.12 and Relate 1.5.0 during validation:

```text
CGC + Relate 1.5.0: 3 source files
Indexed 18 nodes and 20 relationships in 0.591s
Direct caller: calculate_total
Upstream callers: calculate_total, checkout, handle_order
Connected path: handle_order -> checkout -> calculate_total -> apply_discount
Persistence: the same path was verified after closing and reopening Relate.
```

The timing is one run of this tiny fixture, not a general performance benchmark.
