import type { CodeGraph, CodeNode } from "./pr-impact-types";

type Source = { path: string; content: string };
type File = { lines: string[]; raw: string[]; nodes: CodeNode[] };
type Link = (from: CodeNode, to: CodeNode, line: number) => void;

function only<T>(items: T[]) { return items.length === 1 ? items[0] : undefined; }
function body(file: File, fn: CodeNode) {
  return file.lines.slice(fn.line_number! - 1, fn.end_line).join("\n");
}
function location(fn: CodeNode, content: string, offset: number) {
  return fn.line_number! + content.slice(0, offset).split("\n").length - 1;
}

// These edges require both an indexed declaration and a local receiver witness.
// They are possible dynamic paths. Never upgrade them to resolved static calls.
export function enrichDispatch(graph: CodeGraph, sources: Source[]) {
  const files = new Map<string, File>();
  for (const node of graph.nodes) {
    if (node.type !== "Function" || !node.line_number || !/\.(?:[cm]?js|java|cs)$/.test(node.file)) continue;
    if (!files.has(node.file)) files.set(node.file, { lines: [], raw: [], nodes: [] });
    files.get(node.file)!.nodes.push(node);
  }
  for (const { path, content } of sources) {
    const file = files.get(path);
    if (!file) continue;
    file.raw = content.split("\n");
    // Preserve lines and literal types, but never match calls in comments or strings.
    file.lines = content.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`/g,
      token => (token[0] === "/" ? " " : token[0].repeat(2)) + "\n".repeat(token.split("\n").length - 1)).split("\n");
  }
  for (const [key, file] of files) if (!file.lines.length) files.delete(key);
  const pairs = new Map(graph.links.filter(e => e.type === "CALLS").map(e => [e.source + ":" + e.target, e]));
  const link: Link = (from, to, line) => {
    const key = from.id + ":" + to.id;
    if (from === to) return;
    const existing = pairs.get(key);
    if (existing) {
      // A conditional may invoke the same callee at several locations.
      // Link to the caller's definition unless a single call site is known.
      if (existing.confidence === "inferred" && existing.line_number !== line) delete existing.line_number;
      return;
    }
    if (graph.links.length >= 90000) { graph.truncated = true; return; }
    graph.links.push({ source: from.id, target: to.id, line_number: line, type: "CALLS", confidence: "inferred" });
    pairs.set(key, graph.links[graph.links.length - 1]);
  };
  python(sources, graph, link);
  if (!files.size) return;
  javascript(files, graph, link);
  java(files, graph, link);
  csharp(files, graph, link);
}

// Resolve foo.call(this, ...) lexically. For object methods, follow an
// existing factory call and verify the property on the returned object.
function javascript(files: Map<string, File>, graph: CodeGraph, link: Link) {
  const byId = new Map(graph.nodes.map(n => [n.id, n]));
  const targets = new Map<string, CodeNode>();
  for (const edge of graph.links) {
    const fn = byId.get(edge.target);
    if (edge.type === "CALLS" && fn) targets.set([edge.source, edge.line_number, fn.name].join(":"), fn);
  }
  const exports = new Map<string, CodeNode[]>();
  const shortcuts = new Map<number, Map<string, CodeNode>>();
  for (const [path, file] of files) {
    if (!/\.[cm]?js$/.test(path)) continue;
    const aliases = new Map<string, CodeNode>();
    const roots = file.nodes.filter(n => n.name === n.qualifiedName);
    const spans = [...file.nodes].sort((a,b) => a.line_number! - b.line_number! || b.end_line! - a.end_line!);
    const active: CodeNode[] = [];
    let cursor = 0;
    for (const [i, line] of file.lines.entries()) {
      const output = /^\s*module\.exports\s*=\s*(\w+)\s*;?\s*$/.exec(line);
      if (output) {
        const fn = only(roots.filter(n => n.name === output[1]));
        if (fn) {
          const dir = path.slice(0, path.lastIndexOf("/") + 1);
          exports.set(dir, [...exports.get(dir) ?? [], fn]);
        }
      }
      const alias = /^\s*const\s+(\w+)\s*=\s*(\w+)\s*\(/.exec(line);
      const call = /^\s*(?:return\s+)?(?:(\w+)\.)?(\w+)\.call\(\s*this\b/.exec(line);
      if (!alias && !call) continue;
      while (cursor < spans.length && spans[cursor].line_number! <= i + 1) active.push(spans[cursor++]);
      while (active.length && active[active.length-1].end_line! < i + 1) active.pop();
      const owner = active[active.length-1];
      if (!owner?.qualifiedName) continue;
      if (alias) {
        const target = targets.get([owner.id, i + 1, alias[2]].join(":"));
        if (target) aliases.set(owner.qualifiedName + "." + alias[1], target);
        continue;
      }
      const scopes = owner.qualifiedName.split(".");
      const binding = call[1] || call[2];
      // Do not follow an outer binding when this callback accepts a
      // same-named parameter or shadows it with its own local declaration.
      const params = file.lines[owner.line_number! - 1].match(/\(([^)]*)\)/)?.[1];
      if (params && new RegExp("\\b" + binding + "\\b").test(params)) continue;
      while (scopes.length) {
        const scope = scopes.join(".");
        scopes.pop();
        const factory = call[1] ? aliases.get(scope + "." + call[1]) : undefined;
        if (call[1] && !factory) {
          const local = file.lines.slice(owner.line_number! - 1, i).join("\n");
          if (new RegExp("\\b(?:let|var|const)\\s+" + binding + "\\b").test(local)) break;
          continue;
        }
        const origin = factory ? files.get(factory.file) : file;
        if (!origin) break;
        const target = only(origin.nodes.filter(n => n.qualifiedName === (factory?.qualifiedName ?? scope) + "." + call[2]));
        if (!target) continue;
        if (factory) {
          const object = /\breturn\s*\{([\s\S]*?)\n\s*\}\s*;?\s*\n\s*(?:function\b|\})/.exec(body(origin, factory));
          if (!object || !new RegExp("^\\s*" + call[2] + "\\s*[,}]", "m").test(object[1] + "}")) break;
        }
        link(owner, target, i + 1);
        if (!factory) break;
        const property = /^\s*(\w+)\s*:\s*(?:async\s+)?function\s+(\w+)\s*\(/.exec(file.lines[owner.line_number! - 1]);
        const host = only(roots.filter(n => n.name === scope));
        if (!property || !host || owner.name !== property[2]) break;
        const before = file.lines.slice(host.line_number! - 1, owner.line_number! - 1).join("\n");
        const after = file.lines.slice(owner.end_line!, host.end_line).join("\n");
        const instance = [...before.matchAll(/\bconst\s+(\w+)\s*=\s*\{/g)].pop()?.[1];
        if (instance && new RegExp("^\\s*return\\s+" + instance + "[ \\t]*;?[ \\t]*$", "m").test(after)) {
          if (!shortcuts.has(host.id)) shortcuts.set(host.id, new Map());
          shortcuts.get(host.id)!.set(property[1], owner);
        }
        break;
      }
    }
  }
  if (!shortcuts.size) return;
  for (const [path, file] of files) {
    if (!/\.[cm]?js$/.test(path)) continue;
    const imports = new Map<string, CodeNode>();
    for (const [i,line] of file.lines.entries()) {
      if (!/^\s*const\s+\w+\s*=\s*require\(/.test(line)) continue;
      const match = /^\s*const\s+(\w+)\s*=\s*require\(['"](\.{1,2}(?:\/[-.\w]+)*)['"]\)/.exec(file.raw[i]);
      if (!match) continue;
      const parts = path.split("/").slice(0,-1);
      for (const part of match[2].split("/")) {
        if (part === "..") { if (!parts.length) { parts.push(".."); break; } parts.pop(); }
        else if (part !== ".") parts.push(part);
      }
      const dir = parts.length ? parts.join("/") + "/" : "";
      const fn = only((exports.get(dir) ?? []).filter(n => n.name.toLowerCase() === match[1].toLowerCase()));
      if (fn && shortcuts.has(fn.id) && (!files.has(dir + "index.js") || fn.file === dir + "index.js")) imports.set(match[1], fn);
    }
    if (!imports.size) continue;
    const tests = file.nodes.filter(fn => fn.isTest);
    for (const test of tests) {
      if (test.end_line! - test.line_number! > 1000) continue;
      const lines = file.lines.slice(test.line_number! - 1, test.end_line);
      // A subtest owns the callbacks inside its own function body.
      for (const nested of tests) {
        if (nested.line_number! > test.line_number! && nested.end_line! <= test.end_line!) {
          lines.fill("", nested.line_number! - test.line_number!, nested.end_line! - test.line_number! + 1);
        }
      }
      const source = lines.join("\n");
      if (source.length > 32000 || !source.includes(".register(")) continue;
      for (const [, variable, ctor] of source.matchAll(/\bconst\s+(\w+)\s*=\s*(\w+)\s*\(/g)) {
        const factory = imports.get(ctor);
        if (!factory || new RegExp("\\b(?:let|const|var|function)\\s+" + ctor + "\\b").test(source)) continue;
        // A registration callback's first parameter may be a scoped instance.
        // Require a matching forwarded method on the originating factory.
        const callback = new RegExp("\\b" + variable + "\\.register\\(\\s*(?:async\\s+)?(?:function\\s*)?\\((\\w+)(?:\\s*,[^)]*)?\\)\\s*(?:=>\\s*)?\\{\\s*\\1\\.(\\w+)\\s*\\(", "g");
        for (const hit of source.matchAll(callback)) {
          const method = shortcuts.get(factory.id)?.get(hit[2]);
          if (method) link(test, method, location(test, source, hit.index + hit[0].lastIndexOf(hit[2])));
        }
      }
    }
  }
}

// A shared Java method can invoke many different overrides. Only project its
// call through a subtype when a concrete receiver can be traced from the test.
// Skip the projection if another receiver already enters that same method.
function java(files: Map<string, File>, graph: CodeGraph, link: Link) {
  const classes = new Map<string, File[]>();
  const text = new Map<File, string>();
  for (const [path, file] of files) {
    if (!path.endsWith(".java")) continue;
    const source = file.lines.join("\n");
    text.set(file, source);
    for (const [, name] of source.matchAll(/\bclass\s+(\w+)/g)) classes.set(name, [...classes.get(name) ?? [], file]);
  }
  if (!text.size) return;
  const methods = (type: string, method: string) =>
    only(classes.get(type) ?? [])?.nodes.filter(n => (n.signature?.name ?? n.qualifiedName) === type + "." + method) ?? [];
  const sourceOf = (fn: CodeNode) => body(files.get(fn.file)!, fn);
  const signature = (fn: CodeNode) => fn.signature ? only(fn.signature.parameters) : new RegExp("\\b" + fn.name + "\\s*\\(\\s*(\\w+)\\s+\\w+\\s*\\)").exec(sourceOf(fn))?.[1];
  function inherits(child: string, parent: string) {
    for (let i=0; child && i<8; i++) {
      const unit = only(classes.get(child) ?? []);
      if (!unit) return false;
      child = new RegExp("\\bclass\\s+" + child + "(?:<[^>{}]+>)?\\s+extends\\s+(\\w+)").exec(text.get(unit)!)?.[1];
      if (child === parent) return true;
    }
    return false;
  }

  // Builder registration: match the same class literal at registration and
  // lookup, then inspect the instanceof branch selecting the concrete factory.
  function registered(file: File, test: string, binding: RegExpMatchArray) {
    const [, base, , receiver, lookup, key] = binding;
    const setup = file.nodes.filter(n => /@(Before|BeforeEach)\b/.test(file.lines[n.line_number! - 1]))
      .map(n => body(file, n)).join("\n");
    const scope = setup + "\n" + test;
    const declared = new RegExp("\\b(\\w+)\\s+" + receiver + "\\s*[;=]").exec(text.get(file)!)?.[1];
    if (!declared || !methods(declared, lookup).some(m => new RegExp("\\b" + base + "(?:<[^>]+>)?\\s+" + lookup + "\\(Class\\b").test(sourceOf(m)))) return;
    const register = new RegExp("\\b" + receiver + "\\s*=\\s*new\\s+(\\w+)\\(\\)\\s*\\.(\\w+)\\(\\s*" + key + "\\.class,\\s*(?:new\\s+(\\w+)|\\((\\w+))", "g");
    const match = only([...scope.matchAll(register)]);
    if (!match) return;
    const handler = only(methods(match[1], match[2]));
    if (!handler) return;
    const interfaces = match[3] ? new RegExp("\\bclass\\s+" + match[3] + "\\s+implements\\s+([^{]+)").exec(text.get(file)!)?.[1] : match[4];
    if (!interfaces) return;
    const candidates = new Set<string>();
    for (const [, guard, block] of sourceOf(handler).matchAll(/\bif\s*\(([^{};]+)\)\s*\{([^{}]+)\}/g)) {
      if (![...guard.matchAll(/\binstanceof\s+(\w+)/g)].some(m => new RegExp("\\b" + m[1] + "\\b").test(interfaces))) continue;
      for (const [, subtype, factory] of block.matchAll(/\b(\w+)\.(\w+)\(/g)) {
        const unit = only(classes.get(subtype) ?? []);
        if (unit && only(methods(subtype, factory)) && inherits(subtype, base) &&
            new RegExp("\\bnew\\s+" + subtype + "(?:<>)?\\s*\\(").test(text.get(unit)!)) candidates.add(subtype);
      }
    }
    return only([...candidates]);
  }

  type Step = { from: CodeNode; to: CodeNode; at: number };
  const paths: Step[][] = [];
  const choices = new Map<number, Set<number>>();
  const occupied = new Set(graph.links.filter(e => e.type === "CALLS").map(e => e.target));
  for (const file of text.keys()) for (const fn of file.nodes) {
    if (!fn.isTest) continue;
    const test = body(file, fn);
    if (test.length > 32000) continue;
    for (const binding of test.matchAll(/\b(\w+)(?:<[^;\n=]+>)?\s+(\w+)\s*=\s*(?:(\w+)\.(\w+)\((\w+)\.class\)|new\s+(\w+)\s*\()/g)) {
      const [, base, variable] = binding;
      if (!classes.has(base) || variable.length > 128 || base.length > 128) continue;
      const subtype = binding[6] || registered(file, test, binding);
      if (!subtype || !inherits(subtype, base)) continue;
      const tail = test.slice(binding.index + binding[0].length);
      if (new RegExp("\\b" + variable + "\\s*=[^=]").test(tail)) continue;
      for (const site of tail.matchAll(new RegExp("\\b" + variable + "\\.(\\w+)\\((\\w+|\"\")\\)", "g"))) {
        const arg = site[2] === '""' ? "String" : new RegExp("\\b(\\w+)\\s+" + site[2] + "\\s*=").exec(test)?.[1];
        const overloads = methods(base, site[1]);
        const entry = only(overloads.filter(m => arg && signature(m) === arg));
        if (!entry || methods(subtype, site[1]).length) continue;
        const steps = [{from:fn, to:entry, at:location(fn,test,binding.index + binding[0].length + site.index)}];
        let wrapper = entry;
        // A convenience overload can delegate to the other overload.
        const forwarded = new RegExp("\\breturn\\s+" + entry.name + "\\(new\\s+(\\w+)\\(").exec(sourceOf(entry));
        if (forwarded) {
          const target = only(overloads.filter(m => m !== entry && signature(m) && forwarded[1].endsWith(signature(m)!)));
          if (!target) continue;
          steps.push({ from:entry, to:target, at:location(entry,sourceOf(entry),forwarded.index) });
          wrapper = target;
        }
        const wrapperBody = sourceOf(wrapper);
        const invoke = /\breturn\s+(?:this\.)?(\w+)\((\w+)\)\s*;/.exec(wrapperBody);
        if (!invoke) continue;
        const declaration = only(methods(base, invoke[1]));
        const override = only(methods(subtype, invoke[1]));
        if (!declaration || !override || !signature(declaration) || signature(override) !== signature(declaration) ||
            !/\babstract\b/.test(sourceOf(declaration)) || !/@Override\b/.test(sourceOf(override))) continue;
        steps.push({ from:wrapper, to:override, at:location(wrapper,wrapperBody,invoke.index) });
        for (const step of steps.slice(1)) {
          if (!choices.has(step.from.id)) choices.set(step.from.id, new Set());
          choices.get(step.from.id)!.add(step.to.id);
        }
        paths.push(steps);
      }
    }
  }
  for (const path of paths) {
    if (path.slice(1).some(({from}) => choices.get(from.id)!.size !== 1 || occupied.has(from.id))) continue;
    for (const step of path) link(step.from, step.to, step.at);
  }
}

// Track typed C# receivers inside test lambdas. In particular, a self-typed
// base class can expose a factory returning its concrete type parameter.
function csharp(files: Map<string, File>, graph: CodeGraph, link: Link) {
  const methods = new Map<string, CodeNode[]>();
  for (const n of graph.nodes) {
    if (!n.signature || !n.file.endsWith(".cs")) continue;
    const name = n.signature.name;
    if (!methods.has(name)) methods.set(name, []);
    methods.get(name)!.push(n);
  }
  if (!methods.size) return;
  let next = graph.nodes.reduce((max,n) => Math.max(max,n.id), 0);
  const callbacks = new Map<string, CodeNode>();
  function invoke(source: string, receiver: string, type: string) {
    const call = new RegExp("\\b" + receiver + "\\.(\\w+)(?:<([\\w, ]+)>)?\\s*\\(").exec(source);
    if (!call) return;
    const arity = call[2]?.split(",").length ?? 0;
    const candidate = only((methods.get(type + "." + call[1]) ?? []).filter(n => n.signature.genericArity === arity));
    if (!candidate) return;
    let depth = 1, args = 0;
    const rest = source.slice(call.index + call[0].length);
    if (!/^\s*\)/.test(rest)) args++;
    for (const c of rest) {
      if (c === "(") depth++;
      if (c === ")" && --depth === 0) break;
      if (depth === 1 && c === ",") args++;
    }
    if (!depth && candidate.signature.required <= args && args <= candidate.signature.parameters.length) return candidate;
  }
  // A field declared with an interface type can have several implementations.
  // Require a single class-local initializer or unconditional constructor write,
  // and match the interface signature to the concrete public method.
  const owners = new Map<string, { kind: string; bases: string[] } | null>();
  for (const [path, file] of files) {
    if (!path.endsWith(".cs")) continue;
    for (const [, kind, type, bases] of file.lines.join("\n").matchAll(/\b(class|interface)\s+(\w+)(?:\s*:\s*(\w+(?:\s*,\s*\w+)*))?\s*\{/g)) {
      owners.set(type, owners.has(type) ? null : {kind, bases: bases?.trim().split(/\s*,\s*/) ?? []});
    }
  }
  function fieldCalls(file: File, text: string) {
    const [first, next] = text.matchAll(/\bclass\s+(\w+)/g);
    const cls = first?.[1];
    if (!cls || !owners.get(cls) || text.length > 256000 || /"""|@"/.test(file.raw.join("\n"))) return;
    const constructor = only(methods.get(cls + "." + cls) ?? []);
    const header = text.slice(first.index, next?.index);
    for (const field of header.matchAll(/\bprivate\s+(?:readonly\s+)?(\w+)\s+(\w+)\s*(?:=\s*new\s+(\w+)\s*\([^;{}]*\))?\s*;/g)) {
      const [, declared, receiver, init] = field;
      if (receiver.length > 128 || !owners.get(declared)) continue;
      const writes = new RegExp("\\b" + receiver + "\\s*(?:=(?!=|>)|\\?\\?=)|\\b(?:ref|out)\\s+" + receiver + "\\b", "g");
      if (!only([...text.matchAll(writes)])) continue;
      // Accept a direct statement in the constructor, never a conditional or
      // a field on some other object, and never infer from a different test.
      const ctor = constructor?.signature?.parameters.length === 0 && body(file, constructor);
      const assign = ctor ? new RegExp("^[^{]*\\{\\s*(?:this\\.)?" + receiver + "\\s*=\\s*new\\s+(\\w+)\\s*\\([^;{}]*\\)\\s*;").exec(ctor) : undefined;
      const type = init ?? assign?.[1];
      const impl = type && owners.get(type);
      if (!impl || impl.kind !== "class") continue;
      if (type !== declared && (owners.get(declared)?.kind !== "interface" || !impl.bases.includes(declared))) continue;
      const shadow = new RegExp("\\b" + receiver + "\\b(?!\\s*\\.)");
      const call = new RegExp("(?<![\\w.])(?:this\\.)?" + receiver + "\\.\\w+(?:<[\\w, ]+>)?\\s*\\(");
      for (const fn of file.nodes) {
        if (!fn.isTest || fn.signature?.name !== cls + "." + fn.name) continue;
        const source = body(file, fn);
        if (shadow.test(source)) continue;
        for (const [offset, line] of source.split("\n").entries()) {
          const site = call.exec(line);
          if (!site) continue;
          const expr = line.slice(site.index);
          const contract = invoke(expr, receiver, declared);
          const target = invoke(expr, receiver, type);
          if (!contract || !target || contract.signature.parameters.join(",") !== target.signature.parameters.join(",")) continue;
          if (methods.has(type + "." + declared + "." + target.name)) continue;
          const unit = files.get(target.file);
          if (unit && /\bpublic\b/.test(body(unit, target).split("{", 1)[0])) link(fn, target, fn.line_number! + offset);
        }
      }
    }
  }
  for (const [path, file] of files) {
    if (!path.endsWith(".cs") || !file.nodes.some(n => n.isTest)) continue;
    const text = file.lines.join("\n");
    fieldCalls(file, text);
    for (const fn of file.nodes.filter(n => n.isTest)) {
      const test = body(file,fn);
      for (const [, receiver, type, create] of test.matchAll(/\bvar\s+(\w+)\s*=\s*(\w+)\.(\w+)\(/g)) {
        const parent = new RegExp("\\bclass\\s+" + type + "\\s*:\\s*(\\w+)<" + type + ">\\s*\\{\\s*\\}").exec(text)?.[1];
        if (!parent || new RegExp("\\b" + receiver + "\\s*=[^=]").test(test.slice(test.indexOf(type + "." + create)))) continue;
        const factory = only(methods.get(parent + "." + create) ?? []);
        if (!factory) continue;
        const unit = files.get(factory.file);
        if (!unit) continue;
        const parameter = new RegExp("\\bclass\\s+" + parent + "<(\\w+)>").exec(unit.lines.join("\n"))?.[1];
        if (!parameter || !new RegExp("\\bstatic\\s+" + parameter + "\\s+" + create + "\\(").test(body(unit, factory))) continue;
        for (const [offset, line] of test.split("\n").entries()) {
          const target = invoke(line, receiver, parent);
          if (target) link(fn, target, fn.line_number! + offset);
        }

        // Require the data provider to enumerate this exact delegate table.
        // A single key lookup does not justify paths to every dictionary value.
        const provider = /\[MemberData\(nameof\((\w+)\)\)\]/.exec(test)?.[1];
        const lookup = new RegExp("\\b(\\w+)\\[(\\w+)\\]\\(\\s*" + receiver + "\\b").exec(test);
        if (!provider || !lookup || !new RegExp("\\bstring\\s+" + lookup[2] + "\\s*\\)").test(test)) continue;
        const table = lookup[1];
        const generator = only(file.nodes.filter(n => n.name === provider));
        const enumerate = new RegExp("\\bforeach\\s*\\(\\w+\\s+(\\w+)\\s+in\\s+" + table + "\\.Keys\\s*\\)\\s*\\{?\\s*\\w+\\.Add\\(\\1\\)");
        if (!generator || !enumerate.test(body(file, generator))) continue;
        const declaration = new RegExp("\\bDictionary<string,\\s*Func<" + type + ",[^;{}]+>>\\s+" + table + "\\s*=\\s*new\\(\\)\\s*\\{").exec(text);
        if (!declaration) continue;
        const first = text.slice(0,declaration.index + declaration[0].length).split("\n").length;
        for (let i=first; i<file.lines.length && i<first+100; i++) {
          const row = file.lines[i];
          if (/^\s*\}/.test(row)) break;
          const lambda = /^\s*\[""\]\s*=\s*(?:async\s+)?\((\w+),[^)]*\)\s*=>/.exec(row);
          const key = /^\s*\["([\w.-]+)"\]/.exec(file.raw[i])?.[1];
          if (!lambda || !key) continue;
          const target = invoke(row, lambda[1], parent);
          if (!target) continue;
          const name = table + '["' + key + '"]';
          const id = path + ":" + i;
          if (!callbacks.has(id)) {
            if (graph.nodes.length >= 70000) { graph.truncated = true; return; }
            const callback: CodeNode = { type: "Function", id: ++next, file:path, name, qualifiedName:name,
              isTest:false, testSupport:true, line_number:i+1, end_line:i+1 };
            callbacks.set(id, callback);
            graph.nodes.push(callback);
            link(callback, target, i+1);
          }
          link(fn, callbacks.get(id)!, location(fn,test,lookup.index));
        }
      }
    }
  }
}

// Resolve a test-local single-inheritance subclass to its imported base.
// The class name alone is not a receiver: require construction at the call
// site or a unique local initialized from that exact class in the same test.
function python(sources: Source[], graph: CodeGraph, link: Link) {
  const tests = new Map<string, CodeNode[]>();
  const methods = new Map<string, CodeNode[]>();
  for (const fn of graph.nodes) {
    if (fn.type !== "Function" || !fn.file.endsWith(".py") || !fn.line_number || !fn.end_line) continue;
    if (fn.isTest) {
      if (!tests.has(fn.file)) tests.set(fn.file, []);
      tests.get(fn.file)!.push(fn);
    } else if (fn.qualifiedName?.split(".").length === 2) {
      if (!methods.has(fn.qualifiedName)) methods.set(fn.qualifiedName, []);
      methods.get(fn.qualifiedName)!.push(fn);
    }
  }
  if (!tests.size) return;
  type Import = { module: string; name: string };
  type Module = { imports: Map<string, Import | null>; lines: string[] };
  const modules = new Map<string, Module>();
  const packages = new Map<string, Module | null>();
  for (const { path, content } of sources) {
    if (!tests.has(path) && !/(?:^|\/)__init__\.py$/.test(path)) continue;
    // Keep line numbers while excluding docstrings, comments and string examples.
    const text = content.replace(/#[^\n]*|"""(?:\\[\s\S]|(?!""")[^\\])*"""|'''(?:\\[\s\S]|(?!''')[^\\])*'''|"(?:\\[\s\S]|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n])*'/g,
      token => (token.startsWith("#") ? "" : "''") + "\n".repeat(token.split("\n").length - 1));
    const unit: Module = { imports:new Map(), lines:text.split("\n") };
    for (const [, scope, names] of text.matchAll(/^from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n]+)/gm)) {
      for (const item of names.replace(/[()]/g, "").split(",")) {
        const alias = /^(\w+)(?:\s+as\s+(\w+))?$/.exec(item.trim());
        if (!alias) continue;
        const key = alias[2] ?? alias[1];
        unit.imports.set(key, unit.imports.has(key) ? null : { module: scope.replace(/\./g, "/"), name: alias[1] });
      }
    }
    // Star imports and module-level rebindings defeat an otherwise unique import.
    if (/^from[ \t]+[\w.]+[ \t]+import[ \t]+\*/m.test(text)) unit.imports.clear();
    for (const [, declaration, name] of text.matchAll(/^(?:(?:class|def)\s+(\w+)|(?=\w+\s*=)(\w+))/gm)) {
      unit.imports.delete(declaration ?? name);
    }
    modules.set(path, unit);
    if (path.endsWith("/__init__.py")) {
      const key = path.slice(0, -"/__init__.py".length);
      packages.set(key, packages.has(key) ? null : unit);
    }
  }
  function target(base: Import, member: string) {
    const matches = (type: Import) => (methods.get(type.name + "." + member) ?? [])
      .filter(fn => ("/" + fn.file).endsWith("/" + type.module + ".py"));
    const packageUnit = only([...packages].filter(([path]) => ("/" + path).endsWith("/" + base.module)))?.[1];
    const exported = packageUnit?.imports.get(base.name);
    const declarations = matches(base);
    if (exported) {
      const module = exported.module.startsWith("/") ? base.module + exported.module : exported.module;
      declarations.push(...matches({...exported, module}));
    }
    return only(declarations);
  }
  for (const [path, functions] of tests) {
    const unit = modules.get(path);
    if (!unit?.imports.size) continue;
    for (const fn of functions) {
      if (fn.end_line! - fn.line_number! > 300) continue;
      const lines = unit.lines.slice(fn.line_number! - 1, fn.end_line);
      const code = lines.join("\n");
      if (code.length > 24000 || !code.includes("class ")) continue;
      const header = /^ *def\s+\w+\s*\(([^)]*)\)[^:]*:\s*$/m.exec(code);
      if (!header || /\b(?:exec|setattr|delattr)\s*\(/.test(code)) continue;
      for (const [i, line] of lines.entries()) {
        const cls = /^( *)class\s+(\w+)\s*\(\s*(\w+)\s*\)\s*:\s*$/.exec(line);
        if (!cls || cls[2].length > 128 || cls[3].length > 128 || lines[i-1]?.trim().startsWith("@")) continue;
        const [, indent, child, parent] = cls;
        const base = unit.imports.get(parent);
        if (!base || base.module.startsWith("/") || child === parent || new RegExp("\\b" + parent + "\\b").test(header[1])) continue;
        let end = i+1;
        while (end < lines.length && (!lines[end].trim() || lines[end].startsWith(indent + " "))) end++;
        const definition = lines.slice(i+1, end).join("\n");
        if (/\b(?:def\s+|__getattr__|__getattribute__)/.test(definition)) continue;
        const rest = lines.slice(end).join("\n");
        const shadow = new RegExp("\\b(?:(?:class|def|as|import)\\s+(?:" + child + "|" + parent + ")\\b|(?:" + child + "|" + parent + ")\\s*=)");
        if (shadow.test(lines.slice(0, i).join("\n")) || shadow.test(rest) || /\b(?:class|def|lambda)\b/.test(rest)) continue;
        if (new RegExp("\\b" + child + "\\b(?!\\s*\\()").test(rest)) continue;
        const creation = "(?<![.\\w])" + child + "\\s*\\([^()\\n]*\\)";
        const calls = new RegExp(creation + "\\s*\\.\\s*(\\w+)\\s*\\(", "g");
        const dispatch = (method: string, offset: number) => {
          if (method.length > 128 || new RegExp("\\b" + method + "\\s*[:=]").test(definition)) return;
          const callee = target(base, method);
          if (callee) link(fn, callee, fn.line_number! + end + rest.slice(0, offset).split("\n").length - 1);
        };
        for (const hit of rest.matchAll(calls)) dispatch(hit[1], hit.index);
        const assigned = new RegExp("^" + indent + "(\\w+)\\s*=\\s*" + creation + "[ \\t]*$", "gm");
        for (const hit of rest.matchAll(assigned)) {
          const name = hit[1];
          if (name.length > 128) continue;
          const tail = rest.slice(hit.index + hit[0].length);
          if (new RegExp("\\b" + name + "\\b(?!\\s*\\.\\w+\\s*\\()").test(tail)) continue;
          for (const call of tail.matchAll(new RegExp("(?<![.\\w])" + name + "\\.(\\w+)\\s*\\(", "g"))) {
            dispatch(call[1], hit.index + hit[0].length + call.index);
          }
        }
      }
    }
  }
}
