import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';

const source = await readFile(new URL('../src/lib/pr-php-dispatch.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { enrichPHP } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'));

function sample(body, { header = 'namespace App;', access = 'public', duplicate = false } = {}) {
  const files = { 'src/Formatter.php': ['<?php', 'namespace App;', 'class Formatter {',
    access + ' function format($value) { return $value; }', '}'],
    'tests/FormatterTest.php': ['<?php', header, 'class FormatterTest extends TestCase {',
      'public function testFormat() {', ...body, '}', '}'],
  };
  if (duplicate) files['other/Formatter.php'] = files['src/Formatter.php'];
  const nodes = Object.keys(files).map((file,i) => ({
    type:'Function', file, id:i+1, line_number:4, end_line:files[file].length-1,
    name:i===1 ? 'testFormat' : 'format',
    qualifiedName:i===1 ? 'FormatterTest.testFormat' : 'Formatter.format',
  }));
  const graph = {nodes, links:[], files:Object.keys(files)};
  const sources = Object.entries(files).map(([path,lines]) => ({path,content:lines.join('\n')}));
  enrichPHP(graph, sources);
  enrichPHP(graph, sources);
  return graph.links;
}

test('fresh concrete PHP local resolves a single public method with the actual call line', () => {
  const links = sample(["$f = new Formatter('Y-m-d');", '/* comment', ' */', '$out = $f->format($record);']);
  assert.deepEqual(links, [{source:2,target:1,type:'CALLS',line_number:8,confidence:'inferred'}]);
  const header = 'namespace AppTests; use App\\Formatter as Writer;';
  for (const name of ['Writer', '\\App\\Formatter']) {
    assert.equal(sample(['$f = new '+name+'(); return $f->format($value);'], {header}).length,1);
  }
});

test('PHP ignores ambiguous owners, dynamic receivers, private methods and calls in examples', () => {
  const direct = ['$f = new Formatter();', '$f->format($value);'];
  for (const options of [
    {header:'namespace Other;'}, {header:'namespace App; use Other\\Formatter;'},
    {header:'namespace One; namespace App;'}, {header:'namespace App; use Other\\{Formatter};'},
    {header:'namespace App; class Helper {} use Other\\Formatter;'},
    {duplicate:true}, {access:'private'}, {access:'protected'}, {access:'public static'},
  ]) assert.deepEqual(sample(direct,options),[]);
  for (const body of [
    ['$f = new Formatter(); $f = other(); $f->format($value);'],
    ['$f = new Formatter(); $other->format($value);'],
    ['$f = new $class(); $f->format($value);'],
    ['$f = new Formatter(); $f->$method($value);'],
    ['if ($flag) $f = new Formatter(); $f->format($value);'],
    ['if ($flag) { $f = new Formatter(); } $f->format($value);'],
    ['$f = new Formatter(); (function ($f) { $f->format($value); })($other);'],
    ['// $f = new Formatter(); $f->format($value);'],
    ["$text = '; $f = new Formatter(); $f->format($value);';"],
    ['$text = <<<EXAMPLE', ...direct, 'EXAMPLE;'],
  ]) assert.deepEqual(sample(body),[],body.join('\n'));
});

test("PHP static facade paths stop at the declared factory contract", () => {
  const files = {
    "Factory.php": ["<?php namespace App;", "interface Factory {", "public function build(): string;", "}"],
    "Concrete.php": ["<?php namespace App;", "class Concrete implements Factory {", "public function build(): string { return 'done'; }", "}"],
    "Facade.php": [
      "<?php namespace App;", "use function method_exists;", "class Facade {",
      "public static function make(): Factory { return new Concrete(); }",
      "public static function run() {",
      " $helper = self::make();",
      " if (method_exists($helper, 'build')) {",
      "  return $helper->build();",
      " }", "}", "}"
    ],
    "Test.php": [
      "<?php namespace Specs;", "use App\\Facade as Runner;", "class Spec {",
      "public function testRun() {", " Runner::run();", "}", "}",
    ],
  };
  const node = (id, file, qualifiedName, start, end = start) => ({
    id, file, qualifiedName, name: qualifiedName.split(".").pop(), type: "Function", line_number:start, end_line:end,
  });
  const nodes = [
    node(1,"Factory.php","Factory.build",3), node(2,"Concrete.php","Concrete.build",3),
    node(3,"Facade.php","Facade.make",4), node(4,"Facade.php","Facade.run",5,10), node(5,"Test.php","Spec.testRun",4,6),
  ];
  const analyze = (from, to) => {
    const graph = { nodes, links:[], files:Object.keys(files) };
    enrichPHP(graph,Object.entries(files).map(([path, lines])=>({path,content:lines.join("\n").replace(from,to)})));
    return graph.links.map(edge=>[edge.source,edge.target,edge.line_number]);
  };
  assert.deepEqual(analyze(), [[4,3,6],[4,1,8],[5,4,5]]);
  for (const [before, after] of [
    [": Factory",": Other"],[": Factory",": ?Factory"],["$helper->","$unknown->"],["$helper->","$Helper->"],
    ["$helper = self::make();","$helper = self::make(); $helper = another();"],
    ["if (method_exists","$helper = new Other(); if (method_exists"],
  ]) assert.deepEqual(analyze(before,after),[[4,3,6],[5,4,5]],after);
  for (const [before, after] of [
    ["App\\Facade as","App\\Other as"],["Runner::run","$Runner::run"],["Runner::run();","'Runner::run();';"],
    ["Runner::run();", "function () { Runner::run(); };"],
    ["Runner::run();", "/* Runner::run(); */"],["Runner::run();","$x = fn() => Runner::run();"],
  ]) assert.deepEqual(analyze(before,after),[[4,3,6],[4,1,8]],after);
});
