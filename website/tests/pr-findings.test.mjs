import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/pr-findings.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { buildFindings } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));
const fn = (id, overrides) => ({
  id, name: id, file: id + ".py", line: 1, end: 2, status: "unchanged", revision: "head", isTest: false, ...overrides,
});
const target = fn("choose", { status: "modified" });
const caller = fn("client");
const spec = fn("test_ok", { isTest: true, status: "added", end: 3 });
function path(...nodes) {
  return {
    revision: nodes[0].revision,
    edges: nodes.slice(1).map((to, i) => ({ from: nodes[i], to, line: 2, inferred: nodes[i].isTest })),
  };
}
const direct = path(caller, target);
const viaTest = path(spec, caller, target);
const oldCode = "pool.connection_from_url(url)";
const newCode = "pool.connection_from_url(url.lower())";
function review({ before = oldCode, after = newCode, paths = [viaTest, direct], addedEdges = [], partial = false,
  patch, changed = [target], testBody = "res = client()\nassert res.status_code == 200" } = {}) {
  const file = target.file;
  const data = {nodes: [{
    type: "File", file, gitDiff: patch ?? "@@ -1,2 +1,2 @@\n def choose(url):\n-" + before + "\n+" + after,
  }]};
  const sources = {
    head: [{ path: file, content: "def choose(url):\n" + after }, { path: spec.file, content: "def test_ok():\n" + testBody }],
    base: [{ path: file, content: "def choose(url):\n" + before }],
  };
  return buildFindings(data, { paths, changed, partial, addedEdges }, sources);
}

test("every review item retains an actual call path and exact target evidence", () => {
  const items = review();
  assert.deepEqual(items.map(f => f.kind), ["regression", "test", "question"]);
  assert.equal(items[0].path, direct);
  assert.equal(items[1].path, viaTest);
  assert.ok(items[1].path.edges[0].inferred);
  assert.match(items[1].detail, /HTTP 200/);
  assert.match(items[1].detail, /User\?key=AbC/);
  for (const item of items) {
    assert.equal(item.before, oldCode);
    assert.equal(item.snippet, newCode);
    assert.equal(item.line, 2);
    assert.equal(item.path.edges.at(-1).to.id, target.id);
  }
  assert.doesNotMatch(review({testBody:"assert res.path == '/Home'"})[1].detail, /HTTP 200/);
});

test("discard absent, disconnected, mixed revision and mismatched paths", () => {
  const disconnected = {revision:"head", edges:[viaTest.edges[0],path(fn("wrong"),target).edges[0]]};
  for (const paths of [[],[path(caller)],[disconnected],[path(caller,fn("other"))],[path(fn("x",{revision:"base"}),target)]]) {
    assert.deepEqual(review({paths}), []);
  }
});

test("edits outside the function, comments, stale patches and unverified preimages never trigger URL findings", () => {
  assert.deepEqual(review({changed:[{ ...target, end:1 }]}), []);
  assert.deepEqual(review({after:"# " + newCode}), []);
  assert.deepEqual(review({patch:"@@ -2 +2 @@\n-" + oldCode + "\n+stale"}), []);
  assert.deepEqual(review({patch:"@@ -2 +2 @@\n-other\n+" + newCode}), []);
  assert.deepEqual(review({after:"scheme = parse(url.lower()).scheme"}), []);
});

test("a new indexed inner function takes ownership over an outer function", () => {
  const inner = fn("inner", { file:target.file, status:"modified", line:2, end:2 });
  assert.deepEqual(review({changed:[target,inner]}), []);
});

test("IDs track evidence, not sort order, and redundant paths are collapsed", () => {
  const ids = options => review(options).map(f => f.id);
  assert.deepEqual(ids({paths:[viaTest,direct,direct]}), ids({paths:[direct,viaTest]}));
  assert.notEqual(ids({paths:[path(fn("other"),target)]})[0], ids({})[0]);
  assert.notEqual(ids({before:"fetch(uri)",after:"fetch(uri.toLowerCase())"})[0],ids({})[0]);
  assert.equal(new Set(ids({})).size, 3);
});

test("detects exact threshold edits, URL delimiters, exceptional exits and prefix comparisons", () => {
  const threshold = review({before:"if count > max:",after:"if count >= max:"});
  assert.equal(threshold.length, 3);
  assert.match(threshold[0].title, /Equality/);
  const separator = review({after:'if (part === "/" || part === "?") {'});
  assert.match(separator[1].detail, /#part/);
  const exits = review({after:"raise ValueError()",paths:[direct]});
  assert.match(exits[0].title, /exception/);
  const prefix = review({before:'if url.startswith(prefix):',after:'if url.lower().startswith(prefix):'});
  assert.equal(prefix.length,1);
  assert.match(prefix[0].title, /prefix/);
});

test("incomplete indexing never causes a missing test prompt", () => {
  const params = {before:"return a",after:"return b",paths:[direct]};
  const items = review(params);
  assert.match(items.find(i => i.kind === "test").detail, /no static test path/);
  for (const options of [{partial:true},{paths:[viaTest,direct]}]) {
    assert.deepEqual(review({...params,...options}).map(f => f.kind), ["question"]);
  }
});

test("removed definitions use only base call paths and never cite head snippets", () => {
  const deleted = fn("old", {revision:"base", status:"deleted"});
  const oldPath = path(fn("call",{revision:"base"}),deleted);
  const items = review({changed:[deleted],paths:[oldPath]});
  assert.ok(items.length);
  assert.ok(items.every(f => f.path === oldPath && f.line === deleted.line && !f.snippet));
});

test("a resolved dependency at the edited call site is linked to an existing caller", () => {
  const edge = {from:target, to:fn("lookup"), line:2, inferred:false};
  const opts = {before:"result = url", after:"result = lookup(url)",paths:[direct]};
  const items = review({...opts,addedEdges:[edge]});
  assert.deepEqual(items.map(f => f.kind),["regression","test","question"]);
  assert.ok(items.every(f => f.path === direct && f.snippet === opts.after && f.line === 2));
  assert.match(items[2].title,/lookup/);
  for (const update of [{line:1},{inferred:true},{to:spec},{from:spec},{to:target},{to:fn("old",{revision:"base"})}]) {
    assert.deepEqual(review({...opts,addedEdges:[{...edge,...update}]}),[]);
  }
  assert.deepEqual(review({...opts,addedEdges:[edge],paths:[viaTest]}),[]);
  assert.ok(!review({addedEdges:[edge]}).some(f => f.id.startsWith("dependency")));
});

test("a single new required Python argument needs a resolved unchanged direct caller", () => {
  const check = (args, paths = [direct]) => {
    const before = "def choose(url):", after = "def choose(" + args + "):";
    const file = target.file;
    return buildFindings({nodes:[{file,gitDiff:"@@ -1 +1 @@\n-" + before + "\n+" + after}]},
      {paths,changed:[target]}, {head:[{path:file,content:after}],base:[{path:file,content:before}]});
  };
  assert.match(check("url, mode")[0].detail,/requires mode/);
  for (const args of ["url, mode=None","url, *args","mode, url","url, mode: str","url, mode, extra"]) {
    assert.deepEqual(check(args),[]);
  }
  assert.deepEqual(check("url, mode",[viaTest]),[]);
  assert.deepEqual(check("url, mode",[path(fn("c",{status:"modified"}),target)]),[]);
  assert.deepEqual(check("url, mode",[{...direct,edges:[{...direct.edges[0],inferred:true}]}]),[]);
});
