# Code graph accuracy reproduction

`cgc_edges.py` is a corrected CGC export adapter for the MIT-licensed
[PipesHub codegraph benchmark](https://github.com/pipeshub-ai/codegraph-bench),
based on its adapter at `a16d98c482b810741e82ebc9a7665a467ae26d55`.
The upstream license is retained in `UPSTREAM_LICENSE`.

The adapter preserves file-level and recursive calls, reads existing class
ownership without the polymorphic label predicate that lost ownership in our
Kuzu control, and exports the new `IMPORTS_FROM` and `IMPORTS_SYMBOL` edges.
The latter maps to the benchmark's `IMPORTS` symbol relation. Raw legacy
`File -> Module` imports remain unscored: unresolved names are not guessed targets.

Use this same adapter for both baseline and candidate databases; do not compare
a corrected candidate export with an uncorrected baseline. The answer keys and
scorer are unchanged.

```bash
python benchmarks/code_graph_accuracy/cgc_edges.py /path/to/graph.kuzu /path/to/repository /path/to/edges.jsonl
```

The adapter currently reads Kuzu databases. Its absence of a resolved-import
table on older CGC releases is handled explicitly. It does not index code or
add a resolution algorithm; all targets come from existing graph relationships.

The Python implementation persists derived Python imports. Package and
module imports, aliases, relative imports, scoped imports, module re-exports,
and definitions (functions, classes, variables) use CGC's Python import-target
resolver. Namespace packages with no implementing file and ambiguous or
external targets do not get invented file/definition edges. Other languages
still retain their legacy `IMPORTS` records. Java also persists explicit local
type and static-member imports using declared packages, source roots and repository
scope. Wildcard imports participate in name resolution without inventing a
dependency on every member of a package. Unresolved/external/ambiguous Java imports
retain their raw record without a guessed target.

Java call resolution retains lexical bindings, parameter/return types, generic
arguments and receiver-expression structure. This covers qualified fields,
inherited members, primitive/wrapper invocation conversions, overloads, varargs,
anonymous initializers and field-owned constructor calls. Interface dispatch
expansion is scoped to the actual interface and matching signature. Unknown
receivers produce diagnostics instead of global member-name matches. This is a
repository-local static resolver; unsupported expressions remain unresolved.

Full Tree-sitter/SCIP indexing refreshes these links after writing the source
nodes. Watcher events refresh them against the complete current parsed context,
including unchanged importers of renamed or removed definitions. Existing raw
imports and their public consumer contract are preserved.
