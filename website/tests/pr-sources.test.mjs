import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import JSZip from 'jszip';
import ts from 'typescript';

const source = await readFile(new URL('../src/lib/pr-sources.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const js = outputText.replace('"jszip"', JSON.stringify(import.meta.resolve('jszip')));
const { loadPRSources, preimage, PR_SOURCE } = await import(
  'data:text/javascript;base64,' + Buffer.from(js).toString('base64')
);

const commit = 'a'.repeat(40), baseCommit = 'b'.repeat(40), mergeBase = 'c'.repeat(40);
const node = (file, props = {}) => ({ type: 'File', file, status: 'modified', ...props });
function load(nodes, metadata = {}, signal = new AbortController().signal) {
  return loadPRSources({ nodes, metadata: { repo: 'org/project', commit, baseCommit, ...metadata } }, signal, () => {});
}
async function archive(files, sha = commit) {
  const zip = new JSZip();
  for (const [path, content] of Object.entries(files)) zip.file('repo-root/' + path, content);
  return new Response(await zip.generateAsync({ type: 'uint8array', comment: sha }));
}

test('rebuilds validated multi-hunk originals and rejects stale or truncated patches', () => {
  const head = 'one\ntwo\nthree\nfour\nfive\n';
  const change = node('a.py', { additions: 2, deletions: 1,
    gitDiff: '@@ -1,2 +1,3 @@\n one\n+two\n three\n@@ -4 +5 @@\n-FIVE\n+five' });
  assert.equal(preimage(change, head), 'one\nthree\nfour\nFIVE\n');
  assert.equal(preimage(change, head.replace('two', 'other')), undefined);
  assert.equal(preimage({ ...change, additions: 3 }, head), undefined);
  assert.equal(preimage({ ...change, gitDiff: change.gitDiff.split('\n+five')[0] }, head), undefined);
  assert.equal(preimage(node('a.py', { additions: 0, deletions: 1,
    gitDiff: '@@ -1 +0,0 @@\n-old\n\\ No newline at end of file' }), ''), 'old');
});

test('reads pinned sources and tests, with deletion and rename preimages only', async t => {
  const files = { 'pkg/renamed.py': 'def f(): pass\n', 'tests/test_it.py': 'def test_it(): f()',
    'src/app.mts': '', 'src/index.cjs': 'f()', 'node_modules/dependency.js': 'ignored', 'LICENSE': 'ignored' };
  const fetcher = t.mock.method(globalThis, 'fetch', async (url, opts) => {
    assert.equal(url, '/api/github-zip/org/project/' + commit);
    assert.equal(opts.credentials, 'omit');
    return archive(files);
  });
  const { head, base, partial } = await load([
    node('pkg/renamed.py', { previousFilename: 'pkg/old.py', additions: 0, deletions: 0 }),
    node('gone.py', { status: 'deleted', additions: 0, deletions: 1, gitDiff: '@@ -1 +0,0 @@\n-gone' }),
    node('src/index.cjs', { status: 'added' }),
  ]);
  assert.equal(fetcher.mock.callCount(), 1);
  assert.deepEqual(head.map(f => f.path).sort(), ['pkg/renamed.py','src/app.mts','src/index.cjs','tests/test_it.py']);
  assert.deepEqual(base, [{path:'pkg/old.py',content:'def f(): pass\n'}, {path:'gone.py',content:'gone\n'}]);
  assert.equal(partial, false);
  for (const path of ['a.tsx','a.mts','a.mjs','a.cts','a.cjs']) assert.ok(PR_SOURCE.test(path));
});

test('uses the actual merge base for missing patches, never a moving branch', async t => {
  const urls = [];
  t.mock.method(globalThis, 'fetch', async url => {
    urls.push(url);
    if (url.startsWith('/api/')) return archive({'src/c #.py':'after'});
    if (url.includes('/compare/')) return Response.json({ merge_base_commit: { sha: mergeBase } });
    return new Response('before');
  });
  const result = await load([node('src/c #.py')]);
  assert.deepEqual(urls, ['/api/github-zip/org/project/' + commit,
    'https://api.github.com/repos/org/project/compare/' + baseCommit + '...' + commit + '?per_page=1',
    'https://raw.githubusercontent.com/org/project/' + mergeBase + '/src/c%20%23.py']);
  assert.equal(result.baseCommit, mergeBase);
  assert.equal(result.base[0].content, 'before');
});

test('limits oversized archives, falls back to a bounded selection including callers and tests', async t => {
  const tree = Array.from({length:90}, (_,i) => ({path:'unrelated/'+i+'.py',type:'blob',size:9}));
  tree.push({path:'tests/test_changed.py',type:'blob',size:9}, {path:'near/use.py',type:'blob',size:9});
  const raw = [];
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.startsWith('/api/')) return new Response('', {headers:{'content-length':String(30*1024*1024)}});
    if (url.includes('/git/trees/')) return Response.json({ tree });
    raw.push(url);
    return new Response('pass');
  });
  const result = await load([node('near/changed.py', {status:'added'})], {headRepo:'fork/project'});
  assert.ok(result.partial);
  assert.equal(raw.length, 72);
  assert.ok(raw.every(url => url.startsWith('https://raw.githubusercontent.com/fork/project/' + commit + '/')));
  assert.deepEqual(result.head.slice(0,3).map(f=>f.path), ['near/changed.py','tests/test_changed.py','near/use.py']);
  assert.match(result.notes[0], /72 of 93/);
});

test('declines shortened revisions, unsupported changes and cancelled work', async t => {
  const fetcher = t.mock.method(globalThis, 'fetch', async () => assert.fail());
  await assert.rejects(load([node('a.ts')], {commit:'1234567'}), /commit/);
  await assert.rejects(load([node('a.ts')], {repo:'org/..'}), /commit/);
  const result = await load([node('readme.md')]);
  assert.equal(result.head.length, 0);
  assert.ok(result.partial);
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(load([node('a.ts')], {}, controller.signal), {name:'AbortError'});
  assert.equal(fetcher.mock.callCount(), 0);
});
