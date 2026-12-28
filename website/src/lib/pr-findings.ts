import type { ImpactFunction, ImpactPath, PRAnalysis, ReviewFinding } from "./pr-impact-types";
import type { PRGraphData, PRNode } from "./pr-mock-data";

type Source = { path: string; content: string };
type Edit = { line: number; snippet: string; before?: string };
type Group = {
  target: ImpactFunction;
  caller?: ImpactPath;
  entry?: ImpactPath;
  test?: ImpactPath;
  testFiles: Set<string>;
  edits: Edit[];
  // Keep the verified start of a replacement for multi-line conditions.
  // It is not a one-to-one preimage and must not appear as one in the UI.
  replaced: Map<number,string>;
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
  let old = 0, line = 0, removed = 0;
  let first: string | undefined;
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
      if (!removed) first = base[old - 1]?.trim();
      removed++;
      if (base[old - 1]?.trim() !== raw.slice(1).trim()) first = undefined;
      old++;
    } else if (raw.startsWith("+") && line > 0) {
      const prior = removed && first && first.length <= 240 ? first : undefined;
      const before = removed === 1 && !lines[i + 1]?.startsWith("+") ? prior : undefined;
      removed = 0;
      const pos = line++;
      const snippet = head[pos - 1]?.trim();
      if (!snippet || snippet.length > 240 || snippet !== raw.slice(1).trim() || snippet === before) continue;
      if (/^(?:#|\/\/|\/\*|\*|[{};]+$)/.test(snippet)) continue;
      while (next < groups.length && groups[next].target.line <= pos) active.push(groups[next++]);
      while (active.length && (active.at(-1)!.target.end ?? active.at(-1)!.target.line) < pos) active.pop();
      const owner = active.at(-1);
      if (!owner || owner.edits.length >= 80) continue;
      if (prior) owner.replaced.set(pos,prior);
      owner.edits.push({line:pos, snippet, before});
    }
  }
}

function indexTargets(analysis: PRAnalysis) {
  const groups = new Map<string, Group>();
  const files = new Map<string, Group[]>();
  for (const target of analysis.changed) {
    if (target.isTest || target.testSupport || !changed(target)) continue;
    const group: Group = {target, testFiles:new Set(), edits:[], replaced:new Map()};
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
    // A removed caller cannot be followed on the current revision. Discard
    // it before ranking so it cannot displace a surviving caller.
    if (path.revision === "base" && path.edges.some(e => e.from.status === "deleted")) continue;
    const key = origin(path).isTest ? "test" : "caller";
    if (key === "test") group.testFiles.add(origin(path).file);
    const current = group[key];
    if (!current || rank(path) < rank(current)) group[key] = path;
    if (key === "caller" && !changed(origin(path)) && origin(path).file !== endpoint.file &&
      (!group.entry || rank(path) < rank(group.entry))) group.entry = path;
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

// Only mention a particular field if both the guard and the conversion
// refer to that field. A new local wrapper by itself is not evidence of risk.
function numericOption(group: Group) {
  if (!/\.[cm]?[jt]sx?$/i.test(group.target.file)) return;
  for (const [i, edit] of group.edits.entries()) {
    if (!/^if\s*\(/.test(edit.snippet) || !edit.snippet.includes("typeof")) continue;
    const key = /\b(\w+)\s*===?\s*["']([a-zA-Z_]\w{0,39})["']/.exec(edit.snippet);
    const check = /\btypeof\s+(\w+)\[(\w+)\]\s*===?\s*["']number["']/.exec(edit.snippet);
    const next = group.edits[i+1];
    if (!key || !check || key[1] !== check[2] || next?.line !== edit.line + 1) continue;
    const wrap = /\[(\w+)\]\s*:\s*\{\s*(\w{1,40})\s*:\s*(\w+)\[(\w+)\]\s*[,}]/.exec(next.snippet);
    if (wrap && wrap[1] === key[1] && wrap[3] === check[1] && wrap[4] === key[1]) {
      return {edit, field:key[2], property:wrap[2]};
    }
  }
}

// A type switch may broaden an existing pointer-only assertion to values
// as well. Verify the receiver and both concrete types before describing it.
function typeSwitch(group: Group) {
  if (!group.target.file.endsWith(".go")) return;
  for (const [i, edit] of group.edits.entries()) {
    const match = /^switch\s+(\w+)\.\(type\)\s*\{/.exec(edit.snippet);
    const next = group.edits[i+1];
    if (!match || next?.line !== edit.line + 1) continue;
    const pair = /^case\s+(\*?)([\w.]+),\s*(\*?)\2:/.exec(next.snippet);
    if (!pair || pair[1] === pair[3]) continue;
    const old = /^if\s+\w+,\s*(\w+)\s*:=\s*(\w+)\.\(\*([\w.]+)\);\s*\1\s*\{/.exec(group.replaced.get(edit.line) ?? "");
    if (!old || old[2] !== match[1] || old[3] !== pair[2]) continue;
    return {edit:next, type:pair[2]};
  }
}

// Match the same operand on both sides. Empty strings and empty collections
// are false in Python, so changing a None guard can change a public result.
function emptyValue(group: Group) {
  if (!group.target.file.endsWith(".py")) return;
  for (const [i,edit] of group.edits.entries()) {
    const old = /^((?:el)?if\s+(?:[\w.]+ and )*)([\w.]+) is (not )?None:/.exec(group.replaced.get(edit.line) ?? "");
    if (!old) continue;
    const predicate = old[1] + (old[3] ? "" : "not ") + old[2];
    const rest = edit.snippet.slice(predicate.length);
    if (!edit.snippet.startsWith(predicate) || !/^(?::|\s+and\b)/.test(rest)) continue;
    const following = group.edits.slice(i+1,i+8).filter(e => e.line <= edit.line+7);
    const fallback = following.find(e => e.snippet.startsWith(old[2]+" = f"));
    const prefix = fallback && /\{(?:\w+\.)*(\w+)\}/.exec(fallback.snippet)?.[1];
    const flag = /^self\.(\w+)$/.exec(following[0]?.snippet ?? "")?.[1];
    return {edit, name:old[2].split(".").pop()!, positive:!!old[3], prefix, flag};
  }
}

// URL parsing validates port syntax when .port is read. Compare only with
// a verified prior split on a colon, never an unrelated parsing expression.
function addressParsing(group: Group) {
  if (!group.target.file.endsWith(".py")) return;
  for (const [i, edit] of group.edits.entries()) {
    const old = group.replaced.get(edit.line);
    if (!old || !/\.(?:partition|split)\(["']:["']/.test(old)) continue;
    const split = /^(?:(\w+)\s*=\s*)?(?:[\w.]+\.)?(?:urlsplit|urlparse)\(/.exec(edit.snippet);
    if (!split) continue;
    const fallback = /\)\.hostname\s+or\s+["']([\w.-]{1,60})["']/.exec(edit.snippet);
    if (fallback) return {edit, fallback:fallback[1]};
    if (!split[1]) continue;
    const port = group.edits.slice(i+1,i+4).find(e => e.line <= edit.line + 3 && e.snippet.endsWith("= " + split[1] + ".port"));
    if (port) return {edit:port};
  }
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
  const rewired = new Set((analysis.addedEdges ?? [])
    .filter(e => e.from.revision === "head" && e.to.revision === "head").map(e => e.from.id));
  const testFiles = new Set(analysis.changed.filter(n => n.isTest && n.revision === "head").map(n => n.file));
  const zeroOptions = new Set<string>();
  const dependencies = new Map<string, Map<number, string>>();
  for (const {from, to, inferred, line} of analysis.addedEdges ?? []) {
    if (inferred || !line || from.id === to.id || from.isTest || to.isTest ||
      from.revision !== "head" || to.revision !== "head" || from.status !== "modified") continue;
    if (to.status === "added" && from.file === to.file) continue;
    if (!dependencies.has(from.id)) dependencies.set(from.id, new Map());
    dependencies.get(from.id)!.set(line, to.name);
  }
  const head = new Map(sources.head.map(s => [s.path,s.content]));
  const base = new Map(sources.base.map(s => [s.path,s.content]));
  for (const file of data.nodes) {
    if (testFiles.has(file.file)) {
      for (const line of file.gitDiff?.split("\n") ?? []) {
        if (line[0] !== "+") continue;
        for (const match of line.matchAll(/\b([a-zA-Z_]\w{0,39})["']?\s*:\s*0\s*[,}]/g)) zeroOptions.add(match[1]);
      }
    }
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
    function add(rule:string, score:number, kind:ReviewFinding["kind"], title:string, detail:string, edit?:Edit, trace?:ImpactPath) {
      const evidence = trace ?? (kind === "test" ? test ?? caller : caller ?? test);
      if (!evidence) return;
      const id = rule + "-" + kind;
      const current = best.get(id);
      if (current && (current.score > score || (current.score === score && rank(current.finding.path) <= rank(evidence)))) return;
      best.set(id, {score,finding:{ id,kind,title,detail,path:evidence,line:target.line,...edit }});
    }

    if (target.status === "deleted" && path.revision === "base") {
      // One historical relationship warrants at most one check. A changed
      // caller may already use a replacement. Do not turn an uncertain
      // resolution or an incomplete graph into a regression warning.
      const direct = path.edges.at(-1)!;
      if (!analysis.partial && !direct.inferred && !rewired.has(direct.from.id)) {
        add("deleted",65,"question","Does "+direct.from.name+" still need "+target.name+"?",
          "Before this PR, "+direct.from.name+" called "+target.name+
          ". Check the current caller for a replacement or an intentional change in behavior.",undefined,path);
      }
      continue;
    }
    if (target.revision !== "head" || !edits.length) continue;
    // Only graph-backed questions with a verified edit enter Findings.
    // Source-only questions stay with the diff in the reading guide.
    const guide = analysis.guide?.edits.find(item=>item.question && item.fn.id === target.id);
    const evidence = guide && edits.find(e=>e.line === guide.line);
    if (guide?.question && evidence) {
      add("contract",94,"question",guide.question,guide.explanation+(guide.testNote ? " "+guide.testNote : ""),evidence,
        test && changed(origin(test)) ? test : group.entry ?? caller ?? test);
      continue;
    }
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

    const numeric = numericOption(group);
    if (numeric) {
      const {field, property, edit} = numeric;
      if (!zeroOptions.has(field)) add("numeric",85,"test",`Keep a zero value when merging ${field}`,
        `Start with {${field}: 0} and apply {${field}: {}}. Check that ${field}.${property} stays 0 after the number becomes an object.`,
        edit,group.entry);
      add("override",82,"question",`Which ${property} wins for ${field}?`,
        `The new branch copies a number into ${field}.${property}. If a later object explicitly sets ${property} to 1, should that replace an inherited value of 3?`,edit);
      continue;
    }

    const parsed = addressParsing(group);
    if (parsed) {
      if (parsed.fallback) {
        add("hostname",85,"question",`When should the host default to ${parsed.fallback}?`,
          `For http://[::1]:8080/ the parser extracts ::1. If the URL has no hostname, ${target.name} now uses ${parsed.fallback}. Is that the intended fallback?`,parsed.edit);
      } else {
        const lines = head.get(target.file)?.split("\n") ?? [];
        const override = lines.slice(parsed.edit.line,Math.min(target.end ?? 0,parsed.edit.line+20))
          .some(line => /^\s*if port(?:\s+or port == 0)?:/.test(line));
        add("port",90,"regression",override ? "An invalid port can block an explicit override" : "Reading the port can raise an error",
          `The URL parser keeps IPv6 hosts such as [::1] intact. Reading .port can raise ValueError for localhost:bad. ` +
          (override ? "Should an explicit port of 8000 take precedence here?" : `How should ${target.name} handle invalid ports?`),parsed.edit);
      }
      continue;
    }

    const pair = typeSwitch(group);
    if (pair) {
      const next = head.get(target.file)?.split("\n")[pair.edit.line] ?? "";
      const status = /\.WriteHeader\((http\.Status\w+|\d{3})\)/.exec(next)?.[1];
      const source = caller?.edges.at(-1)?.from;
      const body = source ? head.get(source.file)?.split("\n").slice(source.line-1,source.end).join("\n") : "";
      const methods = body?.includes(".GET(") && body.includes(".HEAD(");
      add("pointer",85,"question",`What changes for ${pair.type} passed by value?`,
        `Previously only *${pair.type} matched. ` +
        (status ? `Both forms now write ${status}. ` : "The value now enters the same branch. ") +
        (status && methods ? "Do GET and HEAD still succeed for a valid resource?"
          : "Should the caller see the same result for both forms?"),pair.edit,
        test && changed(origin(test)) ? test : caller);
      continue;
    }

    const empty = emptyValue(group);
    if (empty) {
      const {name, positive, edit, prefix, flag} = empty;
      const fallback = prefix && flag && !positive;
      add("empty",fallback ? 85 : 80,"question",`Should an empty ${name} behave like None?`,
        `An empty string or list now ${positive ? "skips this branch" : "passes the first check"}. ` +
        (fallback ? `With ${prefix} set, should turning off ${flag} always suppress the generated ${name}?`
          : `Compare how ${target.name} handles an omitted value and an explicitly empty one.`),edit);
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
      add("dependency",60,"question",`What happens if ${name} fails?`,
        `${target.name} now calls ${name}. If it fails, should ${origin(caller).name} receive an error or a fallback value?`,call);
      continue;
    }

    const condition = edits.find(e => /^(?:if|elif|else if|while|case)\b/.test(e.snippet) && !!e.before);
    const result = edits.find(e => /^return\s+/.test(e.snippet) && e.before?.startsWith("return "));
    const relevant = condition ?? result;
    if (!relevant) continue;
    const source = origin(path);
    add("behavior",30,"question",condition ? `Who sees the new branch in ${target.name}?` : `What should ${target.name} return?`,
      (condition ? "Choose an input that passes only one of these conditions. " : "Use the same input on both revisions. ") +
      (source.isTest ? `Which assertion in ${source.name} checks the result?` : `What difference would ${source.name} observe?`),relevant);
    if (!test && !testFiles.size && !analysis.partial) add("unlinked",30,"test",`Check ${target.name} through ${source.name}`,
      "CGC found no static test path in the indexed code. Look for an existing assertion first, then check the result through this caller.",relevant);
  }
  const ranked = [...best.values()].sort((a,b) => b.score-a.score);
  const kinds = ["regression","test","question"] as const;
  const buckets = kinds.map(kind => ranked.filter(item => item.finding.kind === kind).slice(0,2));
  return [0,1].flatMap(i => buckets.flatMap(bucket => bucket[i] ? [bucket[i].finding] : []))
    .map(finding => ({...finding, id:stableId(finding)}));
}
