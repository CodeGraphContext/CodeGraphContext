import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../src/lib/pr-github.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { fetchGitHubPR, fetchReviewPR, parsePRUrl, findPRImports, fetchPRSource } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
);

const pr = {
  title: 'Update helpers', user: { login: 'user' }, created_at: '2026-05-18T00:00:00Z',
  head: { ref: 'feat/cleanup', sha: 'a'.repeat(40) }, base: { ref: 'main' },
  changed_files: 3, additions: 12, deletions: 2,
};
const file = (filename, patch) => ({ filename, patch, status: 'modified', additions: 4, deletions: 0 });
const load = (signal = new AbortController().signal) => fetchGitHubPR('org', 'repo', 12, signal);
function mockAPI(t, ...responses) {
  return t.mock.method(globalThis, 'fetch', async (_, { signal }) => {
    signal.throwIfAborted();
    const item = responses.shift();
    assert.ok(item, 'Unexpected request');
    return item instanceof Response ? item : Response.json(item);
  });
}

test('accepts public GitHub pull request links including files, queries and fragments', () => {
  for (const url of [
    ' https://github.com/Org/foo-bar.js/pull/12 ',
    'github.com/Org/foo-bar.js/pull/12/files?diff=unified#diff-xyz',
    'https://github.com/Org/foo-bar.js/pull/12/commits/abcdef0',
    'https://www.github.com/Org/foo-bar.js/pull/12/changes/',
  ]) {
    assert.deepEqual(parsePRUrl(url), { owner: 'Org', repo: 'foo-bar.js', number: 12 });
  }
  for (const invalid of [
    'https://github.com.example/org/repo/pull/1', 'https://someone@github.com/org/repo/pull/12',
    'https://github.com/org/repo/issues/12', 'https://github.com/org/../pull/1',
    'https://github.com/org/repo/pull/0', 'github.com/org/repo/pull/42a',
    'github.com/org/repo/pull/999999999999999999', 'github.com/org%2Fother/repo/pull/12',
  ]) assert.equal(parsePRUrl(invalid), null, invalid);
});

test('fetches paginated files, preserves reported totals and never fabricates callers or metrics', async t => {
  const page = Array.from({ length: 100 }, (_, i) => file(`src/mod${i}.ts`));
  page[0] = { ...file('src/main.ts', '+import { x } from "./sub"'), status: 'added' };
  page[1] = { ...file('old.ts'), status: 'removed' };
  const last = { ...file('src/sub.ts'), status: 'renamed', previous_filename: 'src/prev.ts' };
  const fetch = mockAPI(t, { ...pr, changed_files: 101 }, page, [last]);
  const { signal } = new AbortController();
  const graph = await load(signal);
  const api = 'https://api.github.com/repos/org/repo/pulls/12';
  assert.deepEqual(fetch.mock.calls.map(c => c.arguments[0]), [
    api, api + '/files?per_page=100&page=1', api + '/files?per_page=100&page=2',
  ]);
  for (const { arguments: [, options] } of fetch.mock.calls) {
    assert.equal(options.signal, signal);
    assert.equal(options.credentials, 'omit');
  }
  assert.equal(graph.nodes.length, 101);
  assert.equal(graph.metadata.changedFilesCount, 101);
  assert.equal(graph.metadata.source, 'github');
  assert.equal(graph.metadata.commit, pr.head.sha);
  assert.equal(graph.metadata.additions, 12);
  assert.equal(graph.metadata.deletions, 2);
  assert.equal(graph.nodes[0].status, 'added');
  assert.equal(graph.nodes[1].status, 'deleted');
  assert.equal(graph.nodes[100].previousFilename, 'src/prev.ts');
  assert.ok(graph.nodes.every(n => n.prZone === 'direct' && n.complexityDelta == null && n.fileChurn == null));
  assert.deepEqual(graph.links, [{ id: 'import-0', source: 'src/main.ts', target: 'src/sub.ts', type: 'IMPORTS' }]);
});

test('does not request beyond the documented cap and preserves the full change count', async t => {
  const pages = Array.from({ length: 30 }, (_, i) =>
    Array.from({ length: 100 }, (_, j) => file(`${i}-${j}.md`)));
  const fetch = mockAPI(t, { ...pr, changed_files: 3150 }, ...pages);
  const graph = await load();
  assert.equal(fetch.mock.callCount(), 31);
  assert.equal(graph.files.length, 3000);
  assert.equal(graph.metadata.changedFilesCount, 3150);
});

test('keeps only unambiguous import hints from visible, non-removed lines', async t => {
  const files = [
    file('src/index.ts', [
      '@@ -1 +1 @@', '+import "../common";', '+import "./helper";', '+const x = require("./helper");',
      '+import "./ambiguous";', '-import "./old";', '+import "./removed";',
      '+// import "./old"', '+const text = "old.ts";', '+import "./python";',
    ].join('\n')),
    file('src/helper.ts'), file('src/old.ts'), file('src/ambiguous.js'), file('src/ambiguous.ts'),
    file('common/index.ts'), { ...file('src/removed.ts'), status: 'removed' },
    file('src/python.py', ' from .inside import run\n+import helper\n+from pkg.tools import x'),
    file('src/inside.py'), file('src/pkg/tools.py'),
  ];
  mockAPI(t, { ...pr, changed_files: files.length }, files);
  const graph = await load();
  assert.deepEqual(graph.links.map(l => [l.source, l.target]), [
    ['src/index.ts', 'common/index.ts'], ['src/index.ts', 'src/helper.ts'],
    ['src/python.py', 'src/inside.py'], ['src/python.py', 'src/pkg/tools.py'],
  ]);
});

test('uses preloaded snapshot source when available and excludes unchanged context nodes', async () => {
  const snapshot = JSON.parse(await readFile(new URL(
    '../public/pr-data/CodeGraphContext__CodeGraphContext__989.json', import.meta.url,
  )));
  const links = findPRImports(snapshot.nodes, snapshot.fileContents);
  assert.ok(links.some(l => l.source === 'website/src/App.tsx' && l.target === 'website/src/pages/Explore.tsx'));
  assert.ok(links.every(l => snapshot.files.includes(l.source) && snapshot.files.includes(l.target)));
  assert.equal(links.some(l => l.source === 'website/src/App.tsx' && l.target === 'website/api/v1/query.ts'), false);
});

test('loads UTF-8 source on demand using the displayed commit and escaped path', async t => {
  const path = 'src/a #?.ts';
  const fetch = mockAPI(t, pr, [file(path), file('image'), { ...file('gone'), status: 'removed' }],
    { encoding: 'base64', content: Buffer.from('café').toString('base64') },
    { encoding: 'base64', content: 'AA==' });
  const graph = await load();
  const { signal } = new AbortController();
  assert.equal(await fetchPRSource(graph, path, signal), 'café');
  assert.equal(fetch.mock.calls[2].arguments[0],
    `https://api.github.com/repos/org/repo/contents/src/a%20%23%3F.ts?ref=${pr.head.sha}`);
  await assert.rejects(fetchPRSource(graph, 'image', signal), /unavailable/);
  await assert.rejects(fetchPRSource(graph, 'gone', signal), /unavailable/);
  assert.equal(fetch.mock.callCount(), 4);
});

test('reports incomplete data, denied requests, missing PRs and cancellation', async t => {
  mockAPI(t, pr, [file('one.ts')], new Response('', { status: 429 }), new Response('', { status: 404 }));
  await assert.rejects(fetchGitHubPR('org', '../test', 1, new AbortController().signal), /Invalid/);
  await assert.rejects(load(), /incomplete/);
  await assert.rejects(load(), /rate limit/);
  await assert.rejects(load(), /public/);
  await assert.rejects(load(AbortSignal.abort()), { name: 'AbortError' });
});

const example = JSON.parse(await readFile(new URL(
  '../public/pr-data/requests-1385-revision.json', import.meta.url,
)));
const requests = (landing = false) => fetchReviewPR('psf','requests',1385,new AbortController().signal,landing);
const limited = () => new Response('', {status:403,headers:{
  'x-ratelimit-remaining':'0', 'x-ratelimit-reset':String(Math.floor(Date.now()/1000)+1200),
}});

test('landing example loads a pinned diff only and matches live data without consuming quota', async t => {
  const fetch = mockAPI(t,example,example.pr,example.files);
  const saved = await requests(true);
  assert.equal(fetch.mock.callCount(),1);
  assert.equal(fetch.mock.calls[0].arguments[0],'/pr-data/requests-1385-revision.json');
  assert.equal(saved.metadata.pinned,'example');
  const live = await requests();
  assert.equal(live.metadata.pinned,undefined);
  assert.equal(saved.metadata.commit,live.metadata.commit);
  assert.deepEqual(saved.nodes,live.nodes);
  assert.ok(saved.nodes.every(node=>node.type==='File' && node.gitDiff.includes('@@')));
});

test('a quota error on either request uses the labeled example without mixing revisions', async t => {
  mockAPI(t,limited(),example,pr,new Response('',{status:429}),example);
  for (const item of [await requests(),await requests()]) {
    assert.equal(item.metadata.pinned,'limit');
    assert.equal(item.metadata.commit,example.pr.head.sha);
    assert.equal(item.nodes.length,3);
    assert.equal(item.metadata.repo,'psf/requests');
  }
});

test('no substitution for other PRs, access errors, stale commits or aborted requests', async t => {
  const fetch=mockAPI(t, limited(),new Response('',{status:403}),limited(),{...example,pr});
  await assert.rejects(fetchReviewPR('psf','requests',1386,new AbortController().signal),/Try again after/);
  await assert.rejects(requests(),/denied access/);
  await assert.rejects(requests(),/did not match/);
  await assert.rejects(fetchReviewPR('psf','requests',1385,AbortSignal.abort(),true),{name:'AbortError'});
  assert.equal(fetch.mock.callCount(),4);
});
