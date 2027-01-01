import test from 'node:test';
import assert from 'node:assert/strict';
import { parse } from './parse-worker.mjs';

/** The links of one type as [source, target], a node being `File.java:name:line` or its file. */
async function links(sources, type = 'CALLS', options = {}) {
  const graph = await parse(sources, { prAnalysis: false, indexVariables: false, ...options });
  const nodes = new Map(graph.nodes.map(n => [n.id, n]));
  const label = id => {
    const { type: kind, file, name, line_number } = nodes.get(id);
    return kind === 'File' ? file : `${file}:${name}:${line_number}`;
  };
  return Array.from(graph.links).filter(l => l.type === type).map(l => `${label(l.source)} -> ${label(l.target)}`).sort();
}

const ENGINE = `package car;
public class Engine {
  void start() {}
  void start(int gear) {}
  void start(String key) {}
  Part part() { return new Part(); }
}`;
const PART = `package car;
public class Part {
  void start() {}
}`;

test('a method is found by the class of its receiver, not by its name', async () => {
  assert.deepEqual(await links({
    'Engine.java': ENGINE, 'Part.java': PART,
    'Car.java': `package car;
public class Car {
  private final Engine engine = new Engine();
  void drive(Part spare) {
    spare.start();
    engine.start();
    engine.part().start();
    unknown.start();
  }
}`,
  }), [
    'Car.java -> Engine.java:Engine:2',
    'Car.java:drive:4 -> Engine.java:part:6',
    'Car.java:drive:4 -> Engine.java:start:3',
    'Car.java:drive:4 -> Part.java:start:3',
    'Engine.java:part:6 -> Part.java:Part:2',
  ]);
});

test('an overload is chosen by the types of the arguments', async () => {
  const call = async argument => (await links({
    'Engine.java': ENGINE, 'Part.java': PART,
    'Car.java': `package car;
class Car {
  static final String KEY = "k";
  void drive(Engine e, Object any) { e.start(${argument}); }
}`,
  })).filter(l => l.startsWith('Car.java'));
  assert.deepEqual(await call('2'), ['Car.java:drive:4 -> Engine.java:start:4']);
  assert.deepEqual(await call('KEY + 1'), ['Car.java:drive:4 -> Engine.java:start:5']);
  assert.deepEqual(await call('"k".length()'), ['Car.java:drive:4 -> Engine.java:start:4']);
  assert.deepEqual(await call('missing()'), [], 'nothing is guessed when the type is unknown');
});

test('imports decide between classes of the same name', async () => {
  assert.deepEqual(await links({
    'a/Util.java': 'package a;\npublic class Util { public static void run() {} }',
    'b/Util.java': 'package b;\npublic class Util { public static void run() {} }',
    'c/Main.java': 'package c;\nimport b.Util;\nclass Main { Main() { Util.run(); } }',
    'c/Static.java': 'package c;\nimport static a.Util.run;\nclass Static { void go() { run(); } }',
  }), ['c/Main.java:Main:3 -> b/Util.java:run:2', 'c/Static.java:go:3 -> a/Util.java:run:2']);
});

const SHAPES = {
  'Shape.java': 'interface Shape<T> { double area(); }',
  'Circle.java': 'class Circle implements Shape<String> { public double area() { return 1; } }',
  'Square.java': 'class Square extends Circle { public double area() { return super.area(); } }',
  'Use.java': 'class Use { double of(Shape<?> s) { return s.area(); } }',
};

test('a call on an interface also links to the implementations it may run', async () => {
  const expected = [
    'Use.java:of:1 -> Circle.java:area:1', 'Use.java:of:1 -> Shape.java:area:1', 'Use.java:of:1 -> Square.java:area:1',
  ];
  const all = await links(SHAPES);
  assert.deepEqual(all.filter(l => l.startsWith('Use.java')), expected);
  assert.ok(all.includes('Square.java:area:1 -> Circle.java:area:1'));
  // Under a limit, the links that are certain are kept.
  assert.deepEqual(await links(SHAPES, 'CALLS', { maxEdges: 2 }),
    ['Square.java:area:1 -> Circle.java:area:1', 'Use.java:of:1 -> Shape.java:area:1']);
});

test('supertypes are linked with their type arguments left out', async () => {
  assert.deepEqual(await links(SHAPES, 'INHERITS'),
    ['Circle.java:Circle:1 -> Shape.java:Shape:1', 'Square.java:Square:1 -> Circle.java:Circle:1']);
});

test('records, constructors and annotations are in the graph', async () => {
  const graph = await parse({
    'Point.java': 'record Point(int x) { Point { check(x); } static void check(int v) {} }\n@interface Marker {}',
  }, { prAnalysis: false });
  const kinds = Array.from(graph.nodes).filter(n => n.line_number).map(n => `${n.type} ${n.name}`);
  assert.deepEqual(kinds.sort(), ['Annotation Marker', 'Function Point', 'Function check', 'Record Point']);
});

test('a call in another language is not linked to a Java method of the same name', async () => {
  assert.deepEqual(await links({
    'Engine.java': ENGINE, 'Part.java': PART,
    'app.js': 'import { start } from "./lib";\nfunction main() { start(); part(); }',
    'lib.js': 'export function start() {}',
  }).then(all => all.filter(l => l.startsWith('app.js'))), ['app.js -> lib.js:start:1']);
});
