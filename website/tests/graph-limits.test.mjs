import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../src/lib/graph-limits.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { GraphLimitTracker, describeGraphTruncation } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
);

test('an exact fit is not a truncated graph', () => {
  const tracker = new GraphLimitTracker();
  assert.equal(tracker.allowNode(0, 1), true);
  assert.equal(tracker.allowCallEdge(0, 1), true);
  assert.deepEqual(tracker.truncation, { nodes: false, callEdges: false });
  assert.equal(describeGraphTruncation(tracker.truncation), null);
});

test('dropped nodes are explicitly reported', () => {
  const tracker = new GraphLimitTracker();
  assert.equal(tracker.allowNode(5, 5), false);
  assert.deepEqual(tracker.truncation, { nodes: true, callEdges: false });
  assert.match(describeGraphTruncation(tracker.truncation), /node limit/);
});

test('call edge omissions are explicitly reported and cacheable', () => {
  const tracker = new GraphLimitTracker();
  assert.equal(tracker.allowCallEdge(5, 5), false);
  const restored = JSON.parse(JSON.stringify(tracker.truncation));
  assert.deepEqual(restored, { nodes: false, callEdges: true });
  assert.match(describeGraphTruncation(restored), /call relationship limit/);
  assert.match(describeGraphTruncation(restored), /pip install codegraphcontext/);
});

test('both limits can be reported and legacy bundles are unchanged', () => {
  const tracker = new GraphLimitTracker();
  tracker.allowNode(5, 5);
  tracker.allowCallEdge(5, 5);
  assert.match(describeGraphTruncation(tracker.truncation), /node and call relationship limit/);
  assert.equal(describeGraphTruncation(undefined), null);
});
