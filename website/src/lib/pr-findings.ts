import type { ImpactFunction, ImpactPath, PRAnalysis, ReviewFinding } from "./pr-impact-types";
import type { PRGraphData, PRNode } from "./pr-mock-data";

type Source = { path: string; content: string };
type Edit = { line: number; snippet: string; before?: string };
type Group = {
  target: ImpactFunction;
  caller?: ImpactPath;
  test?: ImpactPath;
  testFiles: Set<string>;
  edits: Edit[];
};

const origin = (path: ImpactPath) => path.edges[0].from;
const changed = (fn: ImpactFunction) => fn.status !== "unchanged";
const rank = (path: ImpactPath) => {
  const fn = origin(path);
  // Prefer a changed test or an unchanged production caller, then the
  // shortest resolved path. Keep the original edges and their uncertainty.
  return (changed(fn) === fn.isTest ? 0 : 100)
    + path.edges.filter(e => e.inferred).length * 10 + path.edges.length;
};

// A missing patch, stale snapshot or uncertain owner is not a basis for a
// line-specific claim. Pair old/new snippets only for one-for-one edits.
function collectEdits(file: PRNode, groups: Group[], head: string[], base: string[]) {
  let old = 0, line = 0, removed = 0, previous = -1;
  let next = 0;
  const active: Group[] = [];
  groups.sort((a,b) => a.target.line - b.target.line || (b.target.end ?? 0) - (a.target.end ?? 0));
  const lines = (file.gitDiff ?? "").split("\n");
  for (const [i, raw] of lines.entries()) {
    const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
    if (header) {
      old = Number(header[1]);
      line = Number(header[2]);
      removed = 0;
    } else if (raw.startsWith(" ")) {
      line++; old++; removed = 0;
    } else if (raw.startsWith("-")) {
      removed++;
      previous = base[old - 1]?.trim() === raw.slice(1).trim() ? old - 1 : -1;
      old++;
    } else if (raw.startsWith("+") && line > 0) {
      const before = removed === 1 && !lines[i + 1]?.startsWith("+") ? base[previous]?.trim() : undefined;
      removed = 0;
      const pos = line++;
      const snippet = head[pos - 1]?.trim();
      if (!snippet || snippet.length > 240 || snippet !== raw.slice(1).trim() || snippet === before) continue;
      if (/^(?:#|\/\/|\/\*|\*|[{};]+$)/.test(snippet)) continue;
      while (next < groups.length && groups[next].target.line <= pos) active.push(groups[next++]);
      while (active.length && (active.at(-1)!.target.end ?? active.at(-1)!.target.line) < pos) active.pop();
      const owner = active.at(-1);
      if (!owner || owner.edits.length >= 80) continue;
      owner.edits.push({line:pos, snippet, before: before && before.length <= 240 ? before : undefined});
    }
  }
}

function indexTargets(analysis: PRAnalysis) {
  const groups = new Map<string, Group>();
  const files = new Map<string, Group[]>();
  for (const target of analysis.changed) {
    if (target.isTest || !changed(target)) continue;
    const group: Group = {target, testFiles:new Set(), edits:[]};
    groups.set(target.id, group);
    if (!files.has(target.file)) files.set(target.file, []);
    files.get(target.file)!.push(group);
  }
  for (const path of analysis.paths) {
    if (!path.edges.length || path.edges.some((e,i) => e.from.revision !== path.revision ||
      e.to.revision !== path.revision || (i > 0 && path.edges[i-1].to.id !== e.from.id))) continue;
    const endpoint = path.edges.at(-1)!.to;
    const group = groups.get(endpoint.id);
    if (!group || path.revision !== group.target.revision || group.target.file !== endpoint.file) continue;
    const key = origin(path).isTest ? "test" : "caller";
    if (key === "test") group.testFiles.add(origin(path).file);
    const current = group[key];
    if (!current || rank(path) < rank(current)) group[key] = path;
  }
  return {groups, files};
}

function checksStatus(test: ImpactPath | undefined, head: Map<string, string>) {
  if (!test) return false;
  const fn = origin(test);
  if (!fn.end || !changed(fn) || fn.end - fn.line > 200) return false;
  const body = head.get(fn.file)?.split("\n").slice(fn.line-1,fn.end).join("\n") ?? "";
  return /\bstatus_code\s*(?:,|==)\s*200\b/.test(body) && !/\b(?:query|path|path_url)\b/.test(body);
}

// Restrict signature prompts to a single appended bare Python parameter.
// Defaults, unpacking, annotations and reordered arguments need deeper analysis.
function appendedParameter(target: ImpactFunction, edit: Edit) {
  if (!target.file.endsWith(".py") || target.line !== edit.line || !edit.before) return;
  const declaration = /^(?:async )?def ([a-zA-Z_]\w*)\(([\w, ]*)\)\s*:$/;
  const old = declaration.exec(edit.before), current = declaration.exec(edit.snippet);
  if (!old || !current || current[1] !== old[1] || current[1] !== target.name.split(".").pop()) return;
  const args = (s: string) => s.split(",").map(x => x.trim()).filter(Boolean);
  const a = args(old[2]), b = args(current[2]);
  if (b.length === a.length + 1 && a.every((arg,i) => arg === b[i]) &&
    b.every(arg => /^[a-zA-Z_]\w*$/.test(arg))) return b.at(-1);
}

// A shared link must not quietly select the next result matching a rule
// after its original call chain or patch has changed.
function stableId(finding: ReviewFinding) {
  const {path, id, line, snippet, before} = finding;
  const key = JSON.stringify([path.revision, line, snippet, before,
    path.edges.map(e => [e.from.id, e.to.id, e.line])]);
  let hash = 2166136261;
  for (let i = 0; i < key.length; i++) hash = Math.imul(hash ^ key.charCodeAt(i), 16777619);
  return id + "-" + (hash >>> 0).toString(36);
}

/** Static review prompts. Missing paths never prove missing runtime coverage. */
export function buildFindings(
  data: PRGraphData, analysis: PRAnalysis, sources: {head: Source[]; base: Source[]},
): ReviewFinding[] {
  const {groups, files} = indexTargets(analysis);
  const dependencies = new Map<string, Map<number, string>>();
  for (const {from, to, inferred, line} of analysis.addedEdges ?? []) {
    if (inferred || !line || from.id === to.id || from.isTest || to.isTest ||
      from.revision !== "head" || to.revision !== "head" || from.status !== "modified") continue;
    if (!dependencies.has(from.id)) dependencies.set(from.id, new Map());
    dependencies.get(from.id)!.set(line, to.name);
  }
  const head = new Map(sources.head.map(s => [s.path,s.content]));
  const base = new Map(sources.base.map(s => [s.path,s.content]));
  for (const file of data.nodes) {
    const targets = files.get(file.file);
    if (!targets || !targets.some(g => g.test || g.caller)) continue;
    collectEdits(file,targets,head.get(file.file)?.split("\n") ?? [],base.get(file.previousFilename ?? file.file)?.split("\n") ?? []);
  }

  // Keep the most actionable independent prompts in each category. Multiple
  // branches implementing the same behavior share one review prompt.
  const best = new Map<string, {score:number; finding: ReviewFinding}>();
  for (const group of groups.values()) {
    const {target,caller,test,edits} = group;
    const path = caller ?? test;
    if (!path) continue;
    function add(rule:string, score:number, kind:ReviewFinding["kind"], title:string, detail:string, edit?:Edit) {
      const evidence = kind === "test" ? test ?? caller : caller ?? test;
      if (!evidence) return;
      const id = rule + "-" + kind;
      const current = best.get(id);
      if (current && (current.score > score || (current.score === score && rank(current.finding.path) <= rank(evidence)))) return;
      best.set(id, {score,finding:{ id,kind,title,detail,path:evidence,line:target.line,...edit }});
    }

    if (target.status === "deleted" && path.revision === "base") {
      add("deleted",90,"regression","An entry point lost a dependency",
        "This path reached the removed function before the PR. Check whether its caller still has a compatible implementation.");
      add("deleted",90,"question","What replaces the removed call?",
        "Trace this caller on the PR head. Was the operation moved, inlined or intentionally dropped?");
      if (test) add("deleted",90,"test","Retain the original behavior check",
        "This test reached the removed function before the PR. Confirm the replacement still satisfies its assertions.");
      continue;
    }
    if (target.revision !== "head" || !edits.length) continue;
    const existingCaller = caller && !changed(origin(caller)) && target.status === "modified";
    const required = existingCaller && caller.edges.length === 1 && !caller.edges[0].inferred &&
      appendedParameter(target,edits[0]);
    if (required) {
      add("signature",95,"regression","An unchanged caller may need another argument",
        `The new signature requires ${required}. Check whether this caller already supplies it directly or through unpacking.`,edits[0]);
      add("signature",95,"question","Should the new argument have a default?",
        `Can existing callers omit ${required}, or should the call site change with the signature?`,edits[0]);
      add("signature",95,"test","Exercise the previous calling convention",
        `Call through the existing entry point without explicitly providing ${required}. Check for the expected fallback or error.`,edits[0]);
      continue;
    }

    const url = edits.find(e => /\b(?:connection_from_url|connectionFromUrl|connect|fetch|request|open|send)\s*\(\s*(?:url|uri|href)\.(?:lower|toLowerCase)\(\)\s*[,)]/i.test(e.snippet)
      && e.before && e.before === e.snippet.replace(/\.(?:lower|toLowerCase)\(\)/, ""));
    if (url) {
      const pool = /\b(?:connection_from_url|connectionFromUrl)\b/.test(url.snippet);
      add("url",100,"regression",pool ? "A lowercased URL reaches the connection pool" : "The full URL is lowercased",
        "Path and query values can be case-sensitive. Check whether the receiving code uses those values or just the scheme and host.",url);
      add("url",100,"test","Check case-sensitive paths and query values",
        (checksStatus(test,head) ? "The linked test checks HTTP 200. " : "") +
        "Try HTTPS://example.org/User?key=AbC and assert the outgoing request preserves /User?key=AbC.",url);
      add("url",100,"question","Should only the scheme change case?",
        "Could this call use the original URL and normalize just the scheme for comparisons?",url);
      continue;
    }

    const prefix = edits.find(e => /\b(?:url|uri|href)\.(?:lower|toLowerCase)\(\)\.startswith\(\s*prefix\s*\)/i.test(e.snippet)
      && e.before === e.snippet.replace(/\.(?:lower|toLowerCase)\(\)/, ""));
    if (prefix) {
      add("prefix",95,"question","Do custom prefixes still match?",
        "The URL is lowercased before matching. If a registered prefix uses mixed case, is that prefix normalized too?",prefix);
      continue;
    }

    const separator = edits.find(e => /^if\b/.test(e.snippet) && /[=!]={1,2}\s*['"]\/['"]/.test(e.snippet)
      && /[=!]={1,2}\s*['"]\?['"]/.test(e.snippet) && !e.snippet.includes("#"));
    if (separator) {
      add("delimiter",85,"regression","A fragment may take a different branch",
        "The new condition distinguishes a slash and a query marker. A fragment marker could take a different route.",separator);
      add("delimiter",85,"question","Should a fragment count as a boundary?",
        "Compare the intended behavior for /base#part, /base?x and /base/part at this branch.",separator);
      if (![...group.testFiles].some(file => head.get(file)?.includes("#"))) {
        add("delimiter",85,"test","Exercise a fragment after the base path",
          "Try /base#part with /base as the prefix. Check the resulting path and confirm that the fragment survives.",separator);
      }
      continue;
    }

    const boundary = edits.find(e => e.before && /[<>]=?/.test(e.before)
      && e.before.replace(/([<>])=?/, "$1") === e.snippet.replace(/([<>])=?/, "$1")
      && /^\s*(?:if|while|return)\b/.test(e.snippet));
    if (boundary) {
      add("boundary",80,"regression","Equality changes the comparison result",
        "At the exact threshold, this condition flips. Check what the caller receives at the boundary.",boundary);
      add("boundary",80,"question","Should the boundary be inclusive?",
        "Confirm which branch should handle a value exactly at the threshold.",boundary);
      add("boundary",80,"test","Exercise both sides of the threshold",
        "Check the exact limit and the nearest valid inputs on either side through the linked path.",boundary);
      continue;
    }

    const exit = edits.find(e => /^(?:throw|raise)\b/.test(e.snippet) || /^return\s+(?:null|undefined|None|nil)\s*;?$/.test(e.snippet));
    if (exit) {
      const throws = /^(?:throw|raise)\b/.test(exit.snippet);
      add("exit",70,"regression",throws ? "An exception could reach this caller" : "A caller may receive an empty result",
        throws ? "Check whether this exception is caught locally or reaches the caller along the selected path."
          : "Check how this caller handles the added return branch before it consumes the result.",exit);
      add("exit",70,"question",throws ? "Who handles this exception?" : "Is an empty result part of the contract?",
        "Verify the expected outcome at the call site and whether existing callers need to adapt.",exit);
      if (!test || !changed(origin(test))) add("exit",70,"test","Exercise the added exit path",
        throws ? "Trigger this branch through the linked path and assert the expected exception or fallback."
          : "Exercise the empty return through this path and check how the caller responds.",exit);
      continue;
    }

    const calls = existingCaller && dependencies.get(target.id);
    const call = calls && edits.find(edit => calls.has(edit.line));
    if (call) {
      const name = calls.get(call.line)!;
      add("dependency",60,"regression","A new dependency may affect this caller",
        `The edited function now calls ${name}. Check whether an error from that call could change the result seen upstream.`,call);
      add("dependency",60,"question",`What if ${name} fails?`,
        "Should the new call stop the operation, use a fallback or propagate the failure to the linked caller?",call);
      if (!test || !changed(origin(test))) add("dependency",60,"test","Exercise the dependency’s failure path",
        `Simulate a failure in ${name} and check the outcome at the linked call site.`,call);
      continue;
    }

    const condition = edits.find(e => /^(?:if|elif|else if|while|case)\b/.test(e.snippet));
    const result = edits.find(e => /^return\s+/.test(e.snippet) && e.before?.startsWith("return "));
    const relevant = condition ?? result;
    if (!relevant) continue;
    add("behavior",30,"question",condition ? "Which inputs should take this branch?" : "Does the new result match caller expectations?",
      condition ? "Compare the caller’s output when this condition is true and when it is false."
        : "Compare the previous and current return values for the same input at the linked call site.",relevant);
    if (!test && !analysis.partial) add("unlinked",30,"test","Check the caller’s behavior",
      "CGC found no static test path to this function in the indexed code. Check existing tests or add a case through this caller.",relevant);
  }
  const ranked = [...best.values()].sort((a,b) => b.score-a.score);
  const kinds = ["regression","test","question"] as const;
  const buckets = kinds.map(kind => ranked.filter(item => item.finding.kind === kind).slice(0,2));
  return [0,1].flatMap(i => buckets.flatMap(bucket => bucket[i] ? [bucket[i].finding] : []))
    .map(finding => ({...finding, id:stableId(finding)}));
}
