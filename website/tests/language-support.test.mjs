import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const read = (path) => readFile(new URL(`../${path}`, import.meta.url), 'utf8');
const [data, builder, config, scip, worker, fetcher] = await Promise.all([
  'src/data/language-support.ts',
  '../src/codegraphcontext/tools/graph_builder.py',
  '../src/codegraphcontext/cli/config_manager.py',
  '../src/codegraphcontext/tools/scip_indexer.py',
  'src/lib/parser.worker.ts',
  'src/lib/repo-fetcher.ts',
].map(read));
const { outputText } = ts.transpileModule(data, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { LANGUAGES } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

const sorted = (values) => [...new Set(values)].sort();
// The Python registry's names for languages that SCIP names differently.
const scipKey = { c_sharp: 'csharp', tsx: 'typescript' };
const withScip = (level) => LANGUAGES.filter(l => l.scip === level).map(l => scipKey[l.key] ?? l.key);

const parsers = builder.match(/self\.parsers = \{([\s\S]*?)\n\s*\}/)[1];
const extensions = [...parsers.matchAll(/"(\.[\w.]+)": "(\w+)"/g)].map(([, ext, key]) => ({ ext, key }));

test('lists every language the Python engine registers', () => {
  assert.deepEqual(sorted(LANGUAGES.map(l => l.key)), sorted(extensions.map(e => e.key)));
  assert.equal(new Set(LANGUAGES.map(l => l.key)).size, LANGUAGES.length);
});

test('SCIP support matches the default languages and the runnable commands', () => {
  const defaults = config.match(/"SCIP_LANGUAGES": "([a-z,]+)"/)[1].split(',');
  assert.deepEqual(sorted(withScip('default')), sorted(defaults));

  // Languages without a command template always fall back to Tree-sitter.
  const commands = scip.slice(scip.indexOf('def _build_command'), scip.indexOf('def _occurrence_range'));
  const runnable = [...commands.matchAll(/lang (?:== |in \()((?:"\w+"(?:, )?)+)/g)]
    .flatMap(([, names]) => names.match(/\w+/g));
  assert.deepEqual(sorted(withScip('opt-in')), sorted(runnable.filter(l => !defaults.includes(l))));
});

test('browser support needs both a grammar and an accepted file extension', () => {
  const accepted = new RegExp(fetcher.match(/SOURCE_FILE_PATTERN = \/(.+)\/;/)[1]);
  const queries = worker.slice(worker.indexOf('function getLanguageQueryKey'), worker.indexOf('function getNodeDisplayLabel'));
  const queryKeys = new Map([...queries.matchAll(/((?:case '\w+': )+)return '(\w+)'/g)]
    .flatMap(([, cases, key]) => cases.match(/\w+(?=')/g).map(ext => [ext, key])));
  const browser = extensions.flatMap(({ ext, key }) => {
    const queryKey = queryKeys.get(ext.split('.').pop());
    if (!queryKey || !accepted.test(`file${ext}`)) return [];
    const spec = worker.slice(worker.indexOf(`\n  ${queryKey}: {`));
    const callsQuery = spec.match(/calls: `([^`]*)`/)[1].trim();
    return [`${key}:${callsQuery ? 'full' : 'classes'}`];
  });
  assert.deepEqual(sorted(LANGUAGES.filter(l => l.browser).map(l => `${l.key}:${l.browser}`)), sorted(browser));
});
