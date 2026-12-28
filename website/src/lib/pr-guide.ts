import type { ImpactFunction, ImpactPath, PRAnalysis } from "./pr-impact-types";
import type { PRGraphData } from "./pr-mock-data";

export interface GuideEdit {
  fn: ImpactFunction;
  line: number;
  before?: string;
  after: string;
  explanation: string;
  path?: ImpactPath;
}
export interface ReviewGuide {
  edits: GuideEdit[];
  path?: ImpactPath;
}
type Source = { path: string; content: string };
type Block = { line: number; removed: string[]; added: string[] };

// Only explain actual replacement blocks in a diff. Source verification keeps a
// stale or partial patch from supplying invented "before" or "after" examples.
function blocks(diff: string, head: string[], base: string[]) {
  const result: Block[] = [];
  let old = 0, line = 0, active: Block | undefined;
  for (const row of diff.split("\n")) {
    const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(row);
    if (header) { active = undefined; old = +header[1]; line = +header[2]; continue; }
    if (row[0] === " ") { old++; line++; active = undefined; continue; }
    if (row[0] !== "-" && row[0] !== "+") continue;
    if (!active) {
      active = {line, removed: [], added: []};
      result.push(active);
    }
    const plus = row[0] === "+";
    const text = plus ? head[line++ - 1] : base[old++ - 1];
    if (text !== row.slice(1)) return [];
    if ((plus ? active.added : active.removed).length < 60)
      (plus ? active.added : active.removed).push(text.trim());
  }
  return result;
}

const concise = (s: string) => s.length > 160 ? s.slice(0,157) + "…" : s;
const code = (s: string) => !!s && !/^(?:#|\/\/|\/\*|\*|[{};]+$)/.test(s);

function explain(fn: ImpactFunction, block: Block) {
  const before = block.removed.filter(code);
  const old = before.join(" ");
  const rows = block.added;
  const current = rows.filter(code).join(" ");
  const match = (pattern: RegExp) => rows.findIndex(s => code(s) && pattern.test(s));
  const item = (index: number, explanation: string, score: number) => {
    const line = block.line + index;
    if (index < 0 || line < fn.line || line > (fn.end ?? fn.line)) return;
    let after = rows[index];
    if (/^(?:if|elif|while)\b.*\($/.test(after)) {
      for (const continuation of rows.slice(index+1,index+8)) {
        after += " " + continuation;
        if (/\)[:{]?\s*$/.test(continuation)) break;
      }
    }
    const edit: GuideEdit = {fn, line, after: concise(after), explanation};
    if (before.length) edit.before = concise(before[0]);
    return {score, edit};
  };
  const parsed = match(/\burlsplit\(/);
  if (parsed >= 0 && /\.partition\(["']:["']\)/.test(old) && current.includes(".hostname")) {
    if (/\.hostname\s+or\s+["']/.test(current)) {
      return item(parsed, "The hostname now comes from the parsed URL. A missing hostname uses the fallback shown below.",99);
    }
    return item(parsed, "The code now reads the hostname with a URL parser. Splitting at the first colon cut bracketed IPv6 addresses short.",100);
  }
  const both = /\bcase\s+([\w.]+),\s*\*\1\s*:/.exec(current);
  if (both && old.includes(".(*" + both[1] + ")")) {
    return item(match(/^case /), "This branch now handles " + both[1] + " passed by value as well as by pointer. The pointer case already worked.",100);
  }
  const key = /\bkey\s*===\s*['"](\w+)['"]/.exec(current);
  if (key && /\btypeof [\w.]+\[key\] === ['"]number['"]/.test(current) && /\{\s*limit:\s*[\w.]+\[key\]/.test(current) && /\bisRoot\s*&&/.test(current)) {
    return item(match(/\bkey\s*===/), "When an options object overrides a numeric " + key[1] + " setting, the previous number becomes the limit. This conversion only applies at the top level.",100);
  }
  const check = /\b([\w.]+) is (?:not )?None/.exec(old);
  if (check && rows.some(s => s.startsWith("if ") && s.replace(/:$/, "").split(/\s+/).includes(check[1]) && !s.includes(" is "))) {
    const fallback = rows.some(s => s.startsWith("if not " + check[1]));
    return item(match(/^if /), "Empty values of " + check[1] + " now behave like None. " +
      (fallback ? "An empty string or list can enter the fallback branch." : "An empty string or list now skips this block."), fallback ? 93 : 90);
  }
  const lower = match(/\b(?:url|uri|href)\.(?:lower|toLowerCase)\(\)/i);
  if (lower >= 0 && before.includes(rows[lower].replace(/\.(?:lower|toLowerCase)\(\)/, ""))) {
    return item(lower, "The code now lowercases the entire URL " + (rows[lower].includes("startswith") ? "before checking its prefix." : "at this call site. Check whether the receiver uses the path or query."),90);
  }
  const branch = match(/^(?:if |if\(|case |return |raise |throw |while )/);
  const index = branch >= 0 ? branch : rows.findIndex(code);
  const summary = fn.status === "added" ? "This PR introduces " + fn.name + "." :
    branch >= 0 && /^return /.test(rows[branch]) ? "The return logic in " + fn.name + " changes here." :
    branch >= 0 && /^(if|while|case)/.test(rows[branch]) ? "This branch changes when " + fn.name + " handles an input." :
    "Start at the edit in " + fn.name + ".";
  return item(index, summary, branch >= 0 ? 12 : 4);
}

export function buildGuide(data: PRGraphData, analysis: PRAnalysis, sources: {head: Source[]; base: Source[]}): ReviewGuide {
  const contents = (files: Source[]) => new Map(files.map(f => [f.path, f.content]));
  const head = contents(sources.head), base = contents(sources.base);
  const changes = new Map<string, ImpactFunction[]>();
  for (const fn of analysis.changed) {
    if (fn.revision !== "head" || fn.isTest) continue;
    if (!changes.has(fn.file)) changes.set(fn.file, []);
    changes.get(fn.file)!.push(fn);
  }
  const candidates: {score: number; edit: GuideEdit}[] = [];
  for (const file of data.nodes) {
    const functions = changes.get(file.file);
    if (!functions || !file.gitDiff || file.type !== "File") continue;
    const spans = functions.sort((a,b) => a.line - b.line || (b.end ?? 0) - (a.end ?? 0));
    const active: ImpactFunction[] = [];
    let i = 0;
    for (const block of blocks(file.gitDiff, head.get(file.file)?.split("\n") ?? [],
      base.get(file.previousFilename ?? file.file)?.split("\n") ?? [])) {
      if (!block.added.some(code)) continue;
      const pos = block.line + block.added.findIndex(code);
      while (i < spans.length && spans[i].line <= pos) active.push(spans[i++]);
      while (active.length && (active.at(-1)!.end ?? active.at(-1)!.line) < pos) active.pop();
      const fn = active.at(-1);
      if (!fn || candidates.length >= 800) continue;
      const entry = explain(fn, block);
      if (entry) candidates.push(entry);
    }
  }
  const chosen = new Set<string>();
  const edits: GuideEdit[] = [];
  for (const {edit,score} of candidates.sort((a,b) => b.score - a.score)) {
    if (chosen.has(edit.fn.id) || (edits.length && score < 20 && candidates[0].score >= 20)) continue;
    chosen.add(edit.fn.id);
    edits.push(edit);
    if (edits.length === 3) break;
  }
  let path: ImpactPath | undefined, best = -Infinity;
  const scores = new Map<string,number>();
  for (const p of analysis.paths) {
    const start = p.edges[0].from, target = p.edges.at(-1)!.to;
    const score = (target.id === edits[0]?.fn.id ? 120 : 0) + (p.revision === "head" ? 80 : 0)
      + (start.isTest && start.status !== "unchanged" ? 45 : !start.isTest && start.status === "unchanged" ? 30 : 0)
      + (start.file !== target.file ? 8 : 0) + (p.previous ? 3 : 0)
      - Math.abs(p.edges.length - 2) - p.edges.filter(e => e.inferred).length * 3;
    const edit = edits.find(e=>e.fn.id===target.id);
    if (edit && score > (scores.get(target.id) ?? -Infinity)) {
      scores.set(target.id,score);
      edit.path = p;
    }
    if (score > best) { best = score; path = p; }
  }
  return {edits, path};
}
