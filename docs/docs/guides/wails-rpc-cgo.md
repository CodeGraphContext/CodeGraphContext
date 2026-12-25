# Wails, Go RPC, and cgo

In a Go project a call often leaves the language or the process, and a search by name stops there: a component calls a generated function, a client passes the name of a method as a string, Go calls C. CGC links both sides, so that callers, call chains, and the impact of a change can be followed across the boundary.

| Feature | From | To | Edge |
| --- | --- | --- | --- |
| [Wails v2](#wails-v2) functions | A function generated in `wailsjs/go` | The bound Go method | `CALLS`, `resolution_method: wails_binding` |
| [Wails v2](#wails-v2) models | A class or an interface in `wailsjs/go/models.ts` | The Go struct | `MAPS_TO` |
| [Go RPC](#go-rpc) | `client.Call("Service.Method", args, &reply)` | The method of the registered service | `CALLS`, `resolution_method: rpc_wire_match` or `rpc_name` |
| [cgo](#cgo), Go to C and C++ | `C.name(...)` | The C function, or the C++ function declared `extern "C"` | `CALLS` |
| [cgo](#cgo), C and C++ to Go | A call in C or C++ code | The Go function with `//export` | `CALLS` |

Nothing has to be configured, and neither the Go toolchain, nor Wails, nor a C compiler is needed. Index the directory that holds both sides:

```bash
cgc index /path/to/project
```

Run the queries below with `cgc query "..."` or with the `execute_cypher_query` MCP tool.

## Wails v2

For a method of a struct in `Bind`, Wails generates a JavaScript function that calls it by name. A component that imports the function is linked to it as to any other, and the function is linked to the Go method:

```ts
// frontend/src/login.ts
import { Login } from '../wailsjs/go/auth/Auth';

export async function submit(user: string, password: string) {
  return await Login(user, password); // → Login in wailsjs/go/auth/Auth.js → (*Auth).Login in auth/auth.go
}
```

Which component leads to which Go method:

```cypher
MATCH (component:Function)-[:CALLS]->(:Function)-[:CALLS {resolution_method: 'wails_binding'}]->(method:Function)
RETURN component.name, component.path, method.name, method.path
```

Which frontend model stands for which Go struct:

```cypher
MATCH (model)-[:MAPS_TO]->(struct:Struct)
RETURN model.name, struct.name, struct.path
```

Keep `wailsjs` in the index: without the generated files there is nothing to link. If they are not committed, run `wails generate module` first, and check that no `.gitignore` or `.cgcignore` rule excludes them. A project of several applications is told apart by their `wails.json` files. Wails v3 has other bindings, which are not linked.

## Go RPC

`net/rpc`, and libraries with the same API, name the method in a string:

```go
// client
err := c.Call("Orders.Get", &GetArgs{ID: id}, &reply) // → (*Orders).Get

// server
func (o *Orders) Get(args *GetArgs, reply *Order) error { ... }

func Start() { rpc.Register(&Orders{}) }
```

The service is found by its registration with `Register`, `RegisterService`, or `RegisterName`, also behind a wrapper function, in a loop over a slice or a map that is written out, or from a variable. A service that is taken from a table of structs, or from a function that returns an interface, is not found. As in `net/rpc`, `rpc.Register(Orders{})` offers only the methods of `Orders` and not those of `*Orders`, and a method needs exactly these two parameters; with a library of the same API it may have more. The fields of the request and of the reply are compared on both sides, also if a wrapper passes them on:

- `rpc_wire_match`: every field of the client's types has a field of a compatible type on the server, which may have more;
- `rpc_name`: only the names agree for certain, because the types cannot be read, their match depends on the codec, or the client has a field the server does not;
- no edge: a field has incompatible types.

```cypher
MATCH (caller:Function)-[r:CALLS]->(method:Function)
WHERE r.resolution_method IN ['rpc_wire_match', 'rpc_name']
RETURN caller.name, caller.path, method.name, method.path, r.resolution_method
```

Client and server both have to be Go and to be in the same graph. gRPC and JSON-RPC clients in other languages are not linked.

## cgo

```go
// #include "engine.h"
import "C"

func Start() { C.engine_start(3) } // → engine_start in engine.cpp

//export onReady
func onReady(code C.int) {}
```

```cpp
// engine.cpp; engine.h declares both functions in extern "C"
void engine_start(int level) {
    Engine *engine = new Engine();
    engine->run(level); // → Engine::run, which calls onReady(level) → onReady in engine.go
}
```

The C code in the comment above `import "C"`, the C and C++ files of the package, and the files they include all take part. `#cgo` flags, `//go:build` constraints, and `#if` choose between several definitions.

The calls from Go to C and C++ files, and back:

```cypher
MATCH (caller:Function)-[:CALLS]->(callee:Function)
WHERE (caller.lang = 'go' AND callee.lang IN ['c', 'cpp'])
   OR (caller.lang IN ['c', 'cpp'] AND callee.lang = 'go')
RETURN caller.name, caller.path, callee.name, callee.path
```

## After an upgrade

A graph that an earlier version built has none of these edges. Build it again with `cgc index . --force`.

## Limits

CGC adds an edge only where the source tells one target. The rules, and the calls that have none, are described in the graph model: [Go calls](../concepts/graph-model.md#go-calls), [cgo](../concepts/graph-model.md#cgo), [Wails v2](../concepts/graph-model.md#wails-v2), and [Go RPC](../concepts/graph-model.md#go-rpc).
