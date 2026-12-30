import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { Readable } from 'node:stream';
import { beforeEach, test } from 'node:test';
import JSZip from 'jszip';
import { loadHandler, response } from './load-handler.mjs';

const handler = await loadHandler('publish');

const HUB = 'https://huggingface.co';
const REGISTRY = 'codegraphcontext/registry';
const COMMIT = '0123456789abcdef0123456789abcdef01234567';
const OTHER = { repo: 'someone/else', version: 'main' };
const UPLOAD = { repo: 'o/r', version: '1.0.0', sha256: 'a'.repeat(64), size: 4 * 1024 * 1024 };

beforeEach(() => {
  process.env.HF_ADMIN_WRITE_TOKEN = 'test-write';
  for (const name of ['GITHUB_TOKEN', 'HF_REGISTRY_REPO']) delete process.env[name];
});

const manifest = (...bundles) => ({ 'manifest.json': JSON.stringify({ bundles, other: 1 }) });

/** Stands in for the registry, GitHub and the upload storage. Any other request fails the test. */
function fakeHub(files) {
  const hub = {
    files,
    head: 1,
    requests: [],
    commits: [],
    race: [], // called one by one, each right before a commit arrives
    fail: {}, // name of a request below -> function that answers or throws instead
    get sha() { return String(this.head).padStart(40, '0'); },
    get bundles() { return JSON.parse(this.files['manifest.json']).bundles; },
  };

  const answers = {
    github: () => Response.json({ private: false }),
    lfs: () => Response.json({ objects: [{ actions: { upload: { href: 'https://storage.invalid/upload', header: { 'x-a': 'b' } } } }] }),
    storage: () => new Response(),
    head: () => Response.json({ sha: hub.sha }),
    manifest: () => ('manifest.json' in hub.files ? new Response(hub.files['manifest.json']) : new Response('', { status: 404 })),
    tree: () => Response.json([...new Set(Object.keys(hub.files).map((name) => name.split('/')[0]))].map((path) => ({ path }))),
    commit: ({ method, headers, body }) => {
      hub.race.shift()?.();
      assert.equal(method, 'POST');
      assert.equal(headers['Content-Type'], 'application/x-ndjson');
      const [header, ...operations] = body.split('\n').map((line) => JSON.parse(line));
      assert.equal(header.key, 'header');
      assert.match(header.value.summary, /^Publish o\/r /);
      if (header.value.parentCommit !== hub.sha) return new Response('The branch was updated', { status: 412 });
      for (const { key, value } of operations) {
        hub.files[value.path] = key === 'file' ? Buffer.from(value.content, value.encoding).toString() : value;
      }
      hub.head += 1;
      hub.commits.push(operations);
      return Response.json({ success: true });
    },
  };

  const nameOf = (url) => ({
    'https://api.github.com/repos/o/r': 'github',
    'https://storage.invalid/upload': 'storage',
    [`${HUB}/datasets/${REGISTRY}.git/info/lfs/objects/batch`]: 'lfs',
    [`${HUB}/api/datasets/${REGISTRY}/revision/main`]: 'head',
    [`${HUB}/datasets/${REGISTRY}/raw/${hub.sha}/manifest.json`]: 'manifest',
    [`${HUB}/api/datasets/${REGISTRY}/tree/${hub.sha}`]: 'tree',
    [`${HUB}/api/datasets/${REGISTRY}/commit/main`]: 'commit',
  })[url];

  hub.fetch = async (url, init = {}) => {
    const name = nameOf(String(url));
    hub.requests.push({ name: name ?? String(url), init });
    assert.ok(name, `unexpected request: ${url}`);
    return (hub.fail[name] ?? answers[name])(init);
  };
  hub.requested = () => hub.requests.map(({ name }) => name);
  return hub;
}

async function send(t, hub, req) {
  t.mock.method(globalThis, 'fetch', hub.fetch);
  t.mock.method(globalThis, 'setTimeout', (callback) => { callback(); });
  t.mock.method(console, 'error', () => {});
  t.mock.method(console, 'warn', () => {});
  const res = response();
  await handler(req, res);
  t.mock.restoreAll();
  return res;
}

const post = (t, hub, stage, body) => send(t, hub, Object.assign(Readable.from([Buffer.from(JSON.stringify(body))]), {
  method: 'POST', query: {}, headers: { 'content-type': 'application/json', 'x-publish-stage': stage },
}));

async function postArchive(t, hub, query, metadata) {
  const zip = new JSZip();
  for (const name of ['nodes.jsonl', 'edges.jsonl']) zip.file(name, '');
  zip.file('metadata.json', JSON.stringify(metadata));
  const archive = await zip.generateAsync({ type: 'nodebuffer' });
  const req = Object.assign(Readable.from([archive]), { method: 'POST', query, headers: { 'content-type': 'application/octet-stream' } });
  return { archive, res: await send(t, hub, req) };
}

test('commits the bundle and its entry together and keeps everything else', async (t) => {
  const hub = fakeHub(manifest(OTHER, { repo: 'O/R', version: '1.0.0' }, { repo: 'o/r', version: '0.9' }));
  const res = await post(t, hub, 'commit', { ...UPLOAD, displaySize: 'anything' });
  assert.equal(res.statusCode, 200);
  assert.deepEqual(hub.bundles.map(({ repo, version }) => [repo, version]), [['someone/else', 'main'], ['o/r', '0.9'], ['o/r', '1.0.0']]);
  assert.equal(JSON.parse(hub.files['manifest.json']).other, 1);

  const path = 'bundles/o__r__main__1.0.0.cgc.base64';
  const { generated_at, ...entry } = hub.bundles.at(-1);
  assert.ok(Date.parse(generated_at));
  assert.deepEqual(entry, {
    name: 'r', repo: 'o/r', bundle_name: 'o__r__main__1.0.0.cgc.base64', version: '1.0.0', commit: '1.0.0', size: '3.00MB',
    download_url: `${HUB}/datasets/${REGISTRY}/resolve/main/${path}`, source: 'web-upload',
  });
  assert.equal(hub.commits.length, 1);
  assert.deepEqual(hub.commits[0].map(({ key }) => key), ['lfsFile', 'file']);
  assert.deepEqual(hub.files[path], { path, algo: 'sha256', oid: UPLOAD.sha256, size: UPLOAD.size });
});

test('starts a manifest only for a registry without one and without bundles', async (t) => {
  const hub = fakeHub({ 'README.md': '' });
  assert.equal((await post(t, hub, 'commit', UPLOAD)).statusCode, 200);
  assert.deepEqual(hub.bundles.map(({ repo }) => repo), ['o/r']);
});

const FAILURES = {
  401: () => new Response('', { status: 401 }),
  404: () => new Response('', { status: 404 }),
  429: () => new Response('', { status: 429 }),
  500: () => new Response('', { status: 500 }),
  'network error': () => { throw new TypeError('fetch failed'); },
  'web page': () => new Response('<html>'),
  'empty answer': () => new Response(''),
  'broken connection': () => new Response(new ReadableStream({ start: (stream) => stream.error(new Error('reset')) })),
  null: () => Response.json(null),
  'empty object': () => Response.json({}),
};

test('writes nothing when the registry cannot be read', async (t) => {
  for (const request of ['head', 'manifest', 'tree']) {
    for (const [failure, answer] of Object.entries(FAILURES)) {
      // The file list is only needed when there is no manifest
      const hub = fakeHub(request === 'tree' ? { 'README.md': '' } : manifest(OTHER));
      hub.fail[request] = answer;
      const res = await post(t, hub, 'commit', UPLOAD);
      assert.equal(res.statusCode, 503, `${request}: ${failure}`);
      assert.ok(hub.requested().includes(request) && !hub.requested().includes('commit'), `${request}: ${failure}`);
    }
  }
});

test('writes nothing when the manifest is damaged or missing next to bundles', async (t) => {
  const damaged = ['', '<html>', '[]', 'null', '1', '"bundles"', '{}', '{"bundles": null}', '{"bundles": {}}', '{"bundles": [', 'version https://git-lfs.github.com/spec/v1'];
  for (const files of [{ 'README.md': '', 'bundles/x.cgc.base64': '' }, ...damaged.map((content) => ({ 'manifest.json': content }))]) {
    const hub = fakeHub(files);
    assert.equal((await post(t, hub, 'commit', UPLOAD)).statusCode, 503, JSON.stringify(files));
    assert.ok(!hub.requested().includes('commit'), JSON.stringify(files));
  }
});

test('does not take part of the file list as proof that the registry is new', async (t) => {
  const hub = fakeHub({ 'README.md': '' });
  hub.fail.tree = () => Response.json([{ path: 'README.md' }], { headers: { link: `<${HUB}/next>; rel="next"` } });
  assert.equal((await post(t, hub, 'commit', UPLOAD)).statusCode, 503);
  assert.deepEqual(hub.commits, []);
});

test('keeps an entry that someone else adds meanwhile', async (t) => {
  const hub = fakeHub(manifest(OTHER));
  const added = [{ repo: 'web/upload', version: '1' }, { repo: 'weekly/job', version: 'main' }];
  hub.race = added.map((entry) => () => {
    Object.assign(hub.files, manifest(...hub.bundles, entry));
    hub.head += 1;
  });
  assert.equal((await post(t, hub, 'commit', UPLOAD)).statusCode, 200);
  assert.deepEqual(hub.bundles.map(({ repo }) => repo), ['someone/else', 'web/upload', 'weekly/job', 'o/r']);
  assert.equal(hub.commits.length, 1);
});

test('gives up when the registry keeps changing', async (t) => {
  const hub = fakeHub(manifest(OTHER));
  hub.race = Array.from({ length: 50 }, () => () => { hub.head += 1; });
  const res = await post(t, hub, 'commit', UPLOAD);
  assert.equal(res.statusCode, 503);
  assert.deepEqual(hub.bundles, [OTHER]);
  assert.equal(hub.requested().filter((name) => name === 'commit').length, 4);
});

test('does not repeat a commit that fails for another reason', async (t) => {
  for (const status of [400, 403, 409, 500]) {
    const hub = fakeHub(manifest(OTHER));
    hub.fail.commit = () => new Response('', { status });
    assert.equal((await post(t, hub, 'commit', UPLOAD)).statusCode, 500);
    assert.equal(hub.requested().filter((name) => name === 'commit').length, 1);
  }
});

const LABELS = ['', ' ', 'a b', 'a/b', '../a', '..', '.', '.a', '-a', '_a', 'a..b', 'a__b', 'a\nb', 'a%2fb', 'a?b', 'a#b', 'a\\b', 'a"b', '$(id)', 'ä', 'a'.repeat(101)];
const INVALID = {
  repo: [
    undefined, null, 5, {}, ['o/r'], '', 'o', 'o/', '/r', 'o/r/tree/main', 'o/..', 'o/.', '../r', 'o/r?x=1', 'o/r#x', 'o/r r', 'o/r\nx', 'o/%2e%2e',
    'https://github.com/o', 'https://gitlab.com/o/r', 'https://example.org/github.com/o/r', 'https://github.com.example/o/r', 'git@github.com:o/r.git', 'cgc/o__r',
  ],
  version: [undefined, null, 1, {}, ['1.0'], ...LABELS],
  sha256: [undefined, null, 1, {}, ['a'.repeat(64)], '', 'a'.repeat(63), 'a'.repeat(65), 'g'.repeat(64), 'A'.repeat(64), `${'a'.repeat(64)}\n`],
  size: [undefined, null, 0, -1, 1.5, '1', '1; x', [1], {}, true, 1e300, 512 * 1024 * 1024 + 1],
  bundleMetadata: [
    ...[1, {}, ['main'], true, ...LABELS.filter((label) => label && label !== 'a/b'), '/a', 'a/', 'a//b', 'a/../b', 'a/.b'].map((branch) => ({ branch })),
    ...[1, {}, [COMMIT], true, 'latest', '1.0.0', 'abc123', '../abc1234', 'abc1234\n', 'g'.repeat(40), `${COMMIT}0`].map((commit) => ({ commit })),
    ...[1, {}, ['1.0'], ...LABELS.filter(Boolean)].map((version) => ({ version })),
  ],
};

test('answers 400 to invalid input without any outgoing request', async (t) => {
  for (const stage of ['handshake', 'commit']) {
    const bodies = Object.entries(INVALID).flatMap(([field, values]) => values.map((value) => ({ ...UPLOAD, [field]: value })));
    const tooLong = { ...UPLOAD, repo: `${'o'.repeat(39)}/${'r'.repeat(100)}`, version: 'v'.repeat(100) };
    for (const body of [null, 1, 'text', [], {}, tooLong, ...bodies]) {
      const hub = fakeHub(manifest(OTHER));
      const res = await post(t, hub, stage, body);
      assert.equal(res.statusCode, 400, JSON.stringify(body));
      assert.deepEqual(hub.requests, [], JSON.stringify(body));
    }
  }
  for (const stage of ['', 'other', 'handshake,commit']) {
    assert.equal((await post(t, fakeHub(manifest()), stage, UPLOAD)).statusCode, 400);
  }
});

test('accepts the usual ways to write a repository, version, branch and commit', async (t) => {
  const cases = [
    [{ repo: ' https://github.com/o/r/ ', version: ' v2.0-rc.1 ' }, 'o__r__main__v2.0-rc.1', 'v2.0-rc.1'],
    [{ repo: 'github.com/o/r' }, 'o__r__main__1.0.0', '1.0.0'],
    [{ repo: 'https://www.github.com/o/r.git' }, 'o__r__main__1.0.0', '1.0.0'],
    [{ bundleMetadata: null }, 'o__r__main__1.0.0', '1.0.0'],
    [{ bundleMetadata: { version: '0123456' } }, 'o__r__main__0123456', '1.0.0'],
    [{ bundleMetadata: { branch: 'feature/new-api', commit: COMMIT } }, 'o__r__feature-new-api__0123456', '1.0.0'],
    [{ bundleMetadata: { branch: '', commit: 'abcdef01' } }, 'o__r__main__abcdef01', '1.0.0'],
  ];
  for (const [fields, name, version] of cases) {
    const hub = fakeHub(manifest(OTHER));
    const res = await post(t, hub, 'commit', { ...UPLOAD, ...fields });
    assert.equal(res.statusCode, 200, JSON.stringify(fields));
    const entry = hub.bundles.at(-1);
    assert.deepEqual([entry.repo, entry.bundle_name, entry.version], ['o/r', `${name}.cgc.base64`, version]);
  }
});

test('the handshake checks the repository and returns the upload address', async (t) => {
  const hub = fakeHub(manifest(OTHER));
  const res = await post(t, hub, 'handshake', UPLOAD);
  assert.deepEqual(res.payload, { success: true, uploadRequired: true, uploadUrl: 'https://storage.invalid/upload', uploadHeaders: { 'x-a': 'b' } });
  assert.deepEqual(hub.requested(), ['github', 'lfs']);
  assert.deepEqual(JSON.parse(hub.requests[1].init.body).objects, [{ oid: UPLOAD.sha256, size: UPLOAD.size }]);

  hub.fail.github = () => new Response('', { status: 404 });
  assert.equal((await post(t, hub, 'handshake', UPLOAD)).statusCode, 404);
});

test('a direct upload stores the archive and checks its metadata', async (t) => {
  const hub = fakeHub(manifest(OTHER));
  const query = { repo: 'o/r', version: '1.0.0' };
  const { archive, res } = await postArchive(t, hub, query, { branch: 'dev', commit: COMMIT });
  assert.equal(res.statusCode, 200);
  const content = archive.toString('base64');
  const stored = hub.requests.find(({ name }) => name === 'storage').init;
  assert.equal(stored.body.toString(), content);
  assert.deepEqual(hub.files['bundles/o__r__dev__0123456.cgc.base64'], {
    path: 'bundles/o__r__dev__0123456.cgc.base64', algo: 'sha256', oid: createHash('sha256').update(content).digest('hex'), size: content.length,
  });
  assert.deepEqual(hub.bundles.map(({ repo }) => repo), ['someone/else', 'o/r']);

  for (const metadata of INVALID.bundleMetadata) {
    const untouched = fakeHub(manifest(OTHER));
    assert.equal((await postArchive(t, untouched, query, metadata)).res.statusCode, 400, JSON.stringify(metadata));
    assert.deepEqual(untouched.requests, []);
  }
});
