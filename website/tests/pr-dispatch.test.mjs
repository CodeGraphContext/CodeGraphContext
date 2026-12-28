import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const code = await readFile(new URL("../src/lib/pr-dispatch.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(code, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { enrichDispatch } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));

function fn(id, qualifiedName, file, line, end = line, isTest = false) {
  const name = qualifiedName.split(".").pop();
  return { id, name, qualifiedName, file, line_number: line, end_line: end, type: "Function", isTest };
}

function analyze(nodes, content, links = []) {
  const graph = { nodes, links, files:Object.keys(content) };
  enrichDispatch(graph, Object.entries(content).map(([path,content]) => ({path,content})));
  return graph.links.filter(e => e.confidence === "inferred").map(e => [e.source,e.target,e.line_number]);
}

test("follows forwarded methods only on factory exports and scoped registration callbacks", () => {
  const router = "lib/routes.js", server = "app.js", spec = "test/plugin.js";
  const files = {
    [router]: `function build() {
  return {
    attach,
  }
  function attach(config) {
    return store.call(this, config)
  }
  function store(config) {
    save.call(this, config)
    // save.call(this, config)
    unrelated.save.call(this, config)
    function save(config) {}
  }
}`,
    [server]: `function app() {
  const router = build()
  const api = {
    add: function _add(value) {
      return router.attach.call(this, value)
    },
    unrelated: function _unrelated(value) {
      return router.store.call(this, value)
    }
  }
  return api
}
module.exports = app`,
    [spec]: `const App = require('..')
test('works', async () => {
  const instance = App()
  instance.register(async function (child) {
    child.add(1)
  })
})
test('unrelated', async () => {
  const instance = App()
  instance.register(async function (child) {
    other.add(1)
  })
})`
  };
  const nodes = [
    fn(1,"build",router,1,13), fn(2,"build.attach",router,5,7), fn(3,"build.store",router,8,13),
    fn(4,"build.store.save",router,12), fn(5,"app",server,1,12), fn(6,"app._add",server,4,6),
    fn(7,"app._unrelated",server,7,9), fn(8,"works",spec,2,7,true), fn(9,"unrelated",spec,8,13,true),
  ];
  const factory = {source:5,target:1,type:"CALLS",confidence:"resolved",line_number:2};
  assert.deepEqual(analyze(nodes,files,[factory]), [[2,3,6],[3,4,9],[6,2,5],[8,6,5]]);
  const nested = [...nodes,fn(10,"outer suite",spec,1,13,true)];
  assert.deepEqual(analyze(nested,files,[factory]), [[2,3,6],[3,4,9],[6,2,5],[8,6,5]]);
  assert.deepEqual(analyze(nodes,files), [[2,3,6],[3,4,9]]);
});

test("links inherited Java template methods to the concrete override while skipping ambiguous receivers", () => {
  const files = {
    "Base.java": `abstract class Base {
  abstract int consume(Input x);
  final int run(Input value) {
    return consume(value);
  }
}`,
    "Thing.java": `class Thing extends Base {
  @Override int consume(Input value) { return 12; }
}`,
    "Tests.java": `class Tests {
  @Test public void check() {
    Base instance = new Thing();
    Input data = new Input();
    instance.run(data);
  }
}`,
  };
  const nodes = [
    fn(1,"Base.consume","Base.java",2), fn(2,"Base.run","Base.java",3,5),
    fn(3,"Thing.consume","Thing.java",2), fn(4,"Tests.check","Tests.java",2,6,true)
  ];
  assert.deepEqual(analyze(nodes, files), [[4,2,5],[2,3,4]]);
  assert.deepEqual(analyze(nodes, files, [{source:1,target:2,type:"CALLS"}]), []);
  const shadowed = { ...files, "Tests.java":files["Tests.java"].replace("instance.run", "instance = other; instance.run") };
  assert.deepEqual(analyze(nodes, shadowed), []);
  files["Other.java"] = files["Thing.java"].replace("class Thing", "class Other");
  files["More.java"] = files["Tests.java"].replace("new Thing", "new Other").replace("class Tests", "class More");
  assert.deepEqual(analyze([...nodes,fn(5,"Other.consume","Other.java",2),fn(6,"More.check","More.java",2,6,true)], files), []);
});

test("tracks dictionary-backed C# theories by typed receiver, provider and generic arity", () => {
  const source = "Repository.cs", spec = "tests/Spec.cs";
  const files = {
    [source]: `public class Repository<T> {
  public static T Open() => new T();
  public void Fetch(string name) {}
  public void Fetch<TValue>(string name) {}
}`,
    [spec]: `class Spec {
  class Local : Repository<Local> {}
  static readonly Dictionary<string, Func<Local, string, Task>> actions = new() {
    ["typed"] = (db, name) => db.Fetch<int>(name),
    ["untyped"] = (db, name) => db.Fetch(name),
    ["other"] = (db, name) => other.Fetch(name),
  };
  public static Data Rows() {
    foreach (var key in actions.Keys) data.Add(key);
    return data;
  }
  [MemberData(nameof(Rows))]
  public void Works(string key) {
    var db = Local.Open();
    Run(() => actions[key](db, "name"));
  }
}`
  };
  const fixture = () => [
    ...["Open","Fetch","Fetch"].map((name,i) => ({
      ...fn(i+1,"Repository."+name,source,i+2),
      signature:{name:"Repository."+name, genericArity:i===2?1:0,parameters:["string"],required:1},
    })),
    fn(4,"Spec.Rows",spec,8,11),fn(5,"Spec.Works",spec,12,16,true)
  ];
  const nodes = fixture();
  assert.deepEqual(analyze(nodes, files), [[6,3,4],[5,6,15],[7,2,5],[5,7,15]]);
  assert.equal(nodes[5].name,'actions["typed"]');
  assert.deepEqual(analyze(fixture(), {...files,[spec]:files[spec].replace("actions.Keys","other.Keys")}), []);
});

test("multiple conditional .call sites point to the caller rather than an arbitrary branch", () => {
  const files = {
    "index.js": `function route() {
  if (prefix) {
    add.call(this, prefix)
  } else {
    add.call(this, root)
  }
  function add(path) {}
}`,
  };
  const nodes = [fn(1,"route","index.js",1,8),fn(2,"route.add","index.js",7)];
  assert.deepEqual(analyze(nodes, files), [[1,2,undefined]]);
});
