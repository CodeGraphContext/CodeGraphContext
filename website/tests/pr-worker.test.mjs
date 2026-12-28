import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as TreeSitter from 'web-tree-sitter';

const require = createRequire(import.meta.url);
function compile(name) {
  const source = readFileSync(new URL('../src/lib/' + name + '.ts', import.meta.url), 'utf8');
  return ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
}

// Run the browser worker and its real CGC language queries offline. Provide
// only its message channel, WASM asset URL and same-origin grammar files.
const worker = compile('parser.worker');
const linker = {};
runInNewContext(compile('pr-linker'), { exports: linker });
function parse(sources, opts = {}) {
  return new Promise((resolve, reject) => {
    const self = { postMessage({ type, payload }) {
      if (type === 'DONE') resolve(payload);
      if (type === 'ERROR') reject(new Error(payload));
    }};
    runInNewContext(worker, {
      self, exports: {}, performance, Uint8Array, setTimeout,
      console: { log() {}, warn() {}, error: console.error },
      location: { origin: 'https://cgc.codes' },
      async fetch(url) {
        const path = new URL(url).pathname;
        assert.match(path, /^\/wasm\/tree-sitter-[a-z_]+\.wasm$/);
        return new Response(readFileSync(new URL('../public' + path, import.meta.url)));
      },
      require(name) {
        if (name === 'web-tree-sitter') return TreeSitter;
        if (name === './pr-linker') return linker;
        if (name.endsWith('wasm?url')) return { default: require.resolve('web-tree-sitter/tree-sitter.wasm') };
        throw new Error('Unexpected worker dependency ' + name);
      },
    });
    const files = Object.entries(sources).map(([path, content]) => ({ path, content }));
    self.onmessage({ data: { type: 'ADD_FILES', files } });
    self.onmessage({ data: { type: 'START', options: { prAnalysis: true, ...opts } } }).catch(reject);
  });
}
function paths({ nodes, links }) {
  const names = new Map(nodes.map(n => [n.id, n.qualifiedName]));
  return Array.from(links, e => [names.get(e.source), names.get(e.target), e.line_number, e.confidence]);
}

test('Tree-sitter links a test to a class method and a statically resolved method call', async () => {
  const graph = await parse({
    'client.py': 'class Client:\n    def send(self):\n        self.dispatch()\n    def dispatch(self):\n        pass',
    'tests/test_client.py': 'from client import Client\n\ndef test_send():\n    c = Client()\n    c.send()',
    'other.py': 'class Another:\n    def send(self): pass',
    'docs.txt': 'No grammar',
  });
  assert.deepEqual(paths(graph), [
    ['Client.send', 'Client.dispatch', 3, 'resolved'],
    ['test_send', 'Client.send', 5, 'inferred'],
  ]);
  assert.equal(graph.files.length, 3);
  const fn = graph.nodes.find(n => n.isTest);
  assert.equal(fn.name, 'test_send');
  assert.equal(fn.line_number, 3);
  assert.equal(fn.end_line, 5);
  assert.equal(typeof fn.sourceHash, 'number');
});

test('typed imports, arrow functions, TSX test callbacks and relative JS modules', async () => {
  const graph = await parse({
    'packages/lib/a.ts': 'export const add = (x: number) => x + 1;',
    'packages/lib/b.tsx': "import { add as sum } from './a'; test('adds one', () => sum(1));",
    'packages/app/c.mjs': 'export function go() { return 0; }',
    'packages/app/c.spec.js': "import * as api from './c.mjs'; it('works', () => { api.go(); });",
    'src/a.ts': 'export function add() {}',
  });
  assert.deepEqual(paths(graph).sort(), [
    ['adds one', 'add', 1, 'resolved'],
    ['works', 'go', 1, 'resolved'],
  ]);
  assert.equal(graph.nodes.filter(n => n.isTest).length, 2);
  assert.equal(graph.nodes.find(n => n.id === graph.links.find(e =>
    graph.nodes.find(n => n.id === e.source).name === 'adds one').target).file, 'packages/lib/a.ts');
});

test('unknown receivers and unimported file globals do not become cross-file calls', async () => {
  const graph = await parse({
    'lib.py': 'def get(): pass\nclass Store:\n    def load(self): pass',
    'test_lib.py': "def test_get(obj):\n    my_dict.get('x')\n    obj.load()\n    get()",
  });
  assert.equal(graph.nodes.length, 3);
  assert.equal(graph.links.length, 0);
});

test('PR index reports bounds and keeps the ordinary Explorer graph unchanged', async () => {
  const files = { 'code.py': 'def a(): pass\ndef b(): pass\ndef main():\n    a()\n    b()' };
  const limited = await parse(files, { maxEdges: 1 });
  assert.equal(limited.links.length, 1);
  assert.equal(limited.truncated, true);
  const explorer = await parse(files, { prAnalysis: false });
  assert.ok(explorer.nodes.some(n => n.type === 'File'));
  assert.ok(explorer.nodes.some(n => n.type === 'Repository'));
});

test('convention and annotation tests are recognized across named functions and methods', async () => {
  const graph = await parse({
    'tests/app_test.go': 'package app\nfunc TestRun(){run()}',
    'tests/app.go': 'package app\nfunc run(){}',
    'tests/app.rs': 'fn run() {}\n#[test]\nfn runs(){run();}',
    'tests/Unit.java': 'class Unit { void run() {} @Test void runs() {run();} }',
  });
  assert.equal(graph.nodes.filter(n => n.isTest).length, 3);
  assert.deepEqual(paths(graph).sort(), [
    ['TestRun', 'run', 2, 'inferred'],
    ['Unit.runs', 'Unit.run', 1, 'resolved'],
    ['runs', 'run', 3, 'resolved'],
  ]);
});

test('receiver inferred from an imported class must have one possible implementation', async () => {
  const graph = await parse({
    'pkg/drivers.py': 'class LocalDriver:\n    def run(self): pass\nclass RemoteDriver:\n    def run(self): pass',
    'pkg/base.py': 'from .drivers import LocalDriver\ndef direct():\n    driver = get_driver()\n    driver.run()',
    'pkg/other.py': 'from .drivers import LocalDriver, RemoteDriver\ndef unclear():\n    driver = get_driver()\n    driver.run()',
  });
  assert.deepEqual(paths(graph), [['direct', 'LocalDriver.run', 4, 'inferred']]);
});

test('relative named and star re-exports resolve unique targets through cycles', async () => {
  const graph = await parse({
    'src/index.ts': "export * from './inner'; export { twice as double } from './tools'; export * from './other';",
    'src/inner.ts': "export * from './index'; export function run(){} export function ambiguous(){}",
    'src/tools.ts': "export const twice = (x:number) => x * 2;",
    'src/other.ts': "export function ambiguous(){} function internal(){}",
    'test/base.test.ts': "import {run,double,ambiguous,internal} from '../src'; test(JSON.stringify(v), () => {run();double(v);ambiguous();internal()});",
  });
  assert.deepEqual(paths(graph), [
    ['test(JSON.stringify(v))', 'run', 1, 'resolved'],
    ['test(JSON.stringify(v))', 'twice', 1, 'resolved'],
  ]);
});

test('pytest resolves fixture arguments and a typed factory even when the test is indexed first', async () => {
  const graph = await parse({
    'tests/test_store.py': [
      'def test_put(db):',
      '    db.start()',
      '    c = db.test_client()',
      '    c.put()',
      'def test_get(client):',
      '    client.get()',
    ].join('\n'),
    'tests/conftest.py': [
      'from store import Storage',
      '@pytest.fixture(name="db")',
      'def setup_db():',
      '    result = Storage()',
      '    return result',
      '@pytest.fixture',
      'def client(db):',
      '    yield db.test_client()',
    ].join('\n'),
    'src/store/api.py': [
      'class Storage:',
      '    def start(self): pass',
      '    def test_client(self) -> "Client": return Client()',
      'class Client:',
      '    def get(self): pass',
      '    def put(self): pass',
    ].join('\n'),
    'lib/other.py': 'class Storage:\n    def start(self): pass',
  });
  assert.equal(graph.nodes.find(n => n.qualifiedName === 'Storage.test_client').isTest, false);
  assert.deepEqual(paths(graph), [
    ['test_put', 'Storage.start', 2, 'inferred'],
    ['test_put', 'Storage.test_client', 3, 'inferred'],
    ['test_put', 'Client.put', 4, 'inferred'],
    ['test_get', 'Client.get', 6, 'inferred'],
    ['client', 'Storage.test_client', 8, 'inferred'],
  ]);
  const start = graph.links.find(link => graph.nodes[link.target - 1].name === 'start');
  assert.equal(graph.nodes[start.target - 1].file, 'src/store/api.py');
});

test('Python receiver evidence respects scope, reassignment and explicit external imports', async () => {
  const graph = await parse({
    'tests/conftest.py': 'from lib import Job\n@pytest.fixture\ndef job(): return Job()',
    'tests/nested/conftest.py': 'from lib import Task\n@pytest.fixture\ndef job(): return Task()',
    'tests/nested/test_scoping.py': [
      'def test_nearest(job): job.run()',
      'def test_reassign(job):',
      '    job = None',
      '    job.run()',
    ].join('\n'),
    'elsewhere/test_external.py': [
      'from outside import Job',
      'def test_missing(job): job.run()',
      'def test_external():',
      '    j = Job()',
      '    j.run()',
    ].join('\n'),
    'lib.py': 'class Task:\n    def run(self): pass\nclass Job:\n    def run(self): pass',
  });
  assert.deepEqual(paths(graph), [['test_nearest', 'Task.run', 1, 'inferred']]);
});

test('Go factory results promote methods from embedded structs and follow named receivers', async () => {
  const graph = await parse({
    'app/api_test.go': 'package api\nfunc TestServe() {\n r := New()\n r.Serve()\n}',
    'app/engine.go': 'package api\ntype Engine struct { *Router }\nfunc New() *Engine {return nil}',
    'app/router.go': 'package api\ntype Router struct{}\nfunc (r *Router) Serve(){ r.open() }\nfunc (r Router) open(){}',
    'app/external_test.go': 'package api_test\nfunc (r *Router) Serve(){}',
    'unrelated/router.go': 'package api\nfunc (r *Router) Serve(){}',
  });
  assert.deepEqual(paths(graph), [
    ['TestServe', 'New', 3, 'inferred'],
    ['TestServe', 'Router.Serve', 4, 'inferred'],
    ['Router.Serve', 'Router.open', 3, 'resolved'],
  ]);
  assert.equal(graph.nodes[graph.links[1].target - 1].file, 'app/router.go');
});

test('Go avoids ambiguous promotion, non-embedded fields and imported package symbols', async () => {
  const graph = await parse({
    'lib.go': [
      'package lib',
      'type A struct{}',
      'type B struct{}',
      'type Both struct { A; B }',
      'type Labelled struct { other A }',
      'func (a A) Run() {}',
      'func (b B) Run() {}',
      'func use(x Both, y Labelled) { x.Run(); y.Run(); other.Run() }',
    ].join('\n'),
  });
  assert.deepEqual(paths(graph), []);
});

test('default factory exports link assigned methods and verified fluent calls, never unrelated results', async () => {
  const graph = await parse({
    'source/lib.ts': `function merge() {}
      const make = () => {
        const api = {};
        api.extend = () => make(merge());
        api.configure = () => { merge(); return make() };
        api.save = () => other();
        return api;
      };
      const service = make();
      export default service;`,
    'test/client.ts': `import client from '../source/lib.js';
      test("factory", () => client.extend().configure());
      test("foreign factory", () => client.save().configure());`,
  });
  const edges = paths(graph);
  assert.ok(edges.some(([from,to,,kind]) => from === 'factory' && to === 'make.api.configure' && kind === 'inferred'));
  assert.ok(edges.some(([from,to])=>from==='make.api.configure' && to==='merge'));
  assert.ok(edges.some(([from,to])=>from==='foreign factory' && to==='make.api.save'));
  assert.ok(!edges.some(([from,to])=>from==='foreign factory' && to==='make.api.configure'));
});

test('does not connect a shadowed parameter to the imported instance',async()=>{
  const graph = await parse({
    'lib.js': 'const make=()=>{const obj={}; obj.run=()=>work();return obj;}; const api=make(); export default api;',
    'use.js': "import client from './lib.js'; function real(){client.run()} function fake(client){client.run()}",
  });
  assert.deepEqual(paths(graph).map(([caller,target])=>[caller,target]),[['real','make.obj.run']]);
});

test('Rust keeps separate trait implementations through a deletion and traces the field receiver', async () => {
  const { analyzeImpact } = await import('data:text/javascript;base64,' + Buffer.from(
    ts.transpileModule(readFileSync(new URL('../src/lib/pr-impact.ts', import.meta.url), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
    }).outputText).toString('base64'));
  const file = 'src/body.rs';
  const override = '    fn size_hint(&self) -> usize { self.inner.size_hint() }';
  const lines = [
    'struct Body(External);',
    'impl http_body::Body for Body { fn size_hint(&self) -> usize { self.0.size_hint() } }',
    'struct StreamView { inner: Body }',
    'impl Stream for StreamView {',
    override,
    '}',
    'impl http_body::Body for StreamView {',
    override,
    '}',
    'impl StreamView { fn size_hint(&self) -> usize { 0 } }',
  ];
  const base = await parse({[file]:lines.join('\n')});
  const head = await parse({[file]:lines.filter((_,i)=>i!==4).join('\n')});
  const source = '<StreamView as Stream>::size_hint';
  const http = '<StreamView as http_body::Body>::size_hint';
  const inner = '<Body as http_body::Body>::size_hint';
  assert.deepEqual(paths(base), [[source,inner,5,'inferred'],[http,inner,8,'inferred']]);
  assert.deepEqual(paths(head), [[http,inner,7,'inferred']]);
  assert.ok(head.nodes.some(n => n.qualifiedName === 'StreamView.size_hint'));
  const diff = {type:'File',prZone:'direct',file,status:'modified',gitDiff:'@@ -5 +4,0 @@\n-'+override};
  const report = analyzeImpact({nodes:[diff]},head,base);
  assert.deepEqual(report.changed.map(n => [n.name,n.status,n.line,n.revision]), [[source,'deleted',5,'base']]);
  assert.deepEqual(report.traitChanges.map(c=>[c.removed.name,c.retained.name,c.retained.line]),[[source,http,7]]);
  assert.equal(report.addedEdges.length,0);
  assert.deepEqual(report.removedEdges.map(e => [e.from.name,e.to.name]),[[source,inner]]);
  assert.equal(report.paths.length,0);
  // An altered body must never receive the unchanged label.
  head.nodes.find(n => n.qualifiedName === http).sourceHash++;
  assert.equal(analyzeImpact({nodes:[diff]},head,base).traitChanges,undefined);
});

test('Rust qualified calls resolve by trait and type, with unknown fields and shadowed parameters left alone', async () => {
  const graph = await parse({'dispatch.rs':[
    'struct Reader;',
    'impl inputs::Read for Reader { fn poll(&self) {} }',
    'impl outputs::Read for Reader { fn poll(&self) {} }',
    'impl Reader { fn poll(&self) {} }',
    'fn explicit(r: &Reader) { <Reader as inputs::Read>::poll(r) }',
    'fn typed(r: &Reader) { outputs::Read::poll(r) }',
    'fn shadowed(r: &Reader) { let r = other(); outputs::Read::poll(r) }',
    'fn unknown(r: &Other) { r.poll() }',
    'struct Wrap { inner: Reader }',
    'impl Wrap { fn poll(&self) { self.inner.poll() } }',
    'impl Wrap { fn retry(&self) { self.retry() } }',
  ].join('\n')});
  assert.deepEqual(paths(graph),[
    ['explicit','<Reader as inputs::Read>::poll',5,'resolved'],
    ['typed','<Reader as outputs::Read>::poll',6,'resolved'],
    ['Wrap.retry','Wrap.retry',11,'inferred'],
  ]);
});

test('PHPUnit identifies public test methods and displays complete assertions without linking helpers', async () => {
  const file = 'tests/ThingTest.php';
  const lines = [
    '<?php',
    'class ThingTest extends CustomTestCase {',
    '  public function testExpectedValue() {',
    "    $this->assertSame([",
    "      'label' => 'case',",
    "    ], $actual);",
    '  }',
    '  #[Test] public function handlesEmpty() {',
    '    self::assertEmpty($values);',
    '  }',
    '  /** @test */ public function acceptsZero() {}',
    '  private function testHelper() {}',
    '  protected function testInternal() {}',
    '  public static function testProvider() {}',
    '  public function setupHelper() {}',
    '}',
    'class Helper { public function testConnection() {} }',
    'function testUtility() {}',
  ];
  const content = lines.join('\n');
  const graph = await parse({
    [file]: content,
    'src/Client.php': '<?php class Client extends Transport { public function testConnection() {} }',
  });
  assert.deepEqual(Array.from(graph.nodes.filter(n => n.isTest), n => n.qualifiedName),
    ['ThingTest.testExpectedValue', 'ThingTest.handlesEmpty', 'ThingTest.acceptsZero']);
  const api = {};
  runInNewContext(compile('pr-test-map'), {exports:api});
  const changed = graph.nodes.map(n => ({ ...n, line:n.line_number, end:n.end_line, revision:'head', status:'added' }));
  const patch = '@@ -0,0 +1,' + lines.length + ' @@\n+' + lines.join('\n+');
  const result = api.buildTestMap({nodes:[{type:'File',file,gitDiff:patch}]},
    {changed,paths:[]}, {head:[{path:file,content}],base:[]});
  assert.equal(result.edited.length,3);
  assert.equal(result.edited[0].testLine,4);
  assert.equal(result.edited[0].assertion,lines.slice(3,6).map(s=>s.trim()).join('\n'));
  assert.equal(result.edited[1].assertion,'self::assertEmpty($values);');
  assert.equal(result.edited[2].assertion,undefined);
  assert.ok(result.edited.every(row=>row.kind==='unresolved'));
});

test('C++ headers expose template calls and stable GoogleTest identities across an insertion', async () => {
  const head = {
    'include/render/render.h': [
      'namespace render {',
      'namespace detail {',
      'template<class View> int parse(View text) { return text[0]; }',
      '}',
      'template<class... Args> int print(string_view fmt, const Args&... args) { return detail::parse(fmt); }',
      'template<class... Args> int print(wstring_view fmt, const Args&... args) { return detail::parse(fmt); }',
      '}',
    ].join('\n'),
    'test/print-test.cc': [
      '#include "render/render.h"',
      'template<class... T> int wrapper(render::string_view fmt, const T&... args) { return render::print(fmt, args...); }',
      'template<class... T> int wrapper(render::wstring_view fmt, const T&... args) { return render::print(fmt, args...); }',
      'TEST(formatting, added) { EXPECT_EQ(1, wrapper("abc", 5)); }',
      'TEST(formatting, existing) { EXPECT_EQ(2, wrapper(L"abc", 5)); }',
    ].join('\n'),
    'other/render.h': 'namespace render { int print(string_view fmt, int value) { return 3; } }',
  };
  const graph = await parse(head);
  const tests = graph.nodes.filter(n => n.isTest);
  assert.deepEqual(Array.from(tests, n => n.qualifiedName), ['formatting.added','formatting.existing']);
  const first = 'wrapper(render::string_view,const T&...)';
  const second = 'wrapper(render::wstring_view,const T&...)';
  const narrow = 'render::print(string_view,const Args&...)';
  const wide = 'render::print(wstring_view,const Args&...)';
  assert.deepEqual(paths(graph), [
    [first,narrow,2,'inferred'],
    [second,wide,3,'inferred'],
    ['formatting.added',first,4,'inferred'],
    ['formatting.existing',second,5,'inferred'],
    [narrow,'render::detail::parse',5,'resolved'],
    [wide,'render::detail::parse',6,'resolved'],
  ]);
  const base = await parse({ ...head, 'test/print-test.cc': head['test/print-test.cc'].replace(/TEST\(formatting, added\).*\n/, '') });
  assert.deepEqual(paths(base).map(([from,to])=>[from,to]),paths(graph).filter(([from])=>from!=='formatting.added').map(([from,to])=>[from,to]));
});

test('C# distinguishes generic arities and same-arity parameter types without guessing unknown values', async () => {
  const graph = await parse({'Database.cs': [
    'class Database {',
    '  int Query(int n) => n;',
    '  int Query(string query) => 0;',
    '  int Query<T>(string query, int timeout = 10) => timeout;',
    '  int Query<T,U>(string query, int timeout = 10) => timeout;',
    '  int Single() => Query(1);',
    '  int Typed() => Query<long, int>("sql");',
    '  int Unknown(dynamic input) => Query(input);',
    '}',
  ].join('\n')});
  const query = graph.nodes.filter(n=>n.name==='Query');
  assert.deepEqual(Array.from(query,n=>n.qualifiedName),['Database.Query(int)','Database.Query(string)','Database.Query<T>','Database.Query<T,U>']);
  assert.deepEqual(JSON.parse(JSON.stringify(query[3].signature)),{
    name:'Database.Query',genericArity:2,parameters:['string','int'],required:1,
  });
  assert.deepEqual(paths(graph).map(([from,to]) => [from,to]),[
    ['Database.Single','Database.Query(int)'],
    ['Database.Typed','Database.Query<T,U>'],
  ]);
});

test('Self::method forwarding to external Rust inherent code is not trait recursion', async () => {
  const graph = await parse({'listener.rs': [
    'impl Listener for net::Socket { fn accept(&self) { Self::accept(self); } }',
    'struct Local;',
    'impl Local { fn accept(&self) {} }',
    'impl Listener for Local { fn accept(&self) { Self::accept(self); } }',
  ].join('\n')});
  assert.deepEqual(paths(graph),[['<Local as Listener>::accept','Local.accept',4,'inferred']]);
});

test('named JS object handlers remain addressable by their declared function names', async () => {
  const graph = await parse({'app.js': 'function build(){ return { get: function _get() { return setup() } } } function setup(){}'});
  assert.deepEqual(paths(graph),[['build._get','setup',1,'resolved']]);
});

test('PR comment classification uses syntax, excluding directives and comment-like string contents', async () => {
  const code = [
    'package demo',
    'func log() {',
    '  //nolint:gosec',
    '  msg := "text" // ordinary trailing comment',
    '  _ = msg',
    '  _ = ' + String.fromCharCode(96),
    '// part of a raw string',
    String.fromCharCode(96),
    '}',
    '//go:noinline',
    'func read() {}',
  ].join('\n');
  const result = await parse({'debug.go':code});
  assert.deepEqual(Array.from(result.commentLines.get('debug.go')), [3]);
});

test('CommonJS and ESM object properties resolve through imports, isolated from unrelated objects and shadowed bindings', async () => {
  const graph = await parse({
    'api.cjs': 'module.exports = { total: x => x+1, reset: function () {} };',
    'other.cjs': 'module.exports = { total: x => 0 };',
    'runner.ts': 'export default { parse: (s:string) => s.trim() }; export const publicTools = { save: () => 1 }; const local = { save: () => 2 };',
    'tests/client.ts': [
      "const api = require('../api.cjs');",
      "const { reset: clear } = require('../api.cjs');",
      "import tools, { publicTools as named, local } from '../runner';",
      "it('totals', () => api.total(2));",
      "it('clear', () => clear());",
      "it('parse', () => tools.parse('hello'));",
      "it('save', () => named.save());",
      "it('shadowed', (api) => api.total(1));",
      "it('unknown', () => local.save());",
      "const unwitnessed = api => api.total(0);",
    ].join('\n'),
  });
  assert.deepEqual(paths(graph), [
    ['totals','module.exports.total',4,'resolved'],
    ['clear','module.exports.reset',5,'resolved'],
    ['parse','default.parse',6,'resolved'],
    ['save','publicTools.save',7,'resolved'],
  ]);
  assert.equal(graph.nodes[graph.links[0].target-1].file, 'api.cjs');
});

test('Ruby spec blocks, direct and assigned instances preserve namespace and class vs instance ownership', async () => {
  const graph = await parse({
    'lib/query.rb': [
      'module Search', '  class Reader', '    def find(x) fetch(x) end', '    def fetch(x) x end',
      '    def self.find(x) x end', '  end', 'end',
      'class Reader', '  def find(x) x end', 'end',
    ].join('\n'),
    'spec/reader_spec.rb': [
      'describe Search::Reader do',
      '  it "looks up" do',
      '    Search::Reader.new(0).',
      '      find("test")',
      '  end',
      '  specify("stored") { r = Search::Reader.new; r.find(7) }',
      '  it("reassigned") { r = Search::Reader.new; r = unknown; r.find(7) }',
      '  test "static" do Search::Reader.find(8) end',
      '  before { prepare() }',
      'end',
    ].join('\n'),
    'lib/utility.rb': "it('ignore') { Reader.new.find(0) }",
  });
  assert.equal(graph.nodes.filter(n => n.isTest).length, 4);
  assert.deepEqual(paths(graph), [
    ['Search::Reader.find', 'Search::Reader.fetch', 3, 'resolved'],
    ['looks up', 'Search::Reader.find', 4, 'inferred'],
    ['stored', 'Search::Reader.find', 6, 'inferred'],
    ['static', 'Search::Reader.self.find', 8, 'inferred'],
  ]);
});

test('Rust assertion macros respect receiver type, lifetimes, shadows and pattern boundaries', async () => {
  const graph = await parse({'lib.rs': [
    "struct Stream<'a>(&'a str);",
    "impl<'a> Stream<'a> { fn next(&self) -> Option<i32> { None } }",
    "struct Context<'s,T> { input: Stream<'s>, out:T }",
    "impl<'s,T> Context<'s,T> { fn read(&self) {self.input.next(); self.out.next();} }",
    "fn number() -> i32 { 3 }",
    "#[test]",
    "fn check() {",
    "  const IN: Stream<'_> = Stream(\"set\");",
    "  assert!(matches!(IN.next(), Some(3)));",
    "  assert_eq!(number(), 3);",
    "  assert!(matches!(external(), number()));",
    "  assert!(other!(IN.next()));",
    "  my_dsl!(number());",
    "}",
    "fn ignore(arg: &Stream<'_>) { let arg = other(); assert!(arg.next()); }",
    "fn skip() { assert!(unknown.next()); assert!(log!(number())); }",
  ].join('\n')});
  assert.deepEqual(paths(graph).sort(), [
    ["Context<'s,T>.read","Stream<'a>.next",4,'inferred'],
    ['check',"Stream<'a>.next",9,'inferred'],
    ['check','number',10,'inferred'],
  ]);
});

test('TypeScript records type aliases and explicit uses separately from calls', async () => {
  const graph = await parse({
    'types.ts': 'export type Handler<T> = (arg:T) => T;\nexport const wrap = impl as unknown as Handler;',
    'client.ts': [
      "import type { Handler as Callback } from './types';",
      "function use(f: Callback<number>) { return f(1) }",
      "function ignore<Callback>(value: Callback) { return value }",
      "function plain() { Callback() }",
    ].join('\n'),
    'other.ts': 'type Handler = number;',
  });
  assert.deepEqual(paths(graph), [
    ['typeof wrap', 'type Handler', 2, 'resolved'],
    ['use', 'type Handler', 2, 'resolved'],
  ]);
  assert.ok(graph.links.every(link => link.type === 'USES_TYPE' && graph.nodes[link.target-1].typeOnly));
});

test('Explicit project paths and typed value re-exports preserve type-only test evidence', async () => {
  const files = {
    'src/service/core.ts': 'type Dispatch = (q:string) => string; export const send = impl as Dispatch;',
    'src/api.ts': "export { send as dispatch } from './service/core';",
    'examples/starter/test.ts': "import {dispatch} from 'lib/api'; it('nested config', () => dispatch());",
    'test/call.test.ts': [
      "import { dispatch } from 'lib/api';",
      "import * as service from 'lib/api';",
      "import { send } from 'lib/../src/service/core';",
      "it('named', () => dispatch('ok'));",
      "it('namespace', () => service.dispatch('ok'));",
      "it('wrong member', () => service.send('ok'));",
      "it('shadow', (dispatch) => dispatch('ok'));",
      "it('traversal', () => send('ok'));",
    ].join('\n'),
  };
  const graph = await parse(files, {typePaths:{'lib/*':'src/*.ts'}, typePathExclusions:['examples/starter/']});
  assert.deepEqual(paths(graph), [
    ['named', 'typeof send', 4, 'resolved'],
    ['namespace', 'typeof send', 5, 'resolved'],
    ['typeof send', 'type Dispatch', 1, 'resolved'],
  ]);
  assert.ok(graph.links.every(link => link.type === 'USES_TYPE'));
  const typed = graph.nodes.find(n => n.qualifiedName === 'typeof send');
  assert.equal(typed.typedValue, true);
  assert.equal(typed.typeOnly, undefined);
  const external = await parse(files);
  assert.deepEqual(paths(external), [['typeof send', 'type Dispatch', 1, 'resolved']]);
});

test('Named methods on returned factory objects retain their lexical dispatch names', async () => {
  const graph = await parse({'factory.js': [
    'function makeApi() {',
    '  const service = { run: function invoke() { return dispatch() } };',
    '  return service;',
    '}',
    'function dispatch() {}',
  ].join('\n')});
  assert.deepEqual(paths(graph), [['makeApi.invoke', 'dispatch', 2, 'resolved']]);
});
