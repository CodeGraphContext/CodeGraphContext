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
