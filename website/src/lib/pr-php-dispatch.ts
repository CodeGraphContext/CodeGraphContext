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
  const declaration = clean.search(/\b(?:class|interface|function|trait|enum)\s+/i);
  for (const clause of clean.matchAll(/\buse\s+([\\\w][^;]*);/gi)) {
    // Trait composition and imports after a declaration require more scope
    // information. Do not apply such aliases to the whole file.
    if (declaration >= 0 && clause.index > declaration) return;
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

/** Link only direct calls on a newly constructed concrete local. No
 * inheritance, parent:: calls, factories or implicit virtual dispatch. */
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
      for (const decl of line.matchAll(/\bclass\s+(\w+)\b/gi)) {
        const type = file.prefix + decl[1].toLowerCase();
        classes.set(type, classes.has(type) ? null : path);
      }
    }
  }
  const methods = new Map<string, CodeNode | null>();
  for (const fn of nodes) {
    const file = files.get(fn.file);
    const parts = fn.qualifiedName?.split(".");
    if (!file || parts?.length !== 2) continue;
    const type = file.prefix + parts[0].toLowerCase();
    if (classes.get(type) !== fn.file) continue;
    const line = file.lines[fn.line_number! - 1];
    const decl = /(?:^|[{};])\s*(?:final\s+)?public\s+(?:final\s+)?function\s+(\w+)\s*\(/i.exec(line);
    if (decl?.[1] !== fn.name) continue;
    const key = type + "::" + fn.name.toLowerCase();
    methods.set(key, methods.has(key) ? null : fn);
  }
  const pairs = new Set(graph.links.filter(e => e.type === "CALLS").map(e => e.source + ":" + e.target));
  for (const fn of nodes) {
    const file = files.get(fn.file);
    const start = fn.line_number!;
    if (!file || !fn.end_line || fn.end_line - start > 400) continue;
    const body = file.lines.slice(start - 1, fn.end_line).join("\n");
    if (body.length > 24000 || !body.includes("->")) continue;
    const decl = /\bfunction\s+(\w+)\s*\(/i.exec(body);
    if (!decl || decl[1] !== fn.name) continue;
    const open = body.indexOf("{", decl.index);
    if (open < 0) continue;
    // Stop at the first nested block. A following statement must call the
    // exact local immediately, leaving no intervening reassignment or alias.
    const straight = body.slice(open + 1).split(/[{}]/, 1)[0];
    const pattern = /(?:^|;)\s*(\$\w+)\s*=\s*new\s+([\\\w]+)\s*(?:\([^();]*\))?\s*;\s*(?:(?:\$\w+\s*=|return\b)\s*)?\1\s*->\s*(\w+)\s*\(/g;
    for (const hit of straight.matchAll(pattern)) {
      const type = concrete(hit[2], file);
      const to = type && methods.get(type + "::" + hit[3].toLowerCase());
      if (!to || to.id === fn.id) continue;
      const key = fn.id + ":" + to.id;
      if (pairs.has(key)) continue;
      if (graph.links.length >= 90000) { graph.truncated = true; return; }
      const at = open + 1 + hit.index + hit[0].lastIndexOf(hit[3]);
      const line = start + body.slice(0, at).split("\n").length - 1;
      graph.links.push({source:fn.id, target:to.id, line_number:line, type:"CALLS", confidence:"inferred"});
      pairs.add(key);
    }
  }
}
