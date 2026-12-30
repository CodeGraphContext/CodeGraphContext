import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import {
  __resetSecurityStateForTests, isValidEmail, parseGitHubRepoUrl,
} from '../server/security.js';
import { findNewestBundle } from '../server/registry.js';
import { loadHandler, response } from './load-handler.mjs';

const handler = await loadHandler('trigger-bundle');

const VALID_URLS = [
  ['https://github.com/psf/requests', 'psf', 'requests'],
  ['https://github.com/psf/requests/', 'psf', 'requests'],
  ['https://github.com/psf/requests.git', 'psf', 'requests'],
  ['https://github.com/psf/requests.git/', 'psf', 'requests'],
  ['http://www.github.com/psf/requests', 'psf', 'requests'],
  ['https://github.com/Org-1/foo_bar.js', 'Org-1', 'foo_bar.js'],
  // `.git` is only a suffix when it ends the name
  ['https://github.com/octocat/octocat.github.io', 'octocat', 'octocat.github.io'],
  ['https://github.com/octocat/.github', 'octocat', '.github'],
];

const INVALID_URLS = [
  // fragments and query strings
  'https://github.com/o/r#readme', 'https://github.com/o/r#$(id)', 'https://github.com/o/r?tab=readme',
  'https://github.com/o/r?x=`id`', 'https://github.com/o/r/#', 'https://github.com/o#x/r',
  // whitespace and newlines
  'https://github.com/o/r r', 'https://github.com/o /r', 'https://github.com/o/r\tx',
  'https://github.com/o/r\nx', 'https://github.com/o/r\r\nx=y', 'https://github.com/o/r\u2028x', 'https://github.com/o/r\0',
  // shell syntax
  'https://github.com/o/$(id)', 'https://github.com/$(id)/r', 'https://github.com/o/`id`', 'https://github.com/o/r`id`',
  'https://github.com/o/${HOME}', 'https://github.com/o/$HOME', 'https://github.com/o/r";id;"', "https://github.com/o/r'",
  'https://github.com/o/r;id', 'https://github.com/o/r|id', 'https://github.com/o/r&id', 'https://github.com/o/r>x', 'https://github.com/o/r\\',
  // anything that is not exactly owner/repo on github.com
  'https://github.com/o', 'https://github.com/o/', 'https://github.com/o/r/tree/main', 'https://github.com/o/r//',
  'https://github.com//r', 'https://github.com/o/..', 'https://github.com/o/.', 'https://github.com/o/.git', 'https://github.com/o/r.git.git',
  'https://github.com/-o/r', 'https://github.com/o_x/r', 'https://github.com/o/r%20x', 'https://github.com/ö/r',
  `https://github.com/${'o'.repeat(40)}/r`, `https://github.com/o/${'r'.repeat(101)}`,
  'https://github.com.example/o/r', 'https://user@github.com/o/r', 'https://gitlab.com/o/r', 'xhttps://github.com/o/r',
  'github.com/o/r', 'git@github.com:o/r.git', 'javascript:https://github.com/o/r',
];

const INVALID_EMAILS = [
  'a', 'a@b', '@b.co', 'a@.co', 'a@b.co,c@d.co', 'a@b.co c@d.co', 'a@b.co\nBcc: c@d.co', 'Name <a@b.co>',
  '$(id)@b.co', '`id`@b.co', 'a@$(id).co', '"a"@b.co', 'a@b.co#x', '-a@b.co', `${'a'.repeat(65)}@b.co`,
  { toString: () => 'a@b.co' }, ['a@b.co'], 1, true,
];

beforeEach(() => {
  __resetSecurityStateForTests();
  process.env.GITHUB_TOKEN = 'test-token';
  for (const name of ['GITHUB_REPOSITORY', 'BUNDLE_TRIGGER_API_KEY', 'BUNDLE_TRIGGER_ALLOWED_ORIGINS', 'HF_REGISTRY_REPO']) {
    delete process.env[name];
  }
});

/** Runs the handler with every outgoing request mocked; nothing reaches the network. */
async function post(t, body, bundles) {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url, init = {}) => {
    requests.push({ url: String(url), method: init.method ?? 'GET', body: init.body });
    if (init.method === 'POST') return new Response(null, { status: 204 });
    if (String(url).includes('/runs?')) return Response.json({ workflow_runs: [{ id: 7, html_url: 'https://example.invalid/7' }] });
    if (String(url).includes('huggingface.co')) return bundles ? Response.json({ bundles }) : new Response('', { status: 404 });
    return Response.json({ size: 1024 });
  });
  t.mock.method(globalThis, 'setTimeout', (callback) => { callback(); });
  t.mock.method(console, 'log', () => {});
  const res = response();
  // A fresh address per call keeps the per-IP rate limit out of the way
  const headers = { 'content-type': 'application/json', 'x-forwarded-for': `test-${Math.random()}` };
  await handler({ method: 'POST', headers, body }, res);
  t.mock.restoreAll();
  const dispatches = requests.filter(({ method }) => method === 'POST');
  return { res, requests, inputs: dispatches.map(({ body: sent }) => JSON.parse(sent).inputs) };
}

test('parses repository URLs and rebuilds a canonical one', () => {
  for (const [url, owner, repo] of VALID_URLS) {
    assert.deepEqual(parseGitHubRepoUrl(url), { owner, repo, url: `https://github.com/${owner}/${repo}` }, url);
  }
});

test('rejects everything that is not exactly a repository URL', () => {
  const surrounded = [' https://github.com/o/r', 'https://github.com/o/r ', 'https://github.com/o/r\n', '\nhttps://github.com/o/r'];
  for (const url of [...INVALID_URLS, ...surrounded, '', null, undefined, 1, {}, ['https://github.com/o/r']]) {
    assert.equal(parseGitHubRepoUrl(url), null, JSON.stringify(url));
  }
});

test('accepts one plain email address only', () => {
  for (const email of ['a@b.co', 'first.last+tag@mail.example.org', 'x_y%z@a-b.example']) {
    assert.equal(isValidEmail(email), true, email);
  }
  for (const email of [...INVALID_EMAILS, '', `a@${'b'.repeat(63)}.${'c'.repeat(63)}.${'d'.repeat(63)}.${'e'.repeat(63)}.co`]) {
    assert.equal(isValidEmail(email), false, JSON.stringify(email));
  }
});

test('answers 400 to invalid input without any outgoing request', async (t) => {
  const bodies = [
    undefined, {}, { repoUrl: 5 }, { repoUrl: ['https://github.com/o/r'] },
    ...INVALID_URLS.filter((url) => url.trim() === url).map((repoUrl) => ({ repoUrl })),
    ...INVALID_EMAILS.map((email) => ({ repoUrl: 'https://github.com/o/r', email })),
  ];
  for (const body of bodies) {
    const { res, requests } = await post(t, body);
    assert.equal(res.statusCode, 400, JSON.stringify(body));
    assert.deepEqual(requests, [], JSON.stringify(body));
  }
});

test('dispatches only the rebuilt URL and validated values', async (t) => {
  for (const [url, owner, repo] of VALID_URLS) {
    __resetSecurityStateForTests();
    const { res, inputs } = await post(t, { repoUrl: ` ${url}\n`, email: ' a@b.co ' });
    assert.equal(res.statusCode, 202, url);
    assert.deepEqual(inputs, [{
      repo_url: `https://github.com/${owner}/${repo}`, repo_owner: owner, repo_name: repo, email: 'a@b.co',
    }], url);
  }
});

test('treats a missing or empty email as no notification', async (t) => {
  for (const email of [undefined, null, '', '  ']) {
    __resetSecurityStateForTests();
    const { res, inputs } = await post(t, { repoUrl: 'https://github.com/o/r', email });
    assert.equal(res.statusCode, 202);
    assert.equal(inputs[0].email, '');
  }
});

const MANIFEST_URL = 'https://huggingface.co/datasets/codegraphcontext/registry/raw/main/manifest.json';
const PUBLISHED = { repo: 'o/r', download_url: 'https://example.invalid/bundle' };

test('returns a bundle that is already in the registry instead of building it again', async (t) => {
  const { res, requests, inputs } = await post(t, { repoUrl: 'https://github.com/o/r' }, [PUBLISHED]);
  assert.equal(res.statusCode, 200);
  assert.equal(res.payload.download_url, PUBLISHED.download_url);
  assert.deepEqual(inputs, []);
  assert.equal(requests.at(-1).url, MANIFEST_URL);
});

test('bundle-status looks in the same registry', async (t) => {
  const urls = [];
  t.mock.method(globalThis, 'fetch', async (url) => { urls.push(String(url)); return Response.json({ bundles: [PUBLISHED] }); });
  const res = response();
  await (await loadHandler('bundle-status'))({ query: { repo: 'o/r' } }, res);
  assert.equal(res.payload.status, 'ready');
  assert.deepEqual(urls, [MANIFEST_URL]);
});

test('the newest bundle wins when a repository has several', async (t) => {
  const old = { repo: 'o/r', generated_at: '2026-05-27T10:00:00.000Z', download_url: 'old' };
  const newest = { repo: 'o/r', generated_at: '2026-12-28T03:17:00Z', download_url: 'newest' };
  const bundles = [{ repo: 'o/r', download_url: 'undated' }, old, newest, { ...old }, { ...newest, repo: 'o/other', download_url: 'other' }];
  const { res } = await post(t, { repoUrl: 'https://github.com/o/r' }, bundles);
  assert.equal(res.payload.download_url, 'newest');
  assert.equal(findNewestBundle({ bundles }, 'o/none'), undefined);
  assert.equal(findNewestBundle({}, 'o/r'), undefined);
});

test('bundle-status accepts digits only as a run ID', async (t) => {
  const handleStatus = await loadHandler('bundle-status');
  const urls = [];
  t.mock.method(globalThis, 'fetch', async (url) => { urls.push(String(url)); return Response.json({ status: 'queued' }); });
  const invalid = ['1/../../../user', '../1', '1?x=1', '1#x', '%31', ' 1', '1\n', '-1', '1.0', '1e3', 'abc', '\u0661', '1'.repeat(21), ['1'], { a: '1' }];
  for (const run_id of invalid) {
    for (const repo of [undefined, 'o/r']) {
      const res = response();
      await handleStatus({ query: { run_id, repo } }, res);
      assert.equal(res.statusCode, 400, JSON.stringify(run_id));
    }
  }
  assert.deepEqual(urls, []);

  const res = response();
  await handleStatus({ query: { run_id: '12345678901' } }, res);
  assert.equal(res.payload.status, 'queued');
  assert.deepEqual(urls, ['https://api.github.com/repos/CodeGraphContext/CodeGraphContext/actions/runs/12345678901']);
});
