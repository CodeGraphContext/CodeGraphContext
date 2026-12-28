import test from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { readFile } from 'node:fs/promises';

async function load(name) {
  const source = await readFile(new URL('../src/lib/' + name + '.ts', import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
  });
  return import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'));
}
const { diagramName, neighborhood, representative, sourceUrl, chain } = await load('pr-traces');
const { reviewMarkdown } = await load('pr-report');
const func = (id, extra = {}) => ({ id, name: id, file: 'src/a #.ts', line: 12, status: 'unchanged', revision: 'head', ...extra });
const subject = func('target', { status: 'modified' });
const hub = func('entry');
const spec = func('test_one', { isTest: true, status: 'added' });
const edge = (from, to) => ({ from, to, inferred: false, line: 18 });
const direct = {revision:'head', edges:[edge(hub, subject)]};
const path = {revision:'head', edges:[{...edge(spec, hub), inferred:true}, ...direct.edges]};
const analysis = {
  paths: [direct, path], changed:[subject, spec], callers:[hub], tests:[spec], filesIndexed: 3,
  addedEdges: [path.edges[0]], removedEdges: [], nearby: [],
};
const report = { meta: {repo:'org/project', prNumber: 2, commit:'a'.repeat(40)}, commit:'aaaaaaaa', github:'https://github.com/org/project/pull/2' };

test('diagram labels preserve dots inside test names and expressions', () => {
  const example = 'test(JSON.stringify(t.base) + " + " + JSON.stringify(t.input))';
  assert.equal(diagramName(example), example);
  assert.equal(diagramName('Session.send'), 'Session.send');
  assert.equal(diagramName('RequestsTestCase.test_mixed_case_scheme_acceptable'), 'test_mixed_case_scheme_acceptable');
});

test('graph selects a changed test path, deduplicates repeated edges and keeps revision boundaries', () => {
  const active = representative(analysis);
  assert.deepEqual(chain(active), [spec,hub,subject]);
  const before = {revision:'base', edges:[edge(func('old', {revision:'base'}), {...hub,revision:'base'})]};
  const view = neighborhood({...analysis,paths:[...analysis.paths,before]}, active);
  assert.equal(view.hub,hub);
  assert.deepEqual(view.incoming,[path.edges[0]]);
  assert.deepEqual(view.outgoing,[direct.edges[0]]);
  assert.equal(view.incoming[0].inferred,true);
});

test('call sites link to the displayed commit or the PR diff for reconstructed base sources', () => {
  assert.equal(sourceUrl(report,analysis,hub,18),'https://github.com/org/project/blob/'+report.meta.commit+'/src/a%20%23.ts#L18');
  assert.equal(sourceUrl(report,analysis,{...hub,revision:'base'}),report.github+'/files');
  assert.ok(sourceUrl(report,{...analysis,baseCommit:'b'.repeat(40)},{...hub,revision:'base'}).endsWith('b'.repeat(40)+'/src/a%20%23.ts#L12'));
});

test('share Markdown identifies inferred and partial static results and never claims test coverage', () => {
  const body = reviewMarkdown(report,'https://cgc.codes/pr-reviewer',{...analysis,partial:true,paths:[path,direct]});
  assert.match(body,/test_one → entry → target/);
  assert.match(body,/inferred/);
  assert.match(body,/Partial analysis/);
  assert.match(body,/Tests were not run/);
  assert.match(body,/1 added · 0 removed/);
});
