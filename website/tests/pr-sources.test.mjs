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

test('recovers export-ignored PR sources at the head SHA and reconstructs the old test', async t => {
  const urls = [];
  t.mock.method(globalThis, 'fetch', async (url, opts) => {
    urls.push(url);
    assert.equal(opts.credentials, 'omit');
    if (url.startsWith('/api/')) return archive({'src/Formatter.php':'current'});
    if (url.includes('/git/trees/')) return Response.json({tree:[]});
    return new Response(url.endsWith('Test.php') ? 'before\nafter\n' : 'new');
  });
  const added = {status:'added'};
  const result = await load([
    node('src/Formatter.php', added),
    node('tests/Format #1Test.php', { additions:1, deletions:0, gitDiff:'@@ -1 +1,2 @@\n before\n+after' }),
    node('src/Other.php', added),
    node('removed.php', {status:'deleted', additions:0, deletions:1, gitDiff:'@@ -1 +0,0 @@\n-old'}),
    node('../escape.php', added), node('notes.md', added),
  ], {headRepo:'fork/project'});
  assert.deepEqual(urls.sort(), [
    '/api/github-zip/org/project/' + commit,
    'https://api.github.com/repos/org/project/git/trees/' + commit + '?recursive=1',
    'https://raw.githubusercontent.com/fork/project/' + commit + '/src/Other.php',
    'https://raw.githubusercontent.com/fork/project/' + commit + '/tests/Format%20%231Test.php',
  ]);
  assert.equal(result.partial, false);
  assert.deepEqual(result.notes, []);
  assert.deepEqual(Object.fromEntries(result.head.map(f=>[f.path,f.content])), {
    'src/Formatter.php':'current', 'tests/Format #1Test.php':'before\nafter\n', 'src/Other.php':'new',
  });
  assert.deepEqual(result.base, [
    {path:'tests/Format #1Test.php',content:'before\n'}, {path:'removed.php',content:'old\n'},
  ]);
});

test('caps archive recovery requests and reserves room for missing tests', async t => {
  const urls = [];
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.startsWith('/api/')) return archive({'kept.py':'ok'});
    urls.push(url);
    return new Response('pass');
  });
  const paths = Array.from({length:90}, (_,i) => 'src/file' + i + '.py');
  paths.push('tests/test_new.py');
  const result = await load(paths.map(p => node(p, {status:'added'})), {headRepo:'bad/../path'});
  assert.equal(urls.length, 72);
  assert.ok(urls.every(url => url.startsWith('https://raw.githubusercontent.com/org/project/' + commit + '/')));
  assert.ok(result.head.some(f => f.path === 'tests/test_new.py'));
  assert.ok(result.head.some(f => f.path === 'kept.py'));
  assert.ok(result.partial);
  assert.match(result.notes.join(' '), /19 changed source files unavailable at the PR head/);
});

test('reports missing test files by revision and rejects unreadable recovery responses', async t => {
  const raw = [];
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.startsWith('/api/')) return archive({'main.py':'pass'});
    if (url.includes('/git/trees/')) return Response.json({tree:[]});
    if (url.includes('/compare/')) return Response.json({ merge_base_commit:{sha:mergeBase} });
    raw.push(url);
    if (url.endsWith('binary.py')) return new Response('a\0b');
    if (url.endsWith('large.py')) return new Response(new Uint8Array(384*1024+1).fill(97));
    if (url.endsWith('invalid.py')) return new Response(new Uint8Array([255]));
    return new Response('gone', { status:404 });
  });
  const result = await load([
    node('tests/test_gone.py'), node('tests/binary.py', {status:'added'}),
    node('large.py', {status:'added'}), node('invalid.py', {status:'added'}),
  ]);
  assert.ok(result.partial);
  assert.equal(raw.length, 5);
  assert.equal(raw.at(-1), 'https://raw.githubusercontent.com/org/project/' + mergeBase + '/tests/test_gone.py');
  assert.deepEqual(result.head,[{path:'main.py',content:'pass'}]);
  assert.match(result.notes.join(' '), /4 changed source files unavailable at the PR head \(2 test files\)/);
  assert.match(result.notes.join(' '), /1 changed source file unavailable at the merge base \(1 test file\)/);
});

test('cancellation during a missing source request aborts the analysis', async t => {
  const controller = new AbortController();
  t.mock.method(globalThis, 'fetch', async (url, opts) => {
    if (url.startsWith('/api/')) return archive({'main.py':'pass'});
    controller.abort();
    opts.signal.throwIfAborted();
  });
  await assert.rejects(load([node('test_main.py')], {}, controller.signal), {name:'AbortError'});
});

test('uses the actual merge base for missing patches, never a moving branch', async t => {
  const urls = [];
  t.mock.method(globalThis, 'fetch', async url => {
    urls.push(url);
    if (url.startsWith('/api/')) return archive({'src/c #.py':'after'});
    if (url.includes('/git/trees/')) return Response.json({tree:[]});
    if (url.includes('/compare/')) return Response.json({ merge_base_commit: { sha: mergeBase } });
    return new Response('before');
  });
  const result = await load([node('src/c #.py')]);
  assert.deepEqual(urls, ['/api/github-zip/org/project/' + commit,
    'https://api.github.com/repos/org/project/git/trees/' + commit + '?recursive=1',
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

test('checks the same commit for absent test trees and prioritizes callers of contracts within the download cap', async t => {
  const paths = Array.from({length:30}, (_,i) => 'spec/misc'+i+'.php');
  paths.push('spec/WidgetTest.php','spec/WidgetFactoryTest.php','../tests/out.php','spec/build/skip.php','spec/wrong.py');
  const requests = [];
  t.mock.method(globalThis,'fetch',async url=>{
    if (url.startsWith('/api/')) return archive({'src/WidgetFactoryInterface.php':'interface','src/attest.php':'value','.gitattributes':new Uint8Array([255])});
    if (url.includes('/git/trees/')) {
      assert.ok(url.endsWith('/git/trees/'+commit+'?recursive=1'));
      return Response.json({tree:paths.map(path=>({type:'blob',path,size:10}))});
    }
    requests.push(url);
    return new Response('test');
  });
  const r = await load([node('src/WidgetFactoryInterface.php',{status:'added'})]);
  assert.deepEqual(r.recoveredTests,{found:32,loaded:16});
  assert.ok(r.partial);
  assert.match(r.notes.join(' '),/16 of 32/);
  assert.equal(requests.length,16);
  for (const path of ['WidgetTest.php','WidgetFactoryTest.php'])
    assert.ok(requests.includes('https://raw.githubusercontent.com/org/project/'+commit+'/spec/'+path));
});

test('checks explicit export exclusions with other tests present and warns if the tree is unavailable',async t=>{
  t.mock.method(globalThis,'fetch',async url=>{
    if (url.startsWith('/api/')) return archive({'src/job.py':'x','spec/test_one.py':'test','.gitattributes':'/tests/ export-ignore'});
    return new Response('',{status:403});
  });
  const r = await load([node('src/job.py',{status:'added'})]);
  assert.ok(r.partial);
  assert.match(r.notes.join(' '), /excluded from the archive/);
  assert.equal(r.head.length,2);
});

test('accepts local root TypeScript aliases with JSON comments but never follows paths or extends', async t => {
  const opts = {paths:{'@package/*':['./src/*.ts']}};
  const config = JSON.stringify({compilerOptions:opts}).replace('{"compilerOptions"','{/* a */ "compilerOptions"');
  let tree = {'tsconfig.json':config,'src/name.ts':'type A = string','tests/a.ts':'x'};
  t.mock.method(globalThis,'fetch',async url=>{
    assert.ok(url.startsWith('/api/'));
    return archive(tree);
  });
  const run = async () => (await load([node('src/name.ts',{status:'added'})])).typePaths;
  assert.deepEqual({...await run()},{'@package/*':'src/*.ts'});
  for (const invalid of [['../private'], ['one','two']]) {
    tree['tsconfig.json'] = JSON.stringify({compilerOptions:{paths:{...opts.paths,'@package/special':invalid}}});
    assert.equal(await run(),undefined);
  }
  tree['tsconfig.json'] = config;
  tree['nested/tsconfig.json'] = config;
  assert.deepEqual((await load([node('src/name.ts',{status:'added'})])).typePathExclusions,['nested/']);
  tree = {'tsconfig.json':JSON.stringify({extends:'elsewhere',compilerOptions:opts}),'tests/a.ts':'test','src/name.ts':'a'};
  assert.equal(await run(),undefined);
});
