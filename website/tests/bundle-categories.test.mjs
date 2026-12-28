import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const list = await readFile(new URL('../src/data/popular-repos.json', import.meta.url), 'utf8');
const source = (await readFile(new URL('../src/lib/bundle-categories.ts', import.meta.url), 'utf8'))
  .replace("import popularRepos from '../data/popular-repos.json';", `const popularRepos = ${list};`);
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { matchesBundleCategory, POPULAR_REPOS } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

// The only two sources /api/bundles returns.
const bundles = [
  { repo: 'django/django', source: 'server-indexed' },
  { repo: 'Pandas-Dev/pandas', source: 'web-upload' },
  { repo: 'someone/side-project', source: 'web-upload' },
];
const show = (category) => bundles.filter(b => matchesBundleCategory(b, category)).map(b => b.repo);

test('every registry tab matches bundles in the live manifest format', () => {
  assert.equal(show('all').length, 3);
  assert.deepEqual(show('popular'), ['django/django', 'Pandas-Dev/pandas']);
  assert.deepEqual(show('server-indexed'), ['django/django']);
  assert.deepEqual(show('community'), ['Pandas-Dev/pandas', 'someone/side-project']);
});

test('incomplete manifest entries do not throw', () => {
  assert.equal(matchesBundleCategory({}, 'popular'), false);
  assert.equal(matchesBundleCategory({}, 'community'), true);
});

test('a renamed repository keeps the bundles published under its old name', () => {
  for (const repo of ['react/react', 'facebook/react']) assert.equal(matchesBundleCategory({ repo }, 'popular'), true);
});

test('popular repositories are unique owner/name pairs', () => {
  const names = POPULAR_REPOS.flatMap(({ repo, formerly = [] }) => [repo, ...formerly]);
  assert.equal(new Set(names.map(name => name.toLowerCase())).size, names.length);
  for (const name of names) assert.match(name, /^[\w.-]+\/[\w.-]+$/);
});
