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

test("one question per resolved dependency and no alarm for an extracted local helper", () => {
  const edge = {from:target, to:fn("lookup"), line:2, inferred:false};
  const opts = {before:"result = url", after:"result = lookup(url)",paths:[direct]};
  const items = review({...opts,addedEdges:[edge]});
  assert.deepEqual(items.map(f => f.kind),["question"]);
  assert.ok(items.every(f => f.path === direct && f.snippet === opts.after && f.line === 2));
  assert.match(items[0].title,/lookup/);
  assert.match(items[0].detail,/client/);
  const extracted = fn("helper",{file:target.file,status:"added"});
  assert.deepEqual(review({...opts,addedEdges:[{...edge,to:extracted}]}),[]);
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

function replaceBlock(file, oldLines, newLines, context = [], {stale=false, testLine} = {}) {
  const end = newLines.length + context.length;
  const endpoint = fn("format", {file,status:"modified",end});
  const upstream = fn("public", {file:"src/entry", end:1});
  const helper = fn("internal", {file,line:end+1, end:end+2});
  const lines = ["@@ -1," + oldLines.length + " +1," + newLines.length + " @@",
    ...oldLines.map(l=>"-"+l), ...newLines.map(l=>"+"+l)];
  const sources = {
    head:[{path:file,content:[...newLines,...context].join("\n")}],
    base:[{path:file,content:stale ? "missing" : oldLines.join("\n")}],
  };
  const nodes = [{file,gitDiff:lines.join("\n")}];
  if (testLine) nodes.push({file:spec.file,gitDiff:"@@ -1 +1 @@\n+"+testLine});
  return buildFindings({nodes},
    {paths:[path(helper,endpoint), path(upstream,helper,endpoint)], changed:testLine ? [endpoint,spec] : [endpoint]},sources);
}

test("numeric object conversions use the actual field and keep zero distinct from override precedence", () => {
  const lines = [
    "if (slot === 'delay' && typeof previous[slot] === 'number') {",
    "  previous = {...previous, [slot]: {seconds: previous[slot]}};",
  ];
  const items = replaceBlock("options.ts",["if (slot) {"],lines);
  assert.deepEqual(items.map(i=>i.kind),["test","question"]);
  assert.match(items[0].detail,/delay: 0/);
  assert.match(items[0].detail,/delay.seconds/);
  assert.equal(items[0].path.edges[0].from.name,"public");
  assert.match(items[1].detail,/replace an inherited/);
  assert.equal(items[1].line,1);
  assert.equal(items[1].before,undefined);
  const mismatched = [lines[0],lines[1].replace("previous[slot]","previous[other]")];
  assert.deepEqual(replaceBlock("options.ts",["old"],mismatched),[]);
  assert.deepEqual(replaceBlock("options.go",["old"],lines),[]);
  assert.deepEqual(replaceBlock("options.ts",["old"],lines,[],{testLine:"check({delay: 0});"}).map(f=>f.kind),["question"]);
});

test("Go switch evidence distinguishes pointer and value and checks the receiver", () => {
  const old = ["if _, ok := node.(*Item); ok {"];
  const next = ["switch node.(type) {", "case *Item, Item:"];
  const items = replaceBlock("store.go",old,next);
  assert.equal(items.length,1);
  assert.equal(items[0].line,2);
  assert.match(items[0].title,/Item passed by value/);
  assert.doesNotMatch(items[0].detail,/GET|HEAD|Status/);
  const status = replaceBlock("store.go",old,next,["w.WriteHeader(http.StatusBadRequest)"]);
  assert.match(status[0].detail,/http.StatusBadRequest/);
  for (const wrong of [["if _, ok := fork.(*Item); ok {"],["if _, ok := node.(*Other); ok {"]]) {
    assert.deepEqual(replaceBlock("store.go",wrong,next),[]);
  }
  assert.deepEqual(replaceBlock("store.go",old,next,[],{stale:true}),[]);
  assert.deepEqual(replaceBlock("store.go",["if _, ok := node.(*Item); !ok {"],next),[]);
});

test("Python None changes distinguish empty values and surface nearby fallback controls", () => {
  const old = ["if name is None:", "  if self.enabled:"];
  const next = ["if not name and (", " self.enabled", " and ctx.prefix is not None", "):", ' name = f"{ctx.prefix}_{self.key}"'];
  const item = replaceBlock("format.py",old,next)[0];
  assert.match(item.title,/empty name/);
  assert.match(item.detail,/prefix.*enabled/);
  assert.equal(item.before,undefined);
  assert.deepEqual(replaceBlock("format.py",old,next,[],{stale:true}),[]);
  assert.deepEqual(replaceBlock("format.py",old,["if not name_extra:", " pass"]),[]);
  const opposite = review({before:"if self.on and self.units is not None:",after:"if self.on and self.units:"});
  assert.match(opposite[0].detail,/skips/);
});

test("Python address parsing distinguishes eager port validation from a hostname fallback", () => {
  const prev = ['host, _, port = value.partition(":")'];
  const next = ['parsed = urlsplit(value)', 'host = parsed.hostname', 'p = parsed.port'];
  const issue = replaceBlock("host.py",prev,next,["if port:"])[0];
  assert.match(issue.title,/override/);
  assert.equal(issue.line,3);
  assert.equal(issue.snippet,"p = parsed.port");
  assert.doesNotMatch(replaceBlock("host.py",prev,next)[0].detail,/precedence/);
  const fallback = replaceBlock("host.py",prev,['urlparse(value).hostname or "example.org"']);
  assert.match(fallback[0].title,/example.org/);
  assert.deepEqual(replaceBlock("host.py",prev,next,[],{stale:true}),[]);
  assert.deepEqual(replaceBlock("host.py",prev,[...next.slice(0,2),"p = other.port"]),[]);
});

test("an edited test without a resolved path does not produce a generic missing test warning", () => {
  const items = review({before:"return left",after:"return right",paths:[direct],changed:[target,spec]});
  assert.deepEqual(items.map(i=>i.kind),["question"]);
  assert.match(items[0].detail,/client/);
});

test("guide questions require a real edit and a continuous path to that exact function",()=>{
  const file="routes.js";
  const handler=fn("route",{file,line:1,end:1,status:"modified",revision:"head"});
  const testCase=fn("test binding",{file:"test/route.js",isTest:true,status:"added",revision:"head"});
  const after="install(opts.handler.bind(this))", before="install(opts.handler)";
  const data={nodes:[{type:"File",file,gitDiff:"@@ -1 +1 @@\n-"+before+"\n+"+after}]};
  const sources={head:[{path:file,content:after}],base:[{path:file,content:before}]};
  const build=(paths,line=1)=>buildFindings(data,{paths,changed:[handler,testCase],
    guide:{edits:[{fn:handler,line,question:"Which instance receives the callback?",explanation:"The callback is bound."}]}},sources);
  const chain=path(testCase,handler);
  assert.equal(build([chain])[0].path,chain);
  assert.equal(build([]).length,0);
  assert.equal(build([chain],2).length,0);
});

test("one question for a surviving caller, none for a deleted, inferred, incomplete or replaced dependency",()=>{
  const old = fn("retired",{revision:"base",status:"deleted"});
  const current = fn("invoke",{revision:"base"});
  const removed = fn("oldTest",{revision:"base",status:"deleted",isTest:true});
  const trace = path(current,old);
  const check = (paths,options={}) => review({paths, changed:[old,removed],...options});
  const question = check([path(removed,old),trace]);
  assert.deepEqual(question.map(f=>f.kind),["question"]);
  assert.equal(question[0].path,trace);
  assert.deepEqual(check([path(removed,old),path(current,removed,old)]),[]);
  assert.deepEqual(check([trace],{partial:true}),[]);
  assert.deepEqual(check([{...trace,edges:[{...trace.edges[0],inferred:true}]}]),[]);
  assert.deepEqual(check([trace],{addedEdges:[{from:fn("invoke"),to:fn("replacement"),line:2}]}),[]);
});
