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
const { findingUrl, reviewMarkdown } = await load('pr-report');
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

test('every finding links to its own evidence chain, exact source line and revision', () => {
  const url = 'https://cgc.codes/pr-reviewer/org/project/pull/2?live=1&finding=stale';
  const edit = { id:'risk', title:'Review returned values', detail:'Check callers.', kind:'regression', line:29, path };
  const checked = { ...edit, id:'add test', title:'Preserve case', kind:'test', path:direct };
  const base = { revision:'base', edges:[edge(func('before', {revision:'base'}), {...subject,revision:'base'})] };
  const ask = { ...edit, id:'ask', kind:'question', path:base };
  const data = {...analysis, paths:[path,direct],findings:[edit,checked,ask]};
  const body = reviewMarkdown(report,url,data);
  assert.ok(body.includes('[Potential regression](' + findingUrl(url,'risk') + ')'));
  assert.match(body,/Test to add\].*live=1&finding=add\+test/);
  assert.match(body,/Review question\].*live=1&finding=ask/);
  assert.match(body,/test_one → entry → target.*PR head, includes inferred calls/);
  assert.match(body,/entry → target.*\(PR head\)/);
  assert.match(body,/before → target.*before PR/);
  assert.ok(body.includes('[Source](https://github.com/org/project/blob/'+report.meta.commit+'/src/a%20%23.ts#L29)'));
  assert.ok(body.includes('[PR diff]('+report.github+'/files)'));
  assert.ok(reviewMarkdown(report,url,{...data,baseCommit:'b'.repeat(40)}).includes('b'.repeat(40)+'/src/a%20%23.ts#L29'));
  assert.equal(findingUrl('/pr-reviewer?live=1&finding=stale'),'/pr-reviewer?live=1');
});

test('finding copy bounds output and protects Markdown from symbols, paths and source text', () => {
  const weird = func('weird`\n@owner', {file:'src/test )](evil).js'});
  const risk = {id:'a)b', kind:'regression', title:'[example](https://example.com)\n@user\u202e',
    detail:'x'.repeat(30000), snippet:'sensitive-source', line:25, path:{revision:'head',edges:[edge(spec,weird)]}};
  const body=reviewMarkdown(report,'https://cgc.codes/pr-reviewer?live=1',{...analysis,findings:Array(50).fill(risk)});
  assert.doesNotMatch(body,/^@user|\u202e|sensitive-source|\[example\]\(/m);
  assert.ok(body.includes('` src/test )](evil).js:25 `'));
  assert.ok(body.includes('`` test_one → weird` @owner ``'));
  assert.match(body,/finding=a%29b/);
  assert.match(body,/%29%5D%28evil%29.js#L25/);
  assert.ok(body.length<15000);
  assert.match(body,/View all 50 findings/);
});

test('edited tests and inferred links stay separate from likely matches in share text', () => {
  const testMap = {edited:[{test:spec,kind:'related',target:subject,assertion:'secret-test-source'}],unchanged:[],removed:[]};
  const body = reviewMarkdown(report,'https://cgc.codes/pr-reviewer?live=1&finding=old',{...analysis,testMap});
  assert.match(body,/1 edited test function · 0 with paths · 1 likely related · 0 unresolved/);
  assert.match(body,/\?live=1&view=tests/);
  assert.match(body,/Likely related by identifier/);
  assert.doesNotMatch(body,/secret-test-source/);
});
