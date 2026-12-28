import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../src/lib/pr-report.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { createReport, reviewMarkdown, renderCardPng, restoreAddedFiles } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
);

async function snapshot(number) {
  const repo = number > 900 ? 'CodeGraphContext__CodeGraphContext' : 'sktime__sktime-mcp';
  const path = new URL(`../public/pr-data/${repo}__${number}.json`, import.meta.url);
  return JSON.parse(await readFile(path, 'utf8'));
}

test('CGC snapshots have only actual changed files and no fabricated metrics', async () => {
  for (const id of [982, 989]) {
    const data = await snapshot(id);
    assert.deepEqual(data.nodes.map(n => n.file).sort(), [...data.files].sort());
    assert.ok(data.nodes.every(n => n.complexityDelta == null && n.fileChurn == null));
    const report = createReport(data);
    assert.equal(report.additions, report.files.reduce((sum, file) => sum + file.additions, 0));
    assert.equal(report.deletions, report.files.reduce((sum, file) => sum + file.deletions, 0));
    assert.equal(report.partial, false);
  }
});

test('the card and Markdown surface a connection between large file changes', async () => {
  const data = await snapshot(989);
  const report = createReport(restoreAddedFiles(data));
  assert.equal(report.files[0].additions, 2672);
  assert.match(report.files[0].patch, /^@@ -0,0 \+1,2672 @@\n\+import/);
  data.fileContents[report.files[0].path] = 'incomplete';
  assert.ok(!createReport(restoreAddedFiles(data)).files[0].patch);
  assert.equal(report.files[0].name, 'PRReviewer.tsx');
  assert.equal(report.reviewPath.from.name, 'PRReviewerPage.tsx');
  assert.equal(report.reviewPath.to.name, report.files[0].name);
  assert.equal(report.reviewPath.type, 'imports');
  assert.equal(report.route, '/pr-reviewer/CodeGraphContext/CodeGraphContext/pull/989');
  const md = reviewMarkdown(report, 'https://cgc.codes' + report.route);
  assert.match(md, /11 files.*\+3262 −126.*921bb7da/);
  assert.match(md, /Review path.*PRReviewerPage.tsx.*imports.*PRReviewer.tsx/);
  assert.equal(md.match(/^- /gm).length, 3);
  assert.doesNotMatch(md, /@@|main_runner|risk|safe to/i);
});

test('symbol snapshots count each visible patch once and preserve caller direction', async () => {
  const report = createReport(await snapshot(334));
  assert.equal(report.fromPatches, true);
  assert.equal(report.additions, 34);
  assert.equal(report.files.length, 2);
  assert.equal(report.reviewPath.type, 'calls');
  assert.equal(report.reviewPath.to.name, 'list_jobs_tool');
  assert.match(reviewMarkdown(report, report.route), /visible patches only/);
  const partial = createReport(await snapshot(440));
  assert.equal(partial.files.find(f => f.path === 'README.md').additions, undefined);
});

test('a live report keeps GitHub totals and distinguishes partial and missing patches', async () => {
  const data = await snapshot(982);
  Object.assign(data.metadata, { source: 'github', changedFilesCount: 3010, additions: 5130 });
  Object.assign(data.nodes[0], { additions: 0, deletions: 0, previousFilename: 'openapi.ts' });
  const report = createReport(data);
  assert.equal(report.additions, 5130);
  assert.equal(report.files.at(-1).status, 'renamed');
  assert.equal(report.partial, true);
  assert.match(report.route, /\?live=1$/);
  assert.equal(report.reviewPath, undefined);
  const md = reviewMarkdown(report, report.route);
  assert.match(md, /3 of 3010 files loaded/);
  assert.doesNotMatch(md, /Review path|Saved snapshot/);
});

test('untrusted paths stay inside Markdown code spans and patches are excluded', async () => {
  const data = await snapshot(982);
  const path = 'src/file`\n@person | [example](url)\u202e.ts';
  data.files = [path];
  data.nodes = [{ file: path, id: path, name: path, gitDiff: '+secret-edit', prZone: 'direct' }];
  const report = createReport(data);
  const md = reviewMarkdown(report, report.route);
  assert.ok(md.includes('`` src/file` @person | [example](url) .ts ``'));
  assert.doesNotMatch(md, /secret-edit|^@person|\u202e/m);
});

test('PNG preparation removes duplicate namespace attributes before serialization', async t => {
  const removed = [];
  const copy = {
    removeAttribute: name => removed.push(name),
    querySelectorAll: selector => {
      assert.equal(selector, 'svg[xmlns]');
      return [{ removeAttribute: name => removed.push('icon-' + name) }];
    },
  };
  const input = { cloneNode: deep => { assert.equal(deep, true); return copy; } };
  t.mock.method(URL, 'createObjectURL', () => { throw new Error('SVG prepared'); });
  const previous = globalThis.XMLSerializer;
  try {
    globalThis.XMLSerializer = class {
      serializeToString(svg) {
        assert.equal(svg, copy);
        assert.deepEqual(removed, ['style', 'xmlns', 'icon-xmlns']);
        return '<svg/>';
      }
    };
    await assert.rejects(renderCardPng(input), /SVG prepared/);
  } finally {
    if (previous) globalThis.XMLSerializer = previous;
    else delete globalThis.XMLSerializer;
  }
});
