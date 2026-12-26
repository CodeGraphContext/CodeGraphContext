# The Code Graph Model

CGC stores a directed property graph. The indexing writers and embedded schema define its labels, properties, and relationships. Language-specific parsers populate different subsets; a declared label does not mean every language emits it.

## Code nodes

| Label | Meaning | Common stored properties |
| --- | --- | --- |
| `Repository` | Indexed source root | `path` (absolute), `name`, `is_dependency`, `indexed_at`, `commit_hash`, `index_state` (one hash over all the graph depends on, in a KuzuDB with the number of links behind it; empty after an update by the watcher; `unfinished …` with the host and the process while it is written or deleted), `indexed_by` (a hash of the version and the settings that every node of the repository is written with, set when an index into an empty graph begins; an update by the watcher keeps it) |
| `Directory` | Directory in the source tree | `path` (absolute), `name` |
| `File` | Indexed source file | `path` (absolute), `relative_path`, `name`, `language`, `package_name`, `is_dependency`, `content_hash` |
| `Module` | Import namespace or module specifier | `name`, `lang`, `full_import_name`, `path` when available |
| `Function` | Function, method, or language-specific callable | `name`, `path`, `line_number`, `end_line`, `occurrence_index`, `lang`, `cyclomatic_complexity`, `args`, `arg_types`, `decorators`, `source`, `docstring` |
| `Class` | Class-like declaration | `name`, `path`, `line_number`, `end_line`, `occurrence_index`, `lang`, `decorators`, `node_type` |
| `Variable` | Stored binding or assignment | `name`, `path`, `line_number`, `value`, `context`, `lang` |
| `Parameter` | Function parameter | `name`, `path`, `function_line_number` |

Other language-specific labels include `Trait`, `Interface`, `Macro`, `Struct`, `Enum`, `EnumMember`, `Union`, `Record`, `Property`, `Annotation`, `Mixin`, `Extension`, and `Object`. External references can use `ExternalClass`.

Use **`line_number`**, **`lang`**, and **`cyclomatic_complexity`** when querying function nodes. `File` uses `language`. These are different properties; `start_line`, `language` on a function, or `complexity` are not substitutes. Source and optional properties may be absent or empty, depending on indexing settings and language coverage.

File identity is its absolute `path`. Function and class identity includes `(name, path, line_number, occurrence_index)`, so distinct declarations on one line can remain separate. Embedded engines derive a `uid` for positional entities. These IDs can change when source files move or lines are inserted.

## Relationships

| Relationship | Typical direction | Meaning |
| --- | --- | --- |
| `CONTAINS` | Repository → Directory/File; File/Class → declaration | Physical or lexical containment |
| `IMPORTS` | File → Module | Import recorded from the importing source file |
| `CALLS` | Callable → resolved target | Resolved invocation, with call-site metadata |
| `HEURISTIC_CALLS` | Callable → inferred target | Lower-confidence inference where emitted |
| `INHERITS` | Class-like declaration → base | Inheritance |
| `IMPLEMENTS`, `INCLUDES`, `EMBEDS` | Declaration → related type | Interfaces, mixins, or composition, depending on language |
| `HAS_PARAMETER` | Function → Parameter | Parameter membership |
| `DECORATED_BY` | Declaration → annotation/decorator target | Resolved decoration, where supported |
| `PARTIAL_OF`, `PART_OF`, `METACLASS`, `COMPANION_OF` | Language-specific declaration pairs | Partial declarations and structural relationships |

`IMPORTS` is primarily **File → Module**, not a general File → File dependency graph. Import edges are keyed by `line_number` and `imported_name` and can store `alias`, `full_import_name`, and `lang`. A recursive `(:File)-[:IMPORTS*]->(:File)` query therefore does not describe the normal import model.

## Go calls

CGC derives the type of the operand of a Go call from the indexed source, without running the Go toolchain. A `CALLS` edge goes to the function or method that type selects: promoted methods of embedded structs, methods of generic types with inferred type arguments, every function, closure or method value that a variable is assigned, and functions passed for a parameter that the callee calls. There is no edge where the source does not tell one target:

- a method of an interface, whose implementation is known only at run time;
- a function or method of a package that is not indexed, the standard library included, and a method promoted from deeper than an embedded type of such a package, which may declare it;
- a function value kept in a field, a map, or a channel, or returned by another function.

An `IMPLEMENTS` edge leads from a struct to each interface that it is known to implement by matching the method sets and signatures, in any file or package of the module and in other modules that share a package with that of the interface or import it. If the interface embeds one CGC does not know, the structs of its package that have all the other methods get an edge with `confidence_label: AMBIGUOUS`. A type that is no struct, `type ids []int`, has no node and so no edge.

### Platforms

Where files for several platforms declare the same name, the caller's own `//go:build` constraint and file name choose the declaration; a caller without them is read as `linux/amd64`, one for several platforms as the most common of them. As for the Go command, `android` includes `linux`, `ios` includes `darwin`, and `illumos` includes `solaris`.

The built-in TinyGo profiles cover Pico, Pico 2, and their RP2040 and RP2350 chips. Each profile supplies the corresponding Cortex-M and compiler tags and can be combined with project-defined tags. A file that imports `machine` also uses TinyGo tags unless the import resolves to another package supplied by the project.

## Framework, build, and datasource metadata

Spring beans and HTTP endpoints are properties on normal `Class` and `Function` nodes: for example, `spring_stereotype`, `request_mapping_prefix`, `http_method`, and `http_path`. They are not separate `SpringBean` or `SpringEndpoint` node labels. Framework passes can add `INJECTS`, `PROVIDES_BEAN`, and `EXPOSES_ENDPOINT` relationships.

Build metadata uses `MavenModule`, `GradleModule`, and `ExternalLibrary`, with relationships such as `MODULE_DEPENDS_ON`, `USES_LIBRARY`, `CHILD_MODULE`, and `FILE_BELONGS_TO`.

Datasource ingestion writes `Datasource`, `DbTable`, `DbColumn`, and `RedisKeyPattern` nodes. Tables connect to columns through **`HAS_COLUMN`**, and storage entities connect to their datasource through **`STORED_IN`**. Supported Java ORM and query extraction can add Class → DbTable `MAPS_TO` and Function → DbTable `READS`/`WRITES` edges. Ingesting a live schema alone does not infer all code-to-storage relationships. See the [datasource guide](../guides/datasource-indexing.md).

## Query examples

```cypher
MATCH (caller:Function)-[:CALLS]->(callee:Function)
WHERE callee.name = 'calculate_total'
RETURN caller.name, caller.path, caller.line_number
LIMIT 20
```

```cypher
MATCH (f:Function)
WHERE f.cyclomatic_complexity > 10
RETURN f.name, f.path, f.cyclomatic_complexity
ORDER BY f.cyclomatic_complexity DESC
LIMIT 20
```

```mermaid
flowchart TD
    file["File"] -->|CONTAINS| fn["Function"]
    file -->|IMPORTS| mod["Module"]
    fn -->|CALLS| callee["Function"]
    fn -->|READS| table["DbTable"]
    table -->|HAS_COLUMN| col["DbColumn"]
```

The storage relationship in this example requires a supported datasource mapping. It is not emitted for every function.

For implementation details, see the [semantic contract](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/src/codegraphcontext/tools/indexing/schema_contract.py), [embedded schema](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/src/codegraphcontext/core/embedded_schema.py), and [persistence writers](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/src/codegraphcontext/tools/indexing/persistence/writer.py). Backend query dialects and property support vary; see [operating notes](../reference/mcp-operating-notes.md).
