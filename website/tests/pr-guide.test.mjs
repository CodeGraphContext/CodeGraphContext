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
