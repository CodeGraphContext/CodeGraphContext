import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../src/lib/pr-impact.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { analyzeImpact } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
const fn = (id, name, file, line = 1, end = line, extra = {}) => ({
  id, type: 'Function', name: name.split('.').pop(), qualifiedName: name,
  file, line_number: line, end_line: end, ...extra,
});
const call = (source, target, line_number = 1, confidence = 'resolved') =>
  ({ source, target, line_number, type: 'CALLS', confidence });
const graph = (nodes = [], links = [], files = [...new Set(nodes.map(n => n.file))]) => ({ nodes, links, files });
const change = (file, gitDiff, extra = {}) =>
  ({ file, gitDiff, type: 'File', prZone: 'direct', status: 'modified', ...extra });
const pr = (...nodes) => ({ nodes });
const names = symbols => symbols.map(n => n.name);
const sequence = path => [...names(path.edges.map(e => e.from)), path.edges.at(-1).to.name];

test('traces unchanged callers and linked tests across files, retaining call evidence and avoiding cycles', () => {
  const nodes = [
    fn(10, 'Client.connect', 'client.py', 3, 8),
    fn(11, 'Client.send', 'client.py', 12, 21),
    fn(12, 'fetch', 'api.py', 2, 10),
    fn(13, 'test_fetch', 'tests/test_api.py'),
    fn(14, 'test_no_path', 'tests/test_api.py', 7),
    fn(15, 'helper', 'tests/test_api.py', 19),
    fn(16, 'wrong', 'other.py'),
  ];
  const edges = [
    call(11, 10, 17), call(11, 10, 20), call(12, 11, 5, 'inferred'),
    call(13, 12), call(11, 12), call(15, 11), call(10, 10),
    { ...call(16, 10), type: 'IMPORTS' }, call(18, 10),
  ];
  const data = pr(change('client.py', '@@ -8,5 +8,5 @@\n-old\n+new\n \n \n \n def send(self):'));
  const g = graph(nodes, edges);
  const result = analyzeImpact(data, g, g);
  assert.deepEqual(names(result.changed), ['Client.connect']);
  assert.deepEqual(names(result.callers), ['Client.send', 'fetch']);
  assert.deepEqual(names(result.tests), ['test_fetch']);
  assert.equal(result.paths.length, 3);
  assert.deepEqual(sequence(result.paths[0]), ['test_fetch', 'fetch', 'Client.send', 'Client.connect']);
  assert.equal(result.paths[0].edges[1].inferred, true);
  assert.equal(result.paths[0].edges[2].line, 17);
  assert.equal(result.notes.length, 0);
  assert.equal(result.addedEdges.length + result.removedEdges.length, 0);
});

test('maps each diff side to the innermost definition across hunks, including deletion-only edits and renames', () => {
  const base = graph([fn(1, 'outer', 'a.py', 1, 10), fn(2, 'inner', 'a.py', 3, 8), fn(3, 'other', 'a.py', 15, 22)]);
  const head = graph([fn(61, 'outer', 'b.py', 1, 9), fn(47, 'inner', 'b.py', 3, 7), fn(3, 'other', 'b.py', 14, 22)]);
  const patch = '@@ -4,2 +4 @@\n x\n-old\n\\ No newline at end of file\n@@ -19,0 +19 @@\n+new';
  const result = analyzeImpact(pr(change('b.py', patch, { previousFilename: 'a.py' })), head, base);
  assert.deepEqual(result.changed.map(n => [n.name, n.status, n.file, n.line]), [
    ['inner', 'modified', 'b.py', 3], ['other', 'modified', 'b.py', 14],
  ]);
});

test('matches qualified symbols across renames and compares relationships, not line positions or parser IDs', () => {
  const base = graph([fn(1, 'Client.send', 'a.py'), fn(2, 'Other.send', 'a.py', 4),
    fn(3, 'before', 'old.py'), fn(4, 'after', 'new.py')], [call(1, 3), call(2, 4)]);
  const head = graph([fn(9, 'Client.send', 'b.py'), fn(10, 'Other.send', 'b.py', 6),
    fn(4, 'before', 'old.py'), fn(3, 'after', 'new.py')], [call(9, 3), call(10, 3, 6)]);
  const result = analyzeImpact(pr(change('b.py', '@@ -1 +1 @@\n-a\n+b', { previousFilename: 'a.py' })), head, base);
  assert.deepEqual(names(result.changed), ['Client.send']);
  assert.deepEqual(result.addedEdges.map(e => [e.from.name, e.to.name]), [['Client.send', 'after']]);
  assert.deepEqual(result.removedEdges.map(e => [e.from.name, e.to.name]), [['Client.send', 'before']]);
  assert.equal(result.addedEdges[0].from.id, result.removedEdges[0].from.id);
  assert.equal(result.removedEdges[0].from.revision, 'base');
  assert.deepEqual(result.callers, []);
});

test('finds deleted targets from the base and never joins edges from separate graphs', () => {
  const base = graph([fn(1, 'retired', 'old.ts'), fn(2, 'call', 'shared.ts'),
    fn(3, 'unused', 'other.ts')], [call(2, 1)]);
  const head = graph([fn(4, 'call', 'shared.ts'), fn(5, 'unused', 'other.ts')], [call(5, 4)]);
  const result = analyzeImpact(pr(change('old.ts', undefined, { status: 'deleted' })), head, base);
  assert.deepEqual(result.changed.map(n => [n.name, n.status]), [['retired', 'deleted']]);
  assert.deepEqual(names(result.callers), ['call']);
  assert.equal(result.paths[0].revision, 'base');
  assert.equal(result.paths.length, 1);
  assert.deepEqual(sequence(result.paths[0]), ['call', 'retired']);
  assert.equal(result.removedEdges.length, 1);
});

test('distinguishes newly added tests with paths, changed but unrelated tests, and production functions', () => {
  const head = graph([fn(1, 'write', 'new.ts'), fn(2, 'read', 'new.ts'),
    fn(3, 'round trip', 'new.spec.ts', 1, 6, { isTest: true }),
    fn(4, 'unrelated', 'new.spec.ts', 7, 8, { isTest: true })], [call(3, 1), call(3, 2)]);
  const data = pr(change('new.ts', undefined, { status: 'added' }), change('new.spec.ts', undefined, { status: 'added' }));
  const result = analyzeImpact(data, head, graph());
  assert.equal(result.changed.length, 4);
  assert.ok(result.changed.every(n => n.status === 'added'));
  assert.deepEqual(names(result.tests), ['round trip']);
  assert.deepEqual(result.paths.map(sequence), [['round trip', 'write'], ['round trip', 'read']]);
  assert.equal(result.addedEdges.length, 2);
});

test('uses source hashes for omitted patches but does not turn missing source files into deletions or edge changes', () => {
  const data = pr(change('client.py', undefined));
  const base = graph([fn(1, 'send', 'client.py', 1, 4, { sourceHash: 1 }),
    fn(2, 'read', 'client.py', 6, 8, { sourceHash: 0 })], [call(2, 1)]);
  const head = graph([fn(2, 'send', 'client.py', 1, 5, { sourceHash: 2 }),
    fn(1, 'read', 'client.py', 7, 9, { sourceHash: 0 })], [call(1, 2)]);
  const result = analyzeImpact(data, head, base);
  assert.deepEqual(names(result.changed), ['send']);
  assert.deepEqual(names(result.callers), ['read']);
  const incomplete = analyzeImpact(data, graph(), base);
  assert.deepEqual(incomplete.changed, []);
  assert.deepEqual(incomplete.removedEdges, []);
  assert.match(incomplete.notes.join(' '), /one indexed revision/);
});

test('limits very deep paths explicitly, and suppresses graph deltas for truncated indexes', () => {
  const nodes = Array.from({ length: 12 }, (_, n) => fn(n, 'fn' + n, 'lib.py', n + 1));
  const g = graph(nodes, nodes.slice(1).map(n => call(n.id, n.id - 1)));
  const result = analyzeImpact(pr(change('lib.py', '@@ -1 +1 @@\n-x\n+y')), g, { ...g, links: [], truncated: true });
  assert.match(result.notes.join(' '), /indexing limit/);
  assert.match(result.notes.join(' '), /limit of 8 calls/);
  assert.equal(result.callers.length, 8);
  assert.deepEqual(result.addedEdges, []);
});

test('shows outbound context for an uncalled change without counting dependencies as upstream impact', () => {
  const g = graph([fn(1, 'sender', 'client.py'), ...Array.from({ length: 7 }, (_, i) => fn(i + 2, 'fn' + i, 'lib.py', i + 1))],
    Array.from({ length: 7 }, (_, i) => call(1, i + 2)));
  const result = analyzeImpact(pr(change('client.py', '@@ -1 +1 @@\n-x\n+y')), g, g);
  assert.equal(result.nearby.length, 6);
  assert.ok(result.nearby.every(e => e.from.name === 'sender' && e.from.revision === 'head'));
  assert.deepEqual([...result.callers, ...result.tests, ...result.paths, ...result.notes], []);
});

test('does not mark a high fanout caller partial when there is a representative path already', () => {
  const g = graph([fn(1, 'sender', 'client.py'), ...Array.from({ length: 6 }, (_, i) => fn(i + 2, 'fn' + i, 'lib.py', i + 1))],
    Array.from({ length: 6 }, (_, i) => call(1, i + 2)));
  const result = analyzeImpact(pr(change('lib.py', undefined, { status: 'added' })), g, graph([g.nodes[0]]));
  assert.equal(result.paths.length, 4);
  assert.deepEqual(names(result.callers), ['sender']);
  assert.deepEqual(result.notes, []);
});

test('preserves independent call paths before and after a helper extraction', () => {
  const base = graph([fn(1,'open','api.js'), fn(2,'run','run.js')], [call(2,1)]);
  const head = graph([...base.nodes,fn(3,'helper','api.js',3)], [call(2,1),call(1,3,1)]);
  const a = analyzeImpact(pr(change('api.js','@@ -1 +1,3 @@\n-old\n+new\n+\n+helper')),head,base);
  const now = a.paths.find(p=>p.edges.length===2);
  assert.deepEqual(sequence(now),['run','open','helper']);
  assert.deepEqual(sequence({edges:now.previous}),['run','open']);
  assert.ok(now.previous.every(e => e.from.revision === 'base' && e.to.revision === 'base'));
});

test('only comment lines disappear, including in mixed logic and comment diffs', () => {
  const base=graph([fn(1,'log','debug.go',1,3),fn(2,'run','debug.go',4,6),fn(3,'TestLog','debug_test.go',1,3,{isTest:true})],[call(3,1)]);
  const head={...base,commentLines:new Map([['debug.go',new Set([2])]])};
  const lint='@@ -1,0 +2 @@\n+  //nolint:gosec';
  const comment=analyzeImpact(pr(change('debug.go',lint)),head,base);
  assert.deepEqual(comment.commentOnly,['debug.go']);
  assert.equal(comment.changed.length+comment.tests.length+comment.paths.length,0);
  const mixed=analyzeImpact(pr(change('debug.go',lint+'\n@@ -4 +5 @@\n-old\n+new')),head,base);
  assert.deepEqual(names(mixed.changed),['run']);
  assert.equal(mixed.commentOnly,undefined);
});

test('a test may traverse helpers but the final destination must be production',()=>{
  const input=graph([fn(1,'TestDefault','tests/Example.cs',1,1,{isTest:true}),fn(2,'Run','tests/Example.cs',3),fn(3,'Apply','lib/Example.cs')],[call(1,2),call(2,3)]);
  const testEdit=change('tests/Example.cs','@@ -3 +3 @@\n-old\n+new');
  const helpers=analyzeImpact(pr(testEdit),input,input);
  assert.equal(helpers.tests.length,0);
  assert.equal(helpers.changed[0].testSupport,true);
  const both=analyzeImpact(pr(testEdit,change('lib/Example.cs','@@ -1 +1 @@\n-a\n+b')),input,input);
  assert.deepEqual(both.paths.map(sequence),[['TestDefault','Run','Apply']]);
  assert.equal(both.tests.length,1);
  assert.equal(both.callers.length,0);
});

test('overload identity does not depend on insertion order or a display suffix',()=>{
  const method=(id,type,overloaded)=>fn(id,'Store.Get'+(overloaded?'('+type+')':''),'store.cs',id,id,{
    signature:{name:'Store.Get',genericArity:0,parameters:[type],required:1}
  });
  const a=analyzeImpact(pr(change('store.cs','@@ -0,0 +1 @@\n+int Get(int id) {}')),
    graph([method(1,'int',true),method(2,'string',true)]), graph([method(1,'string',false)]));
  assert.deepEqual(a.changed.map(f=>[f.name,f.status]),[['Store.Get(int)','added']]);
});

test('pairs an unambiguous renamed move across files and keeps both revisions of the caller',()=>{
  const old='def measure(value):\n    return len(value.strip()) + 1';
  const next=old.replace('measure','width');
  const previous=graph([fn(1,'measure','old.py',1,2),fn(2,'run','main.py')],[call(2,1)]);
  const current=graph([fn(8,'width','new.py',1,2),fn(7,'run','main.py')],[call(7,8)]);
  const data=pr(change('old.py',undefined,{status:'deleted'}),change('new.py',undefined,{status:'added'}));
  const sources={base:[{path:'old.py',content:old}],head:[{path:'new.py',content:next}]};
  const result=analyzeImpact(data,current,previous,sources);
  assert.deepEqual(result.changed.map(f=>[f.name,f.status,f.movedFrom]),[
    ['width','modified',{name:'measure',file:'old.py',line:1}]
  ]);
  assert.deepEqual(result.addedEdges,[]);
  assert.deepEqual(result.removedEdges,[]);
  assert.equal(result.paths[0].previous[0].to.name,'measure');
  assert.equal(result.paths[0].edges[0].to.name,'width');
  const copies=graph([...current.nodes,fn(9,'clone','new.py',3,4)],current.links);
  const duplicated=analyzeImpact(data,copies,previous,{
    ...sources,head:[{path:'new.py',content:next+'\n'+next.replace('width','clone')}]
  });
  assert.equal(duplicated.changed.length,3);
  assert.ok(duplicated.changed.every(f=>!f.movedFrom));
});

test('receiver moves require matching call arguments and a matching body',()=>{
  const file='src/store.rs';
  const previous=graph([fn(1,'Host.route',file,2,2)]);
  const current=graph([fn(2,'Store.send',file,2,2)]);
  const old='fn route(&self, n: i32) { self.store.apply(n + 1); }';
  const next='fn send(&self, n: i32,) { self.apply(n + 1); }';
  const check=(args,body=next)=>analyzeImpact(pr(change(file,
    '@@ -1,2 +1,2 @@\n- self.route(n);\n+ self.store.send('+args+');\n-'+old+'\n+'+body)),current,previous,
    {base:[{path:file,content:'\n'+old}],head:[{path:file,content:'\n'+body}]});
  assert.equal(check('n').changed[0].movedFrom.name,'Host.route');
  assert.equal(check('m').changed.length,2);
  assert.equal(check('n',next.replace('n + 1','n + 2')).changed.length,2);
});

test('same enclosing C++ qualification is optional, while unrelated and ambiguous overloads stay distinct',()=>{
  const file='math.hpp', name='calc::scale';
  const method=(id,type)=>fn(id,name,file,id,id,{
    signature:{name,parameters:[type],genericArity:0,required:1}
  });
  const before=graph([method(1,'const calc::Unit&'),method(2,'int')]);
  const edit=pr(change(file,'@@ -1 +1 @@\n-old\n+new'));
  const compare=params=>analyzeImpact(edit,graph(params.map((type,i)=>method(i+1,type))),before);
  assert.deepEqual(compare(['const Unit&','int']).changed.map(n=>n.status),['modified']);
  assert.deepEqual(compare(['const external::Unit&','int']).changed.map(n=>n.status),['deleted','added']);
  assert.deepEqual(compare(['const Unit&','int','const Unit&']).changed.map(n=>n.status),['deleted','added','added']);
});

test('historical paths remain inspectable without counting a removed test at head',()=>{
  const base=graph([fn(1,'convert','lib.go'),fn(2,'TestOld','lib_test.go')],[call(2,1)]);
  const result=analyzeImpact(pr(change('lib.go',undefined,{status:'deleted'}),
    change('lib_test.go',undefined,{status:'deleted'})),graph(),base);
  assert.deepEqual(result.tests,[]);
  assert.equal(result.paths[0].revision,'base');
  assert.equal(result.paths[0].edges[0].from.status,'deleted');
});

test('type references and calls to type-only nodes do not count as execution',()=>{
  const types=graph([fn(1,'Model','model.ts',1,1,{typeOnly:true}),fn(2,'read','app.ts')],
    [call(2,1),{...call(2,1),type:'USES_TYPE'}]);
  const result=analyzeImpact(pr(change('model.ts','@@ -1 +1 @@\n-old\n+new')),types,types);
  assert.equal(result.changed[0].typeOnly,true);
  assert.deepEqual(result.paths,[]);
});
