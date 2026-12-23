import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

async function loadRepoProvider() {
  try {
    return await import('../src/lib/repo-provider.ts');
  } catch {
    const { default: ts } = await import('typescript');
    const source = await readFile(new URL('../src/lib/repo-provider.ts', import.meta.url), 'utf8');
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
    });
    return await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
  }
}

const { getRawFileUrl, getCdnFileUrl } = await loadRepoProvider();

const githubRef = {
  provider: 'github',
  owner: 'acme',
  repo: 'demo',
  fullPath: 'acme/demo',
  host: 'github.com',
};

const gitlabRef = {
  provider: 'gitlab',
  owner: 'group/sub',
  repo: 'demo',
  fullPath: 'group/sub/demo',
  host: 'gitlab.com',
};

test('getRawFileUrl percent-encodes special characters in GitHub file paths and branches', () => {
  const url = getRawFileUrl(
    githubRef,
    'feature/v1#rc?1',
    'src/C#/file?v=1/100% done/my file.ts',
  );
  assert.equal(
    url,
    'https://raw.githubusercontent.com/acme/demo/feature/v1%23rc%3F1/src/C%23/file%3Fv%3D1/100%25%20done/my%20file.ts',
  );
  const parsed = new URL(url);
  assert.equal(parsed.hash, '');
  assert.equal(parsed.search, '');
});

test('getRawFileUrl percent-encodes special characters in GitLab file paths and branches', () => {
  const url = getRawFileUrl(
    gitlabRef,
    'release/2026#1',
    'packages/a#b/c?d/100% test.ts',
  );
  assert.equal(
    url,
    'https://gitlab.com/group/sub/demo/-/raw/release/2026%231/packages/a%23b/c%3Fd/100%25%20test.ts',
  );
  const parsed = new URL(url);
  assert.equal(parsed.hash, '');
  assert.equal(parsed.search, '');
});

test('getCdnFileUrl percent-encodes special characters in file paths and branches', () => {
  const url = getCdnFileUrl(
    githubRef,
    'feature/foo#1?x=2',
    'src/C#/file?v=1/100% done/my file.ts',
  );
  assert.equal(
    url,
    'https://cdn.jsdelivr.net/gh/acme/demo@feature%2Ffoo%231%3Fx%3D2/src/C%23/file%3Fv%3D1/100%25%20done/my%20file.ts',
  );
  const parsed = new URL(url);
  assert.equal(parsed.hash, '');
  assert.equal(parsed.search, '');
  assert.equal(getCdnFileUrl(gitlabRef, 'main', 'src/index.ts'), null);
});

test('getRawFileUrl and getCdnFileUrl preserve plain paths and branches', () => {
  assert.equal(
    getRawFileUrl(githubRef, 'main', 'src/lib/index.ts'),
    'https://raw.githubusercontent.com/acme/demo/main/src/lib/index.ts',
  );
  assert.equal(
    getCdnFileUrl(githubRef, 'main', 'src/lib/index.ts'),
    'https://cdn.jsdelivr.net/gh/acme/demo@main/src/lib/index.ts',
  );
});
