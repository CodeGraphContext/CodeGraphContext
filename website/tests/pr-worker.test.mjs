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
