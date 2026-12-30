# Adding Language Support

## Supported languages and formats

The Python engine's file-extension registry is in `tools/graph_builder.py`; language dispatch is in `tools/tree_sitter_parser.py`. This table describes that engine, not the website's smaller browser/WASM parser.

<!-- language-registry:start -->
| Parser key | Language / format | Registered extensions |
| --- | --- | --- |
| `python` | Python | `.py`, `.pyi`, `.ipynb` |
| `javascript` | JavaScript | `.js`, `.jsx`, `.mjs`, `.cjs` |
| `go` | Go | `.go` |
| `typescript` | TypeScript | `.ts`, `.mts`, `.cts`, `.d.ts` |
| `tsx` | TSX | `.tsx` |
| `cpp` | C++ | `.cpp`, `.h`, `.hpp`, `.hh` |
| `rust` | Rust | `.rs` |
| `c` | C | `.c` |
| `java` | Java | `.java` |
| `ruby` | Ruby | `.rb` |
| `c_sharp` | C# | `.cs` |
| `php` | PHP | `.php` |
| `kotlin` | Kotlin | `.kt` |
| `scala` | Scala | `.scala`, `.sc` |
| `swift` | Swift | `.swift` |
| `haskell` | Haskell | `.hs` |
| `dart` | Dart | `.dart` |
| `perl` | Perl | `.pl`, `.pm` |
| `lua` | Lua | `.lua` |
| `elixir` | Elixir | `.ex`, `.exs` |
| `elisp` | Emacs Lisp | `.el` |
| `solidity` | Solidity | `.sol` |
| `html` | HTML | `.html` |
| `css` | CSS | `.css` |
| `svelte` | Svelte | `.svelte` |
| `vue` | Vue | `.vue` |
| `hcl` | HCL | `.tf`, `.tfvars`, `.hcl` |
<!-- language-registry:end -->

Python includes Jupyter notebook cell ingestion. Type stubs (`.pyi`) contribute declarations, imports and type aliases without runtime calls. When both files exist, Python imports prefer the `.py` implementation. Maven `pom.xml` and Gradle build metadata are handled by separate build extraction passes. Other configuration/text files can receive minimal `File` nodes without language-level symbol extraction. Supported declarations and relationships vary by language and source construct.

## Add or extend a parser

1. **Inspect a nearby implementation** in `src/codegraphcontext/tools/languages/`. Language query strings generally live in that module. Parsers wrap `TreeSitterParser` and return standardized records; there is no common `BaseParser` class or `parser_factory.py` to extend.
2. **Add the language module**, defining its queries, extraction, source coordinates, scope handling, and `parse(path, is_dependency=False, **kwargs)` behavior. Use the existing language modules as the implementation contract rather than a generic pseudocode base class.
3. **Register dispatch** in `LANGUAGE_PARSER_MAP` inside `tools/tree_sitter_parser.py`. Add the file extensions in `GraphBuilder.parsers`, and update grammar/extension mappings in `utils/tree_sitter_manager.py`. Verify discovery and any SCIP extension mapping separately.
4. **Add pre-scan/resolution integration where needed** in `tools/indexing/`. Extracted syntax alone is not proof of correct cross-file calls or inheritance.
5. **Add source fixtures and regression coverage** under `tests/fixtures/sample_projects/`, `tests/unit/parsers/`, and relevant integration tests. Include ambiguity, absent targets, nested declarations, and update/delete behavior.
6. **Check storage parity** against the semantic contract in `tools/indexing/schema_contract.py` and the embedded schema in `core/embedded_schema.py`. Run native backend tests in separate processes.
7. **Update this table and the README**, then run the [documentation checks](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/docs/UPDATING_DOCS.md). Website WASM support requires its own grammar and parser work.

## Verification and diagnostic queries

Index a known fixture in an isolated store, then check actual definitions and relationships:

```bash
cgc --database kuzudb --db-path /tmp/cgc-language-check index tests/fixtures/sample_projects/sample_project
cgc --database kuzudb --db-path /tmp/cgc-language-check query "MATCH (f:File) RETURN f.path, f.language LIMIT 20"
cgc --database kuzudb --db-path /tmp/cgc-language-check query "MATCH (f:Function) RETURN f.name, f.path, f.line_number LIMIT 20"
cgc --database kuzudb --db-path /tmp/cgc-language-check query "MATCH (a:Function)-[:CALLS]->(b:Function) RETURN a.name, b.name LIMIT 20"
```

Use a fresh path for each independent test. Choose another supported backend when a Kuzu driver is unavailable for the interpreter/platform.

### Emacs Lisp smoke check

Emacs Lisp support uses the `elisp` grammar already distributed by `tree-sitter-language-pack`; no external Emacs process or manual grammar compilation is required for the Tree-sitter path.

To smoke-test the checked-in two-file fixture against an isolated Kuzu database:

```bash
tmpdir=$(mktemp -d)
export PYTHONPATH=src
export DEFAULT_DATABASE=kuzudb
export CGC_RUNTIME_DB_TYPE=kuzudb
export CGC_RUNTIME_DB_PATH="$tmpdir/kuzu.db"

uv run python -m codegraphcontext index tests/fixtures/sample_projects/sample_project_elisp --force

uv run python -m codegraphcontext query "MATCH (f:File) WHERE f.path ENDS WITH '.el' RETURN f.name AS file ORDER BY file"
uv run python -m codegraphcontext query "MATCH (fn:Function) WHERE fn.lang = 'elisp' RETURN fn.name AS function ORDER BY function"
uv run python -m codegraphcontext query "MATCH (v:Variable) WHERE v.lang = 'elisp' RETURN v.name AS variable ORDER BY variable"
uv run python -m codegraphcontext query "MATCH (f:File)-[:IMPORTS]->(m:Module) RETURN f.name AS file, m.name AS module ORDER BY file, module"
uv run python -m codegraphcontext query "MATCH (caller:Function)-[:CALLS]->(callee:Function) WHERE caller.lang = 'elisp' RETURN caller.name AS caller_name, callee.name AS callee_name ORDER BY caller_name, callee_name"

rm -rf "$tmpdir"
```

Expected results include `foo-core.el` and `foo-ui.el`, function nodes such as `foo-core-greet` and `foo-ui-render`, variable nodes such as `foo-core-count` and `foo-core-loud`, module nodes for `cl-lib`, `foo-core`, and `foo-ui`, and direct call edges including `foo-ui-render -> foo-core-greet` and `foo-core-greet -> foo-core-format`.

### Solidity smoke check

Solidity support uses the `solidity` grammar from `tree-sitter-language-pack` (JoranHonig/tree-sitter-solidity). There is no SCIP indexer in v1 — Tree-sitter only.

```bash
tmpdir=$(mktemp -d)
export PYTHONPATH=src
export DEFAULT_DATABASE=kuzudb
export CGC_RUNTIME_DB_TYPE=kuzudb
export CGC_RUNTIME_DB_PATH="$tmpdir/kuzu.db"

uv run python -m codegraphcontext index tests/fixtures/sample_projects/sample_project_solidity --force

uv run python -m codegraphcontext query "MATCH (f:File) WHERE f.path ENDS WITH '.sol' RETURN f.name AS file ORDER BY file"
uv run python -m codegraphcontext query "MATCH (c:Class) WHERE c.lang = 'solidity' RETURN c.name AS class ORDER BY class"
uv run python -m codegraphcontext query "MATCH (fn:Function) WHERE fn.lang = 'solidity' RETURN fn.name AS function ORDER BY function"
uv run python -m codegraphcontext query "MATCH (a)-[:INHERITS]->(b) RETURN a.name AS child, b.name AS parent ORDER BY child, parent"
uv run python -m codegraphcontext query "MATCH (caller:Function)-[:CALLS]->(callee) WHERE caller.lang = 'solidity' RETURN caller.name AS caller_name, callee.name AS callee_name ORDER BY caller_name, callee_name"

# Foundry remapping fixture
uv run python -m codegraphcontext index tests/fixtures/sample_projects/sample_project_solidity_foundry --force
uv run python -m codegraphcontext query "MATCH (f:File)-[i:IMPORTS]->(m:Module) WHERE f.name = 'App.sol' RETURN m.name, i.full_import_name"

rm -rf "$tmpdir"
```

Expected results include files such as `Greeter.sol` / `BaseGreeter.sol` / `UsingCounter.sol`, classes/interfaces such as `Greeter`, `BaseGreeter`, `IGreeter`, `MathLib`, functions such as `greet` / `bump` / `add`, inheritance `Greeter -> BaseGreeter`, modifier CALLS (`nonEmpty`), `using for` rewrites (`MathLib.add`), emit CALLS (`Greeted`), and remapped imports for `App.sol` resolving `forge-std/Helper.sol` → `lib/helper/src/Helper.sol`.

### Solidity limitations (v1)

| Area | Behavior |
|------|----------|
| SCIP | Not supported — no standard `scip-solidity` batch indexer |
| Yul / `assembly` | Parse-tolerant; bodies not modeled as a separate graph |
| Remappings | Reads `foundry.toml` `remappings = [...]` and `remappings.txt` (longest prefix). Does not run `forge`. Dependencies only under ignored trees (e.g. `node_modules/`) stay unresolved unless remapped into an indexed path |
| `delegatecall` / dynamic targets | Best-effort name matching only |
| Events / custom errors | Declared as Class-like nodes; `emit` / `revert Error()` recorded as CALLS with `call_kind` `emit` / `revert_error` (no separate `EMITS` edge type) |
| Modifiers | Invocations emit CALLS; deep inherited-modifier MRO is best-effort via normal call resolution |
| Noise | Filters free built-ins (`require`, `keccak256`, …) and receivers `vm` / `msg` / `abi` / … |
| Name collisions | Prefer path-qualified Cypher (`WHERE f.path CONTAINS '…'`) in monorepos that also contain TypeScript mirrors |

### Emacs Lisp SCIP follow-up

The initial Emacs Lisp implementation intentionally stays on the Tree-sitter pipeline. There is no standard `scip-elisp` indexer to register in `EXTENSION_TO_SCIP`, and the commonly used `elisp-refs` package is designed as an interactive Emacs reference finder rather than a batch indexer: it searches files recorded in the running Emacs `load-history`, renders results in a special buffer instead of emitting JSON or SCIP data, and exposes useful Lisp-2 function/variable heuristics only through internal APIs.

A future semantic indexer could reuse those heuristics in a dedicated batch wrapper, but it would still need directory discovery, side-effect-safe loading or buffer creation, line/column conversion from character offsets, structured output, and explicit handling for macro expansion and indirect calls. Until that exists, `.el` files should continue to use Tree-sitter indexing with documented limitations around arbitrary macro semantics and dynamic dispatch.

### HCL smoke check

`.tf`, `.tfvars` and `.hcl` are parsed by `languages/hcl.py` (Terraform, OpenTofu, Terragrunt).
The `hcl` grammar ships with every `tree-sitter-language-pack` release in the declared range.

```bash
cgc index ./tests/fixtures/sample_projects/sample_project_hcl --force
cgc query "MATCH (c:Class) WHERE c.lang = 'hcl' RETURN c.name, c.node_type"
cgc query "MATCH (f:File)-[:IMPORTS]->(m:Module) RETURN f.relative_path, m.name"
```

Expect blocks under their Terraform address (`aws_s3_bucket.artifacts`,
`data.aws_caller_identity.current`, `module.logs`), variables as they are referenced
(`var.bucket_name`, `output.bucket_arn`, `local.tags`) and one import per literal module source,
`include` path, `dependency` config path and `dependencies` path. `modules/bucket` is imported
by both `main.tf` and `live/app/terragrunt.hcl`; the `.terraform.lock.hcl` is not indexed. The
graph is pinned by `tests/fixtures/goldens/sample_project_hcl` and
`tests/integration/test_hcl_indexing_smoke.py`.

### HCL graph schema

| Graph element | HCL source | Properties |
| :--- | :--- | :--- |
| `File` | `.tf`, `.tfvars`, `.hcl` | `language = 'hcl'` |
| `Class` | every labelled block other than `variable` and `output` | `name` = Terraform address, `node_type` = block type, `docstring` = literal or heredoc `description`, `line_number`, `end_line`, `lang = 'hcl'` |
| `Variable` | `variable`, `output`, each `locals` entry, bare top-level assignments (`.tfvars`, Terragrunt `inputs`) | `name` = `var.x` / `output.x` / `local.x` / `x`, `value` = default or value as written, `docstring` |
| `Module` | the target of a literal reference | `name` = registry or git address as written, or the absolute path of a local one, which equals that directory's `Directory.path` |
| `(File)-[:CONTAINS]->(Class\|Variable)` | every extracted block and variable | |
| `(File)-[:IMPORTS]->(Module)` | `module { source }`, Terragrunt `terraform { source }`, `include { path }`, `dependency { config_path }`, `dependencies { paths }` | `line_number` of the block |

`Advanced_language_query` serves these through `query_tool_languages/hcl_toolkit.py`.

### HCL limitations (v1)

- No reference extraction, so no `function_calls` and no edges from a block to the variables it
  reads. "Which configurations consume this module" works; "what breaks if I change
  `var.location`" does not yet.
- Only a reference written as a quoted string becomes an import. One built by a function call,
  such as Terragrunt's `find_in_parent_folders("root.hcl")`, names no single target, and imports
  merge into `Module` nodes by name alone, so keeping it would merge every configuration using
  that idiom onto one node.
- A reference relative to the file that writes it is resolved against that file, including
  `${get_terragrunt_dir()}`. Other interpolations are kept as written: `${get_repo_root()}/x`
  names the same file from everywhere, so those configurations should meet on one node.
- `.hcl` is also used by Packer, Nomad, Consul and Vault. Those files parse, but their block
  vocabularies are not modelled, so addresses fall back to `<block type>.<label>`.
