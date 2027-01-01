import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const code = await readFile(new URL("../src/lib/pr-test-map.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(code, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { buildTestMap } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));

function fn(name, options = {}) {
  return { name, id: name, file: name + ".py", line: 1, end: 10, revision: "head", isTest: false, status: "modified", ...options };
}
const handler = fn("execute");
const edited = fn("test_execute", { isTest: true, status: "added" });
const old = fn("test_existing", { isTest: true, status: "unchanged" });
const deleted = fn("test_deleted", { isTest: true, status: "deleted", revision: "base" });
const path = (from, to, inferred = false) => ({ edges: [{ from, to, line: 1, inferred }], revision: from.revision });

function sample(changes, paths = [], modify = () => {}) {
  const data = { nodes: [] };
  const sources = { head: [], base: [] };
  for (const [symbol, rows] of changes) {
    const content = rows.join("\n");
    sources.head.push({ path: symbol.file, content });
    data.nodes.push({ type: "File", file: symbol.file, gitDiff: "@@ -0,0 +1," + rows.length + " @@\n+" + rows.join("\n+") });
  }
  modify(data, sources);
  const report = { paths, changed: changes.map(([symbol]) => symbol) };
  return buildTestMap(data, report, sources);
}

test("an edited test has one representative path, with unchanged and deleted tests reported separately", () => {
  const direct = path(edited, handler);
  const other = fn("other");
  const paths = [path(edited, other, true), direct, path(old,handler), path(old,other), path(deleted,handler)];
  const result = sample([[handler,["if item:"]], [other,[]], [edited,["run()", "assert result == 7"]], [deleted,[]]], paths);
  assert.deepEqual(result.unchanged, [old]);
  assert.deepEqual(result.removed, [deleted]);
  assert.equal(result.edited.length, 1);
  const row = result.edited[0];
  assert.equal(row.kind, "path");
  assert.equal(row.path, direct);
  assert.equal(row.target,handler);
  assert.equal(row.testLine,2);
  assert.equal(row.assertion, "assert result == 7");
  assert.doesNotMatch(row.reason,/inferred/);
});

test("keep inferred paths labeled and valid when the patch is missing", () => {
  const inferred = path(edited,handler,true);
  const missing = buildTestMap({nodes:[]}, {changed:[edited,handler],paths:[inferred]}, {head:[],base:[]});
  assert.equal(missing.edited[0].kind, "path");
  assert.match(missing.edited[0].reason,/inferred/);
  assert.equal(missing.edited[0].assertion,undefined);
  assert.equal(missing.edited[0].targetLine,1);
  assert.deepEqual(sample([[handler,[]]],[path(old,handler)]).unchanged,[old]);
});

test("a base-only, disconnected, mixed or empty path cannot connect today's edited test", () => {
  const base = {...handler,revision:"base"};
  const paths = [
    path({...old,revision:"base"},base), path({...edited,revision:"base"},base), path(edited,base),
    { revision:"head",edges:[] },
    { revision:"head",edges:[...path(edited,fn("first")).edges,...path(fn("other"),handler).edges] },
  ];
  const result = sample([[edited,[]],[handler,[]]],paths);
  assert.deepEqual(result.unchanged,[]);
  assert.equal(result.edited[0].kind,"unresolved");
  assert.equal(result.edited[0].path,undefined);
});

test("runner tests can match distinct changed branches by specific identifiers while retaining their own assertions", () => {
  const help = fn("help"), error = fn("error");
  const helpTest = fn("help_test", {isTest:true}), errorTest = fn("error_test", {isTest:true});
  const result = sample([
    [help, ["if not flagname:", "    option = ctx.auto_option_prefix"]],
    [error, ["if self.show_flag and self.flagname:"]],
    [helpTest, ["option = Option(flagname=flagname, show_flag=True)", "runner.invoke(cli, auto_option_prefix=prefix)", "assert expected in result.output"]],
    [errorTest, ["option = Option(flagname=flagname, show_flag=True)", "assert result.exit_code == 2", "assert 'Missing option' in result.output"]],
  ]);
  const [a,b] = result.edited;
  assert.deepEqual(result.edited.map(m => m.kind),["related","related"]);
  assert.equal(a.target, help);
  assert.equal(a.targetLine, 2);
  assert.match(a.reason,/auto_option_prefix/);
  assert.equal(b.target,error);
  assert.equal(b.testLine,3);
  assert.match(b.assertion,/Missing option/);
  assert.equal(b.path,undefined);
});

test("key-based evidence requires a corresponding field and a named test with an assertion", () => {
  const testCase = fn("throttle extension respects the limit", {isTest:true,file:"tests/suite.ts"});
  const prod = [handler,["if (name === 'throttle' && enabled) {"]];
  const rows = ["const client = init({throttle: 3});","t.is(counter, 4);"];
  const result = sample([prod,[testCase,rows]]);
  const row = result.edited[0];
  assert.equal(row.kind,"related");
  assert.match(row.reason,/throttle/);
  assert.equal(row.assertion,rows[1]);
  assert.equal(row.path,undefined);
  for (const weak of [
    [testCase,["// configure throttle: 3","t.is(counter, 4);"]],
    [testCase,["/*","throttle: 3","*/","t.is(counter, 4);"]],
    [testCase,["log('throttle: 3')","t.is(counter, 4);"]],
    [testCase,["access(throttle)","t.is(counter, 4);"]],
    [testCase,[rows[0]]],
    [edited,rows],
  ]) assert.equal(sample([prod,weak]).edited[0].kind,"unresolved");
});

test("a helper in a test file and stale, deleted or ambiguous tokens cannot supply evidence", () => {
  const rows = ["foo(markerValue, overridePreference)"];
  const pair = [[handler,rows],[edited,[...rows,"assert x == 5"]]];
  const one = (...args) => sample(...args).edited[0].kind;
  assert.equal(one(pair),"related");
  assert.equal(one([...pair,[fn("ambiguous"),rows]]),"unresolved");
  assert.equal(one([[{...handler,file:"tests/helper.py"},rows],pair[1]]),"unresolved");
  assert.equal(one(pair,[],data => { data.nodes[0].gitDiff = "@@ -1 +1 @@\n-" + rows[0] + "\n+noop()"; }),"unresolved");
  assert.equal(one(pair,[],(_,sources) => { sources.head[0].content = "noop()"; }),"unresolved");
  assert.equal(one(pair,[],(_,sources) => { sources.head[1].content = "noop()\nassert x == 5"; }),"unresolved");
  assert.equal(one([[handler,["return result.value"]],[edited,["assert result.value == 5"]]]),"unresolved");
});

test("a shared option key selects the reachable guard over a closer wrapper without inventing an edge", () => {
  const testCase = fn("throttle extension respects the limit", {isTest:true,file:"tests/suite.ts"});
  const helper = fn("combineInternal");
  const wrapper = path(testCase, handler);
  const guard = { revision:"head", edges:[...wrapper.edges,...path(handler,helper,true).edges] };
  const changes = [
    [handler, ["return combineInternal(true, data)"]],
    [helper, ["// Expand root properties once", "if (name === 'throttle') {"]],
    [testCase, ["const client = init({throttle: 3});","t.is(counter, 4);"]],
  ];
  const [row] = sample(changes,[wrapper,guard]).edited;
  assert.equal(row.kind,"path");
  assert.equal(row.target,helper);
  assert.equal(row.targetLine,2);
  assert.equal(row.path,guard);
  assert.match(row.reason,/inferred/);
  const [withoutGuard] = sample(changes,[wrapper]).edited;
  assert.equal(withoutGuard.target,handler);
  assert.equal(withoutGuard.path,wrapper);
  assert.equal(withoutGuard.targetLine,1);
});

test("a linked test opens on the first executable edit after a function header and comments", () => {
  const changes = [
    [handler, ["export const action = () => {", "// Updated policy", "", "/* attention", "special cases", "*/", "return 7;"]],
    [edited, ["assert call() == 7"]],
  ];
  const [row] = sample(changes,[path(edited,handler)]).edited;
  assert.equal(row.targetLine,7);
});

test("a removed Rust trait override can have a related assertion, never a head call path",()=>{
  const file="buffer.rs";
  const removed=fn("<Buffer as A>::hint",{file,revision:"base",status:"deleted"});
  const retained=fn("<Buffer as B>::hint",{file,status:"unchanged"});
  const testCase=fn("test_hints",{file,isTest:true,status:"added"});
  function check(other){
    const rows=["let x = Buffer::new();","assert_eq!(A::hint(&x), None);",
      "let actual = B::hint(&"+other+");","assert_eq!(actual.lower(), 5);"];
    const gitDiff="@@ -0,0 +1,4 @@\n+"+rows.join("\n+");
    return buildTestMap({nodes:[{type:"File",file,gitDiff}]},
      {changed:[removed,testCase],paths:[],traitChanges:[{removed,retained,removedTrait:"A",retainedTrait:"B",method:"hint"}]},
      {head:[{path:file,content:rows.join("\n")}],base:[]}).edited[0];
  }
  assert.equal(check("x").kind,"related");
  assert.equal(check("x").target.revision,"base");
  assert.equal(check("x").path,undefined);
  assert.equal(check("other").kind,"unresolved");
});

test("verified paths must terminate in production even when the caller is an edited test",()=>{
  const helper=fn("Run", {file:"tests/Helpers.cs",testSupport:true});
  const target=fn("RunQuery", {file:"database.cs"});
  const theory=fn("DefaultTimeout",{file:"tests/Theory.cs",isTest:true});
  const helperOnly=path(theory,helper);
  const testBody=["Assert.Equal(21, result.Timeout);"];
  const changes=[[helper,["Run();"]],[theory,testBody],[target,["return DB.Query();"]]];
  assert.equal(sample(changes,[helperOnly]).edited[0].kind,"unresolved");
  const through={revision:"head",edges:[...helperOnly.edges,...path(helper,target).edges]};
  const item=sample(changes,[helperOnly,through]).edited[0];
  assert.equal(item.path,through);
  assert.equal(item.assertion,testBody[0]);
});

test("C++ macro assertions show complete multiline expectations",()=>{
  const check=fn("group.overflow",{file:"test/numbers.cc",isTest:true});
  const lines=['EXPECT_THROW_MSG(parse(input),','  invalid_input, "overflow");'];
  const row=sample([[check,lines]]).edited[0];
  assert.equal(row.assertion,lines.map(s=>s.trim()).join("\n"));
  assert.equal(row.testLine,1);
});

test("flag comparisons keep the path while exposing a different argument",()=>{
  const target=fn("Settings.set",{file:"Settings.java"});
  const check=fn("testBg",{isTest:true,file:"SettingsTest.java"});
  const build=arg=>sample([[target,["if ((option & (Read | Write)) != 0) validate();"]],
    [check,["s.set(Settings."+arg+");","assertTrue(s.valid());"]]],[path(check,target)]);
  assert.equal(build("Read").focus[0].different,false);
  assert.equal(build("Admin").focus[0].different,true);
  assert.equal(build("Admin").edited[0].kind,"path");
});

test("prefers compiler expectations to smoke checks without inventing a runtime path",()=>{
  const target=fn("type Paint",{file:"paint.ts",typeOnly:true});
  const check=fn("rejects string",{file:"paint.test.ts",isTest:true});
  const row=sample([[target,["type Paint = Pattern<NamedPalette, ColorShapes>"]],
    [check,["// @ts-expect-error", "paint(NamedPalette, ColorShapes)", "expect(api).toBeDefined()"]]]).edited[0];
  assert.equal(row.kind,"unresolved");
  assert.match(row.assertion,/paint\(NamedPalette/);
  assert.equal(row.path,undefined);
});

test("compares the changed constant with test inputs rather than a common member name",()=>{
  const target=fn("Select",{file:"Catalog.cs"});
  const check=fn("localized",{file:"CatalogTest.cs",isTest:true});
  const hints=value=>sample([[target,["Blue.Key => Blue.Get(name),"]],
    [check,[value,'label.ShouldEqual("sky");']]],[path(check,target)],(_,sources)=>{
      sources.head.push({path:"Blue.cs",content:'public class Blue {\n public const string Key = "blue";\n}'});
    });
  assert.equal(hints('set(Key);').focus,undefined);
  assert.match(hints('set("blue");').focus[0].detail,/blue/);
  assert.equal(hints('set("blue");').edited[0].assertion,'label.ShouldEqual("sky");');
});

test("captures the changed test setup and the failure condition instead of an incidental status assertion",()=>{
  const guard=fn("TestNoOutput",{file:"io_test.go", isTest:true});
  const item=sample([[guard,["verbose = true","assertEqual(t, status, 200)","if hasOutput() {",' t.Fatal("unexpected text")',"}"]]]).edited[0];
  assert.equal(item.example,"verbose = true");
  assert.match(item.assertion,/hasOutput/);
  assert.equal(item.testLine,3);
});

test("Java assertion setup comes from the array iterated by the selected loop", () => {
  const target = fn("Parser.parse", { file: "Parser.java" });
  const check = fn("ParserTest.acceptsAndRejects", { file: "ParserTest.java", isTest: true });
  const rows = [
    "@Test void acceptsAndRejects() {",
    '    String[] permitted = {"ok", "item_2"};',
    "    for (String input : permitted) {",
    "        assertTrue(parser.parse(input));",
    "    }",
    '    String[] rejected = {"", "two words", "!bad"};',
    "    for (String input : rejected) {",
    "        assertThrows(IllegalArgumentException.class, () -> parser.parse(input));",
    "    }",
    "}",
  ];
  const trace = path(check, target, true);
  trace.edges[0].line = 8;
  const [row] = sample([[target, ["if (input.isEmpty()) throw new IllegalArgumentException();"]], [check, rows]], [trace]).edited;
  assert.equal(row.assertion, rows[7].trim());
  assert.equal(row.testLine, 8);
  assert.equal(row.example, rows[5].trim());
  assert.equal(row.exampleLine, 6);
});

test("a compiler expectation links to the type declaration line when its diff is unavailable", () => {
  const target = fn("type Paint", { file: "paint.ts", line: 17, end: 19, typeOnly: true });
  const check = fn("rejects invalid color", { file: "paint.test.ts", isTest: true, end: 3 });
  const rows = ["const brush = paint();", "// @ts-expect-error", "brush.fill(42);"];
  const gitDiff = "@@ -0,0 +1,3 @@\n+" + rows.join("\n+");
  const ref = { name: check.name, file: check.file, line: 1, target };
  const [row] = buildTestMap({ nodes: [{ type: "File", file: check.file, gitDiff }] },
    { changed: [target, check], paths: [], typeReferences: [ref] },
    { head: [{ path: check.file, content: rows.join("\n") }], base: [] }).edited;
  assert.equal(row.kind, "related");
  assert.equal(row.target, target);
  assert.equal(row.targetLine, 17);
  assert.equal(row.testLine, 2);
  assert.equal(row.path, undefined);
});

test("an unresolved loop input does not inherit a literal from the preceding case", () => {
  const check = fn("checks", { file: "ranges.test.ts", isTest: true });
  const rows = [
    'const items = ["old", "}"];',
    "for (const entry of items) {",
    "  run(entry);",
    "}",
    "for (const item of externalList) {",
    "  expect(check(item)).toBe(false);",
    "}",
  ];
  const [row] = sample([[check, rows]]).edited;
  assert.equal(row.testLine, 6);
  assert.equal(row.example, undefined);
});
