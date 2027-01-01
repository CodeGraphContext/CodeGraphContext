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
| `MAPS_TO` | Class → DbTable; generated Class/Interface → Struct | A Java entity and its table; a model Wails generates for the frontend and the Go struct it mirrors |

`IMPORTS` is primarily **File → Module**, not a general File → File dependency graph. Import edges are keyed by `line_number` and `imported_name` and can store `alias`, `full_import_name`, and `lang`. A recursive `(:File)-[:IMPORTS*]->(:File)` query therefore does not describe the normal import model.

## Go calls

CGC derives the type of the operand of a Go call from the indexed source, without running the Go toolchain. A `CALLS` edge goes to the function or method that type selects: promoted methods of embedded structs, methods of generic types with inferred type arguments, every function, closure or method value that a variable is assigned, and functions passed for a parameter that the callee calls. There is no edge where the source does not tell one target:

- a method of an interface that is not declared in the index, `error` or `io.Closer`, or that embeds one CGC does not know;
- a function or method of a package that is not indexed, the standard library included, and a method promoted from deeper than an embedded type of such a package, which may declare it;
- a function value kept in a field, a map, or a channel, or returned by another function.

### Interfaces

A call of a method of an interface runs the method of whatever type the value has at run time. For an interface declared in the index, CGC finds the types that implement it, with the methods they get from embedded types and with generic types, by the rule of the Go specification: every method, with an identical signature. Which of these types count depends on whether a program of the index, a `main` package, has the call. If so, those do that share a program or a test with it. A library may also meet each type of its module, and those of other modules that import the package of the interface; that an example or a test passes one of them does not tell what other users pass. These edges have `resolution_method: go_interface`:

| Implementations in the index | Edge |
| --- | --- |
| One | `CALLS`, `confidence_label: INFERRED` |
| Several, of which the programs with the call link only one | `CALLS` to this one, `HEURISTIC_CALLS` to the others: fakes that tests share, for example |
| Two to 50 otherwise | A `HEURISTIC_CALLS` edge to each, `confidence_label: AMBIGUOUS`: any of them may run |
| More than 50 | None |

The implementations are those of the index: a type of a package that is not indexed can still be the one that runs. Types declared in tests count only for calls in tests of the same directory. The resolver also tries project tags used by the implementation's package when the caller, interface, type, and methods can share a build. These extra edges are heuristic. If a receiver already implements the interface in the caller's default build, its tagged replacements are left out. In a generic function, a type parameter stands for any type that fits. With an argument from a package that is not indexed, `Repo[uuid.UUID]`, or another signature that cannot be told, there are only `HEURISTIC_CALLS` edges. A type that embeds one CGC does not know, `struct{ *sql.DB }`, may get methods from there: if it has the called method and may have the rest from there, it gets a `HEURISTIC_CALLS` edge, and so does then every other implementation. If the called method itself comes from there, the graph does not know that the type may run; that was so for 8 of 3752 calls with one implementation in seven large projects.

An `IMPLEMENTS` edge leads from a struct to each interface that it is known to implement by the same rule, in any file or package of the module and in other modules that share a package with that of the interface or import it. If the interface embeds one CGC does not know, the structs of its package that have all the other methods get an edge with `confidence_label: AMBIGUOUS`. A type that is no struct, `type ids []int`, has no node and so no edge.

To see only the calls whose target the source tells, leave these edges out:

```cypher
MATCH (caller:Function)-[r:CALLS]->(callee:Function {name: 'Save'})
WHERE coalesce(r.resolution_method, '') <> 'go_interface'
RETURN caller.path, caller.name, r.line_number
```

### Platforms

Where files for several platforms declare the same name, the caller's own `//go:build` constraint and file name choose the declaration; a caller without them is read as `linux/amd64`, one for several platforms as the most common of them. As for the Go command, `android` includes `linux`, `ios` includes `darwin`, and `illumos` includes `solaris`.

The built-in TinyGo profiles cover Pico, Pico 2, and their RP2040 and RP2350 chips. Each profile supplies the corresponding Cortex-M and compiler tags and can be combined with project-defined tags. A file that imports `machine` also uses TinyGo tags unless the import resolves to another package supplied by the project.

### cgo

In a file with `import "C"`, a call of `C.name` leads to the C function, or the C++ function declared `extern "C"`, that the Go command would compile into the package: from the comment above the import, from the C and C++ files of the package directory, or from files they include. In the other direction, C code that calls a Go function marked `//export` leads to that function, and a C function that calls a parameter leads to the functions Go passes for it, as in `C.each(n, C.visit(C.goVisit))`. Of several definitions under `#if`, the one compiled with the `#cgo` flags and the build constraint of the caller is chosen. C++ member calls and `new` follow the declared type of the operand, and the body of a test macro such as `TEST_F(Fixture, name)` is read as a method of the fixture. Overloads the caller does not see are no candidates, and `C.name` means the one that `extern "C"` declares. There is no edge where the arguments do not decide between overloads, or where a function is defined in several directories that are equally near to the caller. A macro before the name of a class or before a function, `class ENGINE_API Engine`, is passed over. A function defined for several platforms is chosen for that of the caller by the names of the files, `proc-win32.cc`, and by `#if`, for Linux where nothing tells; a file with a fake for tests or the input of a generator gives way to the real one. Of a `const` and another method with the same parameters the first is taken.

A macro whose code calls a Go function, and does not only declare it, gives an edge from its file, at the line of that call. Apart from this there is no edge for a call that a macro expands to, none through a function pointer that C code stores and calls later, and none to a library that is only linked.

## Wails and Go RPC

Two passes add ordinary `CALLS` edges where a call crosses a language or process boundary by name. Their `resolution_method` property says which rule produced the edge. The [guide to Wails, Go RPC, and cgo](../guides/wails-rpc-cgo.md) shows them with examples and queries.

### Wails v2 and v3

| `resolution_method` | Call site | Target |
|---|---|---|
| `wails_binding` | `window['go'][package][Type][Method](...)` in generated Wails v2 bindings, or `window.go.package.Type.Method(...)` in code written by hand, also as `(window as any).go...` or through a constant, `const app = window.go.main.App`. The markup of a component counts too, `@click="app.Load()"`, with the names of `<script setup>` in Vue or of the script in Svelte. A `window` that the file declares or imports itself, a mock for example, is not meant | The bound Go method |
| `wails_binding` | `$Call.ByID(number, ...)` in generated Wails v3 bindings, or `Call.ByName("import/path.Type.Method", ...)` in code written by hand, also with a name made of constants: `SERVICE + "Login"` | The method of the bound service |

Wails also writes `wailsjs/go/models.ts`, with a class (or an interface) for every struct the bound methods exchange. Each one has a `MAPS_TO` edge to its Go struct, matched by the name of the Go package and of the type, with the `prefix` and `suffix` of `wails.json` taken into account. A model of a type outside the index, such as `time.Time`, has none. Bindings and models are matched with the packages in the directory of `wails.json`, then with those they import, directly or not. Wails v3 writes them into a directory named by the import path of the Go package, so the package is known; the number has to be the hash of the method's full name, or the one in its `//wails:id` comment. Of several modules with one path, the closest to the bindings is meant. A method or a struct that files for several platforms declare has an edge to each of them:

```cypher
MATCH (model:Class)-[:MAPS_TO]->(struct:Struct)
RETURN model.name, struct.path, struct.line_number
LIMIT 20
```

### Go RPC

| `resolution_method` | Call site | Target |
|---|---|---|
| `rpc_wire_match` | A `"Type.Method"` string that Go code passes to an RPC client, where every field of the request and reply types has a field of a compatible type on the server | The method of the service registered with `Register`, `RegisterService`, or `RegisterName` |
| `rpc_name` | The same, where the types cannot be read (behind a wrapper that sends something of its own, for example), where it depends on the codec whether they fit (`int` and `uint`, `[]byte` and `string`, a type with its own marshaler), or where the client has fields the server does not | The same |

The Go RPC pass covers `net/rpc` and API-compatible frameworks: `func (t *T) Method(args A, reply *R, ...) error`. Both sides have to be Go: a call from a JavaScript or TypeScript client is not linked. The name of the service and of the method may be constants, also of the function around the call. The registration may stand in a function that is given the service or several, `services ...any`, or in a loop over a slice or a map that is written out, and the service may be built by a function literal that returns `any`. Of several services with one name, the one whose fields fit best is taken, then the one registered closest to the call in the directory tree. It adds no edge when a field has incompatible types on the two sides, when a tie between services is left, or when a string merely mentions a method, for example in a log message. A service registered in a `_test.go` file serves only the tests of that directory.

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
