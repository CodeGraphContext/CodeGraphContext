import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as TreeSitter from 'web-tree-sitter';

const require = createRequire(import.meta.url);
export function compile(name) {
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
const java = {};
for (const name of ['java-scopes', 'java-targets']) runInNewContext(compile(name), { exports: java });
/** Runs the worker on {path: source}. Pass `prAnalysis: false` for the explorer's graph. */
export function parse(sources, opts = {}) {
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
        if (name.startsWith('./java-')) return java;
        if (name.endsWith('wasm?url')) return { default: require.resolve('web-tree-sitter/tree-sitter.wasm') };
        throw new Error('Unexpected worker dependency ' + name);
      },
    });
    const files = Object.entries(sources).map(([path, content]) => ({ path, content }));
    self.onmessage({ data: { type: 'ADD_FILES', files } });
    self.onmessage({ data: { type: 'START', options: { prAnalysis: true, ...opts } } }).catch(reject);
  });
}
