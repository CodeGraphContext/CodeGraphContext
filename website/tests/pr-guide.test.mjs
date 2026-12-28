import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import ts from 'typescript';

const src = await readFile(new URL('../src/lib/pr-guide.ts',import.meta.url),'utf8');
const {outputText} = ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.ES2022,target:ts.ScriptTarget.ES2022}});
const {buildGuide} = await import('data:text/javascript;base64,'+Buffer.from(outputText).toString('base64'));
const fn = {id:'handler',name:'handler',file:'server.go',revision:'head',status:'modified',line:1,end:3};
const before = 'if _, ok := arg.(*Config); ok {';
const after = 'switch arg.(type) {\ncase Config, *Config:';
function entry(old=before, now=after, stale=false, target=fn) {
  const gitDiff = '@@ -1 +1,2 @@\n-' + old + '\n+' + now.replaceAll('\n','\n+');
  return buildGuide({nodes:[{file:fn.file,type:'File',gitDiff}]},{changed:[target],paths:[]},
    {head:[{path:fn.file,content:now}],base:[{path:fn.file,content:stale?'different':old}]});
}
test('explains a change from a pointer to both forms using the actual type and location',()=>{
  const {edits} = entry();
  assert.equal(edits[0].line,2);
  assert.match(edits[0].explanation,/Config passed by value/);
  assert.equal(edits[0].before,before);
});
test('ignores stale patches, test code and unrelated type switches',()=>{
  assert.equal(entry(before,after,true).edits.length,0);
  assert.equal(entry(before,after,false,{...fn,isTest:true}).edits.length,0);
  assert.doesNotMatch(entry(before,after.replaceAll('Config','Other')).edits[0].explanation,/passed by value/);
});
test('explains host parsing and does not attach an unrelated before snippet',()=>{
  const item = entry('host.partition(":")[0]', 'urlsplit(host_url).hostname or "localhost"').edits[0];
  assert.match(item.explanation,/fallback/);
  assert.equal(item.line,1);
  assert.doesNotMatch(entry('return x', 'return y').edits[0].explanation,/host/);
});

test('diff explanations require the same callback or fallback operation in the original source',()=>{
  function guide(file,before,after) {
    const node={...fn,file};
    const gitDiff='@@ -1 +1 @@\n-'+before+'\n+'+after;
    return buildGuide({nodes:[{file,type:'File',gitDiff}]},{changed:[node],paths:[]},
      {head:[{path:file,content:after}],base:[{path:file,content:before}]}).edits[0];
  }
  const bound=guide('plugin.js','on(req.fn)','on(req.fn.bind(this))');
  assert.match(bound.question,/two instances/);
  assert.equal(guide('plugin.js','on(req.old)','on(req.fn.bind(this))').question,undefined);
  const settings=guide('db.cs','Read(tx, timeout);','Read(tx ?? parent, timeout ?? limit);');
  assert.match(settings.question,/overrides only timeout/);
  assert.equal(guide('db.cs','Save(tx);','Read(tx ?? parent);').question,undefined);
});

test('comment-only guidance requires a complete diff, and linked workflows take priority over prose',()=>{
  const data={nodes:[{file:'log.go',type:'File',gitDiff:'@@ -1,0 +2 @@\n+//nolint:foo'}]};
  const result={changed:[],paths:[],commentOnly:['log.go']};
  const files={head:[],base:[]};
  assert.match(buildGuide(data,result,files).context.summary,/Only lint/);
  assert.equal(buildGuide(data,{...result,partial:true},files).context,undefined);
  data.nodes.push({file:'.github/workflows/windows.yml',type:'File'},
    {file:'features/links.feature',type:'File',gitDiff:'@@ -3 +3 @@\n-Then old\n+Then expect the link'});
  const context=buildGuide(data,result,files).context;
  assert.match(context.summary,/1 CI workflow/);
  assert.equal(context.evidence.line,3);
});

test('only recognized Rust library traits get the item and byte distinction',()=>{
  const pair={removedTrait:'Stream',retainedTrait:'http_body::Body',method:'size_hint',retained:{file:'lib.rs'}};
  const note=content=>buildGuide({nodes:[]},{changed:[],paths:[],traitChanges:[pair]},
    {head:[{path:'lib.rs',content}],base:[]}).traitNote;
  assert.match(note('use futures_core::{Stream, TryStream};'),/items.*bytes/);
  assert.equal(note('use internal::Stream;'),undefined);
});
