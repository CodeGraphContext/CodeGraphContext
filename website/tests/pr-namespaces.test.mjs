import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/pr-namespaces.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const { expandNamespaces } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));

const config = {
  path:"include/widget/options.h",
  content:[
    "#ifndef WIDGET_NAMESPACE", "#define WIDGET_NAMESPACE painter", "#endif",
    "#define WIDGET_NAMESPACE_BEGIN namespace WIDGET_NAMESPACE {",
    "#define WIDGET_NAMESPACE_END }",
  ].join("\n")
};
const bridge = {path:"include/widget/widget.hpp",content:'#include "./options.h"'};
const code = {path:"src/main.cc",content:[
  '#include <widget/widget.hpp>',"WIDGET_NAMESPACE_BEGIN","int count() { return 1; }",
  "WIDGET_NAMESPACE_END","void draw(WIDGET_NAMESPACE::Color c) {}"
].join("\n")};

test("repository default namespace wrappers restore scope without executing macros or shifting locations",()=>{
  const input=[config,bridge,code];
  const [options,header,expanded]=expandNamespaces(input);
  assert.equal(options,config);
  assert.equal(header,bridge);
  assert.deepEqual(expanded.content.split("\n"),[
    '#include <widget/widget.hpp>',"namespace painter {","int count() { return 1; }",
    "}","void draw(painter::Color c) {}"
  ]);
  assert.ok(code.content.includes("WIDGET_NAMESPACE_BEGIN"));
});

test("skip unbalanced, ambiguous, inaccessible or computed namespace wrappers",()=>{
  const skip=(overrides={},settings=config,other=[])=>{
    const candidate={...code,...overrides};
    assert.equal(expandNamespaces([settings,bridge,...other,candidate]).at(-1),candidate);
  };
  skip({content:code.content.replace("WIDGET_NAMESPACE_END","")});
  skip({content:code.content.split("\n").slice(1).join("\n")});
  skip({}, {...config,content:config.content+"\n#define WIDGET_NAMESPACE other"});
  skip({}, {...config,content:config.content.replace("painter","BUILD_NAME(v)")});
  skip({},config,[{path:"lib/widget/widget.hpp",content:""}]);
  skip({path:"foo.js"});
});

test("supports begin-first and literal namespace macros while preserving unrelated strings",()=>{
  const file={path:"src/graphics.hpp",content:[
    "#define BEGIN_LIB namespace ui {",
    "#define END_LIB }",
    "BEGIN_LIB",
    "int count() { return 2; }",
    "END_LIB",
  ].join("\n")};
  assert.match(expandNamespaces([file])[0].content,/\nnamespace ui \{\nint count/);
  const suffix='\nconst char *label = "WIDGET_NAMESPACE::Color"; // WIDGET_NAMESPACE::Label';
  const expanded = expandNamespaces([config,bridge,{...code,content:code.content+suffix}]).at(-1);
  assert.ok(expanded.content.endsWith(suffix));
  const invalid={...file,content:"END_LIB\n"+file.content};
  assert.equal(expandNamespaces([invalid])[0],invalid);
});
