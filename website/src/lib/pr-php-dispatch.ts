import type { CodeGraph, CodeNode } from "./pr-impact-types";

type Unit = { prefix: string; aliases: Map<string, string>; lines: string[] };

// Only handle single, unbracketed namespaces and simple class imports.
// Keep source line numbers while excluding quoted examples and comments.
function phpUnit(source: string): Unit | undefined {
  if (/<<<|\?>(?!\s*$)/.test(source)) return;
  const clean = source.replace(/\/\*[\s\S]*?(?:\*\/|$)|\/\/[^\n]*|#(?!\[)[^\n]*|"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|\x60(?:\\[\s\S]|[^\x60\\])*\x60/g,
    token => (/^[/#]/.test(token) ? " " : "''") + "\n".repeat(token.split("\n").length - 1))
    .replace(/^\s*<\?php\b/i, token => token.slice(0,-5));
  const ns = clean.match(/\bnamespace\s+([\w\\]+)\s*;/i);
  if ((clean.match(/\bnamespace\b/gi)?.length ?? 0) !== (ns ? 1 : 0)) return;
  const aliases = new Map<string, string>();
  const declaration = clean.replace(/\buse\s+(?:function|const)\s+[^;]*;/gi, value => " ".repeat(value.length))
    .search(/\b(?:class|interface|trait|enum|function)\s+\w+/i);
  for (const clause of clean.matchAll(/\buse\s+([\\\w][^;]*);/gi)) {
    // Trait composition and imports after a declaration require more scope
    // information. Do not apply such aliases to the whole file.
    if (declaration >= 0 && clause.index > declaration) return;
    if (/^(?:function|const)\s+/i.test(clause[1])) continue; // separate import tables
    const imported = /^\\?([\w\\]+)(?:\s+as\s+(\w+))?$/i.exec(clause[1].trim());
    if (!imported) return;
    const name = (imported[2] ?? imported[1].split("\\").pop()!).toLowerCase();
    if (aliases.has(name)) return;
    aliases.set(name, imported[1].toLowerCase());
  }
  return {prefix: ns ? ns[1].toLowerCase() + "\\" : "", aliases, lines: clean.split("\n")};
}

function concrete(type: string, file: Unit) {
  const name = type.toLowerCase();
  if (name.startsWith("\\")) return name.slice(1);
  if (name.includes("\\") || /^(?:self|static|parent|class)$/.test(name)) return;
  return file.aliases.get(name) ?? file.prefix + name;
}

/** Resolve explicit class imports, freshly constructed locals, and typed
 * factory results. An interface method is a contract, never a guessed
 * concrete implementation. */
export function enrichPHP(graph: CodeGraph, sources: { path: string; content: string }[]): void {
  const nodes = graph.nodes.filter(fn => fn.type === "Function" && fn.line_number && /\.php$/i.test(fn.file));
  if (!nodes.length) return;
  const files = new Map<string, Unit>();
  const classes = new Map<string, string | null>();
  for (const { path, content } of sources) {
    if (!/\.php$/i.test(path)) continue;
    const file = phpUnit(content);
    if (!file) continue;
    files.set(path, file);
    for (const line of file.lines) {
      for (const decl of line.matchAll(/\b(?:class|interface)\s+(\w+)\b/gi)) {
        const type = file.prefix + decl[1].toLowerCase();
        classes.set(type, classes.has(type) ? null : path);
      }
    }
  }
  const methods = new Map<string, CodeNode | null>();
  const statics = new Map<string, CodeNode | null>();
  const returns = new Map<CodeNode, string>();
  for (const fn of nodes) {
    const file = files.get(fn.file);
    const parts = fn.qualifiedName?.split(".");
    if (!file || parts?.length !== 2) continue;
    const type = file.prefix + parts[0].toLowerCase();
    if (classes.get(type) !== fn.file) continue;
    const line = file.lines[fn.line_number! - 1];
    const decl = /(?:^|[{};])\s*(?:final\s+)?public\s+(?:final\s+)?(static\s+)?function\s+(\w+)\s*\(/i.exec(line);
    if (decl?.[2] !== fn.name) continue;
    const key = type + "::" + fn.name.toLowerCase();
    const index = decl[1] ? statics : methods;
    index.set(key, index.has(key) ? null : fn);
    if (decl[1]) {
      const header = file.lines.slice(fn.line_number! - 1, Math.min(fn.end_line!, fn.line_number! + 10)).join("\n").split("{", 1)[0];
      const result = /\)\s*:\s*([\\\w]+)\s*$/.exec(header);
      const type = result && concrete(result[1], file);
      if (type && classes.get(type)) returns.set(fn, type);
    }
  }
  const pairs = new Set(graph.links.filter(e => e.type === "CALLS").map(e => e.source + ":" + e.target));
  for (const fn of nodes) {
    const file = files.get(fn.file);
    const start = fn.line_number!;
    if (!file || !fn.end_line || fn.end_line - start > 400) continue;
    const body = file.lines.slice(start - 1, fn.end_line).join("\n");
    if (body.length > 24000 || !body.includes("->") && !body.includes("::")) continue;
    const decl = /\bfunction\s+(\w+)\s*\(/i.exec(body);
    if (!decl || decl[1] !== fn.name) continue;
    const open = body.indexOf("{", decl.index);
    if (open < 0) continue;
    const link = (to: CodeNode | undefined | null, at: number) => {
      if (!to || to.id === fn.id) return;
      const key = fn.id + ":" + to.id;
      if (pairs.has(key)) return;
      if (graph.links.length >= 90000) { graph.truncated = true; return; }
      const line = start + body.slice(0, at).split("\n").length - 1;
      graph.links.push({source:fn.id, target:to.id, line_number:line, type:"CALLS", confidence:"inferred"});
      pairs.add(key);
    };
    const owner = fn.qualifiedName?.split(".");
    const local = owner?.length === 2 ? file.prefix + owner[0].toLowerCase() : undefined;
    const code = body.slice(open + 1);
    if (/\b(?:function|fn|class)\s*[\w&]*\s*[({]/i.test(code)) continue;
    for (const hit of code.matchAll(/(?<![\w$\\>:])([\\\w]+)\s*::\s*(\w+)\s*\(/g)) {
      const type = hit[1].toLowerCase() === "self" ? local : concrete(hit[1], file);
      if (type) link(statics.get(type + "::" + hit[2].toLowerCase()), open + 1 + hit.index + hit[0].lastIndexOf(hit[2]));
    }
    // A local bound by a typed static factory can call the declared contract.
    // No intermediate writes, aliases, closures or unrelated guards.
    const delegate = /^\s*(\$\w+)\s*=\s*self::(\w+)\(\s*\)\s*;\s*(?:if\s*\(\s*method_exists\s*\(\s*\1\s*,\s*''\s*\)\s*\)\s*\{\s*)?(?:return\s+)?\1\s*->\s*(\w+)\s*\(/.exec(code);
    if (delegate && local) {
      const factory = statics.get(local + "::" + delegate[2].toLowerCase());
      const type = factory && returns.get(factory);
      if (type) link(methods.get(type + "::" + delegate[3].toLowerCase()), open + 1 + delegate[0].lastIndexOf(delegate[3]));
    }
    // Stop at the first nested block. A following statement must call the
    // exact local immediately, leaving no intervening reassignment or alias.
    const straight = body.slice(open + 1).split(/[{}]/, 1)[0];
    const pattern = /(?:^|;)\s*(\$\w+)\s*=\s*new\s+([\\\w]+)\s*(?:\([^();]*\))?\s*;\s*(?:(?:\$\w+\s*=|return\b)\s*)?\1\s*->\s*(\w+)\s*\(/g;
    for (const hit of straight.matchAll(pattern)) {
      const type = concrete(hit[2], file);
      const to = type && methods.get(type + "::" + hit[3].toLowerCase());
      if (to) link(to, open + 1 + hit.index + hit[0].lastIndexOf(hit[3]));
    }
  }
}
