import type { ImpactFunction, ImpactPath, PRAnalysis } from "./pr-impact-types";
import type { PRGraphData } from "./pr-mock-data";

export interface GuideEdit {
  fn: ImpactFunction;
  line: number;
  before?: string;
  after: string;
  explanation: string;
  question?: string;
  testNote?: string;
  path?: ImpactPath;
}
export interface ReviewGuide {
  edits: GuideEdit[];
  path?: ImpactPath;
  traitNote?: string;
  context?: { summary:string; question?:string; evidence?:{file:string;line:number;text:string} };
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
  const item = (index: number, explanation: string, score: number, question?:string) => {
    const line = block.line + index;
    if (index < 0 || line < fn.line || line > (fn.end ?? fn.line)) return;
    let after = rows[index];
    if (/^(?:if|elif|while)\b.*\($/.test(after)) {
      for (const continuation of rows.slice(index+1,index+8)) {
        after += " " + continuation;
        if (/\)[:{]?\s*$/.test(continuation)) break;
      }
    }
    const edit: GuideEdit = {fn, line, after: concise(after), explanation:concise(explanation), question:question && concise(question)};
    if (before.length) edit.before = concise(before[0]);
    return {score, edit};
  };
  if (fn.typedValue) {
    return item(rows.findIndex(code),"This export has an explicit type. Inspect both the assigned value and its declared type.",70,
      "Which implementation will consumers receive through this export?");
  }
  if (fn.typeOnly) {
    const extra = /,\s*([a-zA-Z_]\w*)>\s*;?$/.exec(current);
    const forwarded = extra && old === current.slice(0,extra.index)+current.slice(extra.index).replace(/^,\s*\w+/, "");
    const alias = fn.name.replace(/^type /,"");
    return item(rows.findIndex(code), forwarded
      ? alias+" now passes "+extra[1]+" as an additional type argument. This changes the declared type seen by consumers."
      : "The declaration of "+alias+" changes at compile time. Check its consumers with the type checker.",95,
      "Which inputs should TypeScript accept or reject when callers rely on "+alias+" inference?");
  }
  // Verify additions to a literal match arm, keeping its original result.
  const labels = (s:string) => [...s.matchAll(/["']([a-zA-Z0-9_.-]+)["']/g)].map(m=>m[1]);
  const pureArm = (source:string) => fn.file.endsWith(".rb")
    ? /^when\s+(?:"[\w.-]+"|'[\w.-]+')(?:\s*,\s*(?:"[\w.-]+"|'[\w.-]+'))*$/.test(source)
    : /^"[\w.-]+"(?:\s*\|\s*"[\w.-]+")*\s*=>/.test(source);
  const branchLabels = pureArm(current) && pureArm(old) && before.length===1 && rows.filter(code).length===1;
  if (branchLabels && (fn.file.endsWith(".rb") && old.startsWith("when ") && current.startsWith("when ") ||
      fn.file.endsWith(".rs") && old.includes("=>") && current.split("=>")[1]===old.split("=>")[1])) {
    const prior = labels(old.split("=>")[0]), now = labels(current.split("=>")[0]);
    const added = now.filter(s=>!prior.includes(s));
    if (added.length && prior.length && prior.every(s=>now.includes(s))) {
      const result = current.split("=>")[1]?.trim().replace(/,$/,"");
      return item(rows.findIndex(code),added.join(", ")+" now takes the same branch as "+prior.join(", ")+
        (result ? " and returns "+result : "")+".",94,
        "Should "+added[0]+" have the same result as "+prior[0]+" for both valid and invalid inputs?");
    }
  }
  if (fn.file.endsWith(".cs")) {
    const arm = /^([\w.]+)\s*=>\s*([\w.]+)\(([^()]*)\),?$/.exec(current);
    if (arm && !before.length) return item(rows.findIndex(code),
      "The new case for "+arm[1]+" routes "+(arm[3]||"the request")+" to "+arm[2]+".",94,
      "If "+arm[2]+" cannot supply a value, which fallback should the caller receive?");
  }
  if (fn.file.endsWith(".java")) {
    const a = /^(return\s+\w+\()([\w.]+::\w+)(\);)$/.exec(old);
    const b = /^(return\s+\w+\()([\w.]+::\w+)(\);)$/.exec(current);
    if (a && b && a[1]===b[1] && a[2]!==b[2]) return item(rows.findIndex(code),
      fn.name+" now uses "+b[2]+" in place of "+a[2]+".",94,
      "Which input distinguishes "+b[2]+" from "+a[2]+", and what should the caller receive?");
  }
  if (fn.file.endsWith(".py") && before.length===2) {
    const temp = /^(\w+)\s*=\s*([\w.]+)$/.exec(before[0]);
    if (temp && before[1].replace(new RegExp("\\b"+temp[1]+"\\b","g"),temp[2])===current &&
        before[1]!==current && /\bif\b.+\belse\b/.test(current)) {
      return item(rows.findIndex(code),"The condition now reads "+temp[2]+" directly. Both result expressions are unchanged.",86,
        "Do both settings of "+temp[2]+" preserve the previous result, including error cases?");
    }
  }
  if (/\.[cm]?[jt]sx?$/.test(fn.file)) {
    const keys = /for\s*\(const (\w+) of (\w+)\.keys\(\)\)/.exec(old);
    const pairs = /for\s*\(const \[(\w+),\s*(\w+)\] of (\w+)\)/.exec(current);
    if (keys && pairs && keys[2]===pairs[3] && old.includes(keys[2]+".getAll("+keys[1]+")") &&
        current.includes(".push("+pairs[2]+")") && !current.includes(".getAll(")) {
      return item(match(/^for\s*\(/),"The loop now accumulates repeated keys as it reads each pair, avoiding a new lookup of every value per key.",96,
        "When repeated keys are interleaved and the first value is empty, are all values kept in their original order?");
    }
  }
  // Require the previous call with the same arguments before explaining
  // a receiver change. Binding a new, unrelated callback is different.
  if (/\.[cm]?[jt]sx?$/.test(fn.file)) {
    const bound = /\b([\w$.]+)\.bind\(this\)/.exec(current);
    if (bound && old === current.replace(bound[0],bound[1])) {
      return item(match(/\.bind\(this\)/), bound[1]+" now keeps the registering instance as its receiver when invoked later as a standalone callback.",96,
        "If two instances register the same callback, does each invocation see the correct instance?");
    }
  }
  if (fn.file.endsWith(".cs")) {
    const defaults = [...current.matchAll(/\b(\w+)\s*\?\?\s*([\w.]+)(?=\s*[,)]|\s*$)/g)];
    if (defaults.length && old === current.replace(/\b(\w+)\s*\?\?\s*([\w.]+)(?=\s*[,)]|\s*$)/g,"$1")) {
      const [a,b] = defaults;
      return item(match(/\?\?/), "Explicit arguments take precedence. For null arguments, "+
        defaults.map(d=>d[1]+" falls back to "+d[2]).join(" and ")+".",92,
        b ? "If a caller overrides only "+b[1]+", does "+a[1]+" still use "+a[2]+"?" :
          "Do both an explicit "+a[1]+" and the fallback "+a[2]+" reach the underlying call?");
    }
  }
  if (fn.file.endsWith(".java")) {
    const cause = /catch\s*\((\w+)\s+(\w+)\)\s*\{\s*if\s*\(\2\.getCause\(\) instanceof (\w+)\)\s*\{\s*throw \(\3\)\s*\2\.getCause\(\);/.exec(current);
    if (cause && before.length === 1 && current.includes("throw "+cause[2]+";") && old.includes("=") &&
        current.includes(old.slice(old.indexOf("=")))) {
      return item(match(/catch\s*\(/), "When the wrapped operation fails with "+cause[1]+", the caller now receives its cause directly if it is an instance of "+cause[3]+". Other causes keep their wrapper.",95,
        "Does the catch cover only the intended operation, leaving exceptions from later user code intact?");
    }
  }
  if (fn.file.endsWith(".php") && /(\$\w+) instanceof \\?UnitEnum && !\1 instanceof \\?BackedEnum\).*\1->name\b/.test(current)) {
    return item(match(/instanceof \\?UnitEnum/), "Enums without a backing value now use their case name. Backed enums skip this branch.",97,
      "When an enum case name differs from its backing value, which one appears in the output?");
  }
  const fallback = /(?:^|\s)(\w+)\s*=\s*(\w+)\(([^()]*),\s*-1\);/.exec(old);
  if (/\.(?:cpp|cc|hpp|h)$/.test(fn.file) && fallback && /parse|read|scan/.test(fallback[2]) &&
      old.replace(/,\s*-1\);/,", max_value<int>());") === current) {
    return item(match(/max_value<int>/), fallback[2]+" now uses the largest int as the fallback for "+fallback[1]+" instead of −1.",93,
      "If parsing overflows, does the caller reject the fallback before using it as a valid "+fallback[1]+"?");
  }
  if (before.length === 1 && rows.length === 1 && /^[\w .,?!-]+$/.test(current) &&
      current !== old && current.replace(/ /g,"") === old.replace(/ /g,"")) {
    return item(0,"Only the spacing in this line changes. Check whether any test compares the exact output.",1);
  }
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

function contextFor(data: PRGraphData, analysis: PRAnalysis) {
  const files = data.nodes.filter(f=>f.type === "File");
  if (files.length && analysis.commentOnly?.length === files.length && !analysis.partial) {
    const lint = files.some(f=>/^[+-]\s*(?:\/\/|#|\/\*)\s*(?:nolint|noqa|eslint-disable|pylint:)/im.test(f.gitDiff ?? ""));
    return lint ? {summary:"Only lint comments changed. No executable lines changed, so there is no runtime call path to review.",
      question:"Is the suppression limited to the intended rule and line?"} :
      {summary:"Only comments changed. Check the wording against the implementation. No executable lines changed."};
  }
  const workflows = files.filter(f=>/^\.github\/workflows\/.*\.ya?ml$/.test(f.file));
  const features = files.filter(f=>f.file.endsWith(".feature"));
  if (!workflows.length && !features.length) return;
  const facts = [];
  if (workflows.length) facts.push(workflows.length+" CI workflow file"+(workflows.length===1?"":"s"));
  let count = 0, evidence: NonNullable<ReviewGuide["context"]>["evidence"];
  for (const file of features) {
    let line = 0;
    for (const row of file.gitDiff?.split("\n") ?? []) {
      const header = /^@@ -[\d,]+ \+(\d+)/.exec(row);
      if (header) line = +header[1];
      if (!line || !/^[+ ]/.test(row)) continue;
      if (/^\+\s*(?:Given|When|Then|And|But)\s+/.test(row)) {
        count++;
        if (!evidence || row.length < evidence.text.length) evidence = {file:file.file,line,text:row.slice(1).trim()};
      }
      line++;
    }
  }
  if (features.length) facts.push(count ? count+" added or revised Gherkin steps" : "changes to feature specifications");
  return {summary:"This PR includes "+facts.join(" and ")+". Function counts exclude workflow files and Gherkin steps.", evidence,
    question:evidence ? (workflows.length ? "Do the workflow environments exercise the conditions in the changed scenarios?" :
      "Which step definitions verify the changed expectations?") : undefined};
}

export function buildGuide(data: PRGraphData, analysis: PRAnalysis, sources: {head: Source[]; base: Source[]}): ReviewGuide {
  const contents = (files: Source[]) => new Map(files.map(f => [f.path, f.content]));
  const head = contents(sources.head), base = contents(sources.base);
  let context: ReviewGuide["context"] = contextFor(data,analysis);
  const changes = new Map<string, ImpactFunction[]>();
  for (const fn of analysis.changed) {
    if (fn.revision !== "head" || fn.isTest || fn.testSupport) continue;
    if (!changes.has(fn.file)) changes.set(fn.file, []);
    changes.get(fn.file)!.push(fn);
  }
  let namespaceContext = false;
  const candidates: {score: number; edit: GuideEdit}[] = [];
  for (const file of data.nodes) {
    const functions = changes.get(file.file);
    if (!file.gitDiff || file.type !== "File" || !head.has(file.file)) continue;
    const cpp = /\.(?:cpp|h|hpp|cc)$/.test(file.file);
    if (!functions && !cpp) continue;
    const spans = (functions ?? []).sort((a,b) => a.line - b.line || (b.end ?? 0) - (a.end ?? 0));
    const active: ImpactFunction[] = [];
    let i = 0;
    for (const block of blocks(file.gitDiff, head.get(file.file)?.split("\n") ?? [],
      base.get(file.previousFilename ?? file.file)?.split("\n") ?? [])) {
      if (cpp) {
        const n = block.added.findIndex(s=>/^#\s*define\s+\w+\s+namespace\s+\w+\s*\{$/.test(s));
        if (n>=0) {
          namespaceContext = true;
          context = {summary:"A preprocessor macro now opens a C++ namespace. Compiler definitions can change the exported symbol names. The graph uses the source defaults.",
            question:"Can a downstream project compile and link both with the default namespace and with a custom namespace?",
            evidence:{file:file.file,line:block.line+n,text:block.added[n]}};
        }
      }
      if (!block.added.some(code)) continue;
      if (file.file.endsWith(".php") && block.added.some(s=>/^public\s+function\s+\w+\(.*\).*;$/.test(s))) {
        // A single PHP insertion can contain more than one contract method.
        for (const fn of spans) {
          const text = block.added[fn.line-block.line];
          if (candidates.length>=800) break;
          if (fn.status!=="added" || !text || !/^public\s+function\s+\w+\(.*\).*;$/.test(text)) continue;
          const owner = fn.name.split(".")[0];
          if (!/^\w+$/.test(owner) || !new RegExp("^\\s*interface\\s+"+owner+"\\b","m").test(head.get(file.file)!)) continue;
          candidates.push({score:95,edit:{fn,line:fn.line,after:concise(text),
            explanation:fn.name+" becomes part of the interface contract. Implementations and test doubles must support its signature.",
            question:"Which implementations and mocks of "+owner+" still assume that "+fn.name.split(".").at(-1)+" is optional?"}});
        }
      }
      const pos = block.line + block.added.findIndex(code);
      while (i < spans.length && spans[i].line <= pos) active.push(spans[i++]);
      while (active.length && (active.at(-1)!.end ?? active.at(-1)!.line) < pos) active.pop();
      const fn = active.at(-1);
      if (!fn || candidates.length >= 800) continue;
      const entry = explain(fn, block);
      if (entry && fn.movedFrom && entry.score<20) {
        entry.edit.explanation = "The implementation previously under "+fn.movedFrom.name+" now appears in "+fn.name+". Check the new call site.";
        entry.score = 65;
      }
      if (entry) candidates.push(entry);
    }
  }
  for (const fn of analysis.changed) {
    if (fn.isTest || fn.testSupport || fn.revision !== "head" || !fn.file.endsWith(".py") || !fn.name.endsWith(".__reduce__")) continue;
    const lines = head.get(fn.file)?.split("\n").slice(fn.line-1,fn.end ?? fn.line);
    const index = lines?.findIndex(text=>/^\s*return self\.\w+\s*$/.test(text)) ?? -1;
    if (lines && index >= 0 && fn.status === "added") candidates.push({score:91,edit:{fn,line:fn.line+index,after:concise(lines[index].trim()),
      explanation:"This class now tells Python how to reconstruct an object during copying or unpickling.",
      question:"Do shallow copies, deep copies and pickle round trips preserve the identity that callers rely on?"}});
  }
  const testFiles = new Set(analysis.testMap?.edited.map(t=>t.test.file));
  if (!context && !analysis.partial && analysis.commentOnly?.length && !changes.size && testFiles.size &&
      data.nodes.filter(f=>f.type==="File").every(f=>analysis.commentOnly?.includes(f.file) ||
        (testFiles.has(f.file) && /(?:^|\/)(?:tests?|__tests__|specs?)\/|[._-](?:test|spec)\./i.test(f.file))) &&
      analysis.changed.every(f=>f.isTest || f.testSupport)) {
    const example = analysis.testMap.edited.find(t=>t.example && t.exampleLine && t.assertion);
    context = {summary:"The production edits identified here are comments. The executable change is in the tests.",
      ...(example && {evidence:{file:example.test.file,line:example.exampleLine!,text:example.example!},
        question:"Would "+example.test.name+" catch a regression if the test environment did not supply this setup?"})};
  }
  const chosen = new Set<string>();
  const edits: GuideEdit[] = [];
  // A wording-only edit can be a real output change. Leave it in Blast
  // radius but lead with the changed scenarios when they exist.
  if (context?.evidence && candidates.every(c=>c.score <= (namespaceContext ? 12 : 1)))
    return {edits,context};
  const destinations = new Set(analysis.paths.map(p=>p.edges.at(-1)?.to.id));
  for (const {edit,score} of candidates.sort((a,b) => b.score - a.score ||
    Number(destinations.has(b.edit.fn.id))-Number(destinations.has(a.edit.fn.id)))) {
    if (chosen.has(edit.fn.id) || (edits.length && score < 20 && candidates[0].score >= 20) ||
        (edit.question && edits.some(e=>e.question === edit.question && e.explanation === edit.explanation))) continue;
    chosen.add(edit.fn.id);
    edits.push(edit);
    if (edits.length === 3) break;
  }
  let path: ImpactPath | undefined, best = -Infinity;
  const scores = new Map<string,number>();
  const focus = new Map(analysis.testMap?.focus?.map(h=>[h.test.id+"\n"+h.target.id,h]));
  for (const p of analysis.paths) {
    const start = p.edges[0].from, target = p.edges.at(-1)!.to;
    const hint = focus.get(start.id+"\n"+target.id);
    const score = (hint ? hint.different ? -100 : 36 : 0) + (target.id === edits[0]?.fn.id ? 120 : 0) + (p.revision === "head" ? 80 : 0)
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
  // The reading order must belong to the visible change. Keep separate
  // type references and historical call paths out of the runtime summary.
  if (edits.length) path = edits[0].path;
  for (const edit of edits) {
    const hints = analysis.testMap?.focus?.filter(h=>h.target.id===edit.fn.id) ?? [];
    const other = hints.filter(h=>h.different);
    if (other.length) edit.testNote = other.length+" linked test call"+(other.length===1?" passes":"s pass")+" a different flag from those named by the new guard. Inspect the arguments in Tests.";
    else if (hints.length) {
      const named = hints.find(h=>h.test.id===edit.path?.edges[0].from.id) ?? hints[0];
      edit.testNote = named.test.name+" · "+named.detail;
    }
  }
  // A changed case label can expose an existing guarded assignment. Quote
  // the actual guard and outcome only when both are inside this same arm.
  for (const edit of edits) {
    if (!edit.fn.file.endsWith(".rb") || !edit.after.startsWith("when ") || !edit.question) continue;
    const next = head.get(edit.fn.file)?.split("\n").slice(edit.line, Math.min(edit.line+8,edit.fn.end ?? edit.line)) ?? [];
    for (let i=0; i<next.length-1; i++) {
      if (/^\s*(?:when|else|end)\b/.test(next[i])) break;
      const guard = /^\s*if (.{1,80})$/.exec(next[i]);
      const assign = /^\s*([\w.]+(?:\[\d+\])?)\s*=\s*(\d+|true|false|nil)\s*$/.exec(next[i+1]);
      if (guard && assign) {
        edit.question = "When "+guard[1].trim()+", should the newly accepted input also set "+assign[1]+" to "+assign[2]+"?";
        break;
      }
    }
  }
  // Distinguish test reachability from evidence about the specific option.
  // Count literal mentions in test source, without treating them as executions.
  for (const edit of edits) {
    const field = /\.(\w+)\.bind\(this\)/.exec(edit.after)?.[1];
    if (!field || field.length > 80 || !edit.question) continue;
    const seen = new Map<string, ImpactFunction>();
    for (const p of analysis.paths) {
      const test = p.edges[0]?.from;
      if (test?.isTest && p.revision === "head" && p.edges.at(-1)?.to.id === edit.fn.id) seen.set(test.id,test);
    }
    if (seen.size < 2 || seen.size > 1000) continue;
    const pattern = new RegExp("\\b"+field+"\\b");
    const byFile = new Map<string,string[]>();
    let mentions = 0, checked = 0;
    for (const test of seen.values()) {
      const file = head.get(test.file);
      if (!file || !test.end || test.end-test.line > 500) continue;
      if (!byFile.has(test.file)) byFile.set(test.file,file.split("\n"));
      if (byFile.get(test.file)!.slice(test.line-1,test.end).some(row=>pattern.test(row))) mentions++;
      checked++;
    }
    if (checked === seen.size) edit.testNote = "Of "+checked+" tests with a path to this function, "+mentions+" mention"+(mentions===1?"s":"")+" "+field+" in the test source. A mention alone cannot confirm branch coverage.";
  }
  const pair = analysis.traitChanges?.[0];
  // The two library contracts have different units. Avoid assigning these
  // semantics to an unrelated local trait that happens to be called Stream.
  if (pair?.method === "size_hint" && pair.retainedTrait === "http_body::Body" &&
      (pair.removedTrait === "futures_core::Stream" ||
       (pair.removedTrait === "Stream" &&
        /^use futures_core::(?:Stream|\{[^}]*\bStream\b[^}]*\});/m.test(head.get(pair.retained.file) ?? "")))) {
    return {edits, path, traitNote: "Stream::size_hint estimates the number of items. The HTTP body reports bytes. A single stream item can carry several bytes, so the byte count cannot tell you the item count."};
  }
  return {edits, path, ...(context && {context})};
}
