import { readFile } from 'node:fs/promises';
import ts from 'typescript';

const MODULES = {
  '../server/registry.js': new URL('../server/registry.js', import.meta.url).href,
  '../server/security.js': new URL('../server/security.js', import.meta.url).href,
  jszip: import.meta.resolve('jszip'),
};

/** Compiles website/api/<name>.ts and returns its request handler. */
export async function loadHandler(name) {
  const source = await readFile(new URL(`../api/${name}.ts`, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
  });
  // A data: URL has no folder, so imports need their full address
  const code = outputText.replace(/ from '([^']+)'/g, (line, module) => (MODULES[module] ? ` from '${MODULES[module]}'` : line));
  return (await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)).default;
}

export const response = () => ({
  headers: {},
  setHeader(name, value) { this.headers[name] = value; },
  status(code) { this.statusCode = code; return this; },
  json(payload) { this.payload = payload; return this; },
});
