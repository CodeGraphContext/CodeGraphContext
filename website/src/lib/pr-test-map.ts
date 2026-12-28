import type { ImpactFunction, ImpactPath, PRAnalysis, TraitChange } from "./pr-impact-types";
import type { PRGraphData } from "./pr-mock-data";

export interface TestEvidence {
  test: ImpactFunction;
  kind: "path" | "related" | "unresolved";
  target?: ImpactFunction;
  path?: ImpactPath;
  reason: string;
  assertion?: string;
  example?: string;
  exampleLine?: number;
  testLine?: number;
  targetLine?: number;
}

export interface TestMap {
  edited: TestEvidence[];
  unchanged: ImpactFunction[];
  removed: ImpactFunction[];
  /** Call-path relevance only. Neither a token match nor a literal argument proves execution. */
  focus?: { test: ImpactFunction; target: ImpactFunction; line: number; detail: string; different?: boolean }[];
}

type Source = { path: string; content: string };
type Lines = Map<number, string>;
type Term = { line: number; key: boolean; argument: boolean };
type Match = { target: ImpactFunction; term: Term };
type Index = Map<string, Match[]>;

// Keep the patch and source in agreement. Only new lines in a changed
// definition can supply lexical evidence. A removed option is not a new link.
function edits(data: PRGraphData, head: Map<string, string[]>, functions: ImpactFunction[]) {
  const files = new Map<string, ImpactFunction[]>();
  for (const fn of functions) {
    if (!files.has(fn.file)) files.set(fn.file, []);
    files.get(fn.file)!.push(fn);
  }
  const result = new Map<string, Lines>();
  for (const file of data.nodes) {
    const source = head.get(file.file), spans = files.get(file.file);
    if (!source || !spans || !file.gitDiff || file.type !== "File") continue;
    spans.sort((a,b) => a.line - b.line || (b.end ?? b.line) - (a.end ?? a.line));
    const active: ImpactFunction[] = [];
    let line = 0, next = 0;
    for (const row of file.gitDiff.split("\n")) {
      const header = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(row);
      if (header) { line = Number(header[1]); continue; }
      if (!line) continue;
      if (row.startsWith(" ")) { line++; continue; }
      if (!row.startsWith("+")) continue;
      const pos = line++;
      const text = source[pos-1]?.trim();
      if (!text || text.length > 600 || row.slice(1).trim() !== text) continue;
      while (next < spans.length && spans[next].line <= pos) active.push(spans[next++]);
      while (active.length && (active.at(-1)!.end ?? active.at(-1)!.line) < pos) active.pop();
      const fn = active.at(-1);
      if (!fn) continue;
      if (!result.has(fn.id)) result.set(fn.id, new Map());
      const lines = result.get(fn.id)!;
      if (lines.size < 180) lines.set(pos, text);
    }
  }
  return result;
}

const generic = new Set(("assert async await catch class const create default delete describe error except export extends false finally format function " +
  "import include input instance instanceof isinstance lambda length match message module number object option options output param params print " +
  "public raise request require response result return runner server should static string super switch throw throws undefined unknown value values while " +
  "context status expected actual equal equals assertequal expect client config command headers boolean interface").split(" "));

// Look past documentation, decorators and bare declaration lines when
// choosing a source destination. Keep the actual coordinates in the PR.
function* statements(lines: Lines): Generator<{line: number; text: string}, undefined> {
  let block = "";
  for (const [line, text] of lines) {
    if (block) {
      if (text.includes(block)) block = "";
      continue;
    }
    const marker = /^(?:\/\*|"""|''')/.exec(text)?.[0];
    if (marker) {
      const end = marker === "/*" ? "*/" : marker;
      if (!text.includes(end, marker.length)) block = end;
      continue;
    }
    if (/^(?:#|\/\/|\*|@|[{}()[\];,]+$)/.test(text)) continue;
    if (/^(?:(?:async )?def |func |(?:export )?(?:async )?function )/.test(text) && /[:{]$/.test(text)) continue;
    if (/=>\s*\{?$/.test(text)) continue;
    yield { line, text };
  }
}

// Ignore test descriptions and ordinary string contents. Quoted keys in
// guards and lookups can pair with actual object fields in tests.
function terms(lines: Lines) {
  const found = new Map<string, Term>();
  for (const {line, text} of statements(lines)) {
    for (const part of text.matchAll(/\/\/.*|#.*|\/\*.*?\*\/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`|[\w$]+/g)) {
      const token = part[0];
      if (token.startsWith("#") || token.startsWith("/")) continue;
      const quoted = /^['"`]/.test(token);
      const name = quoted ? token.slice(1,-1) : token;
      if (!/^[a-zA-Z_]\w{4,59}$/.test(name) || generic.has(name.toLowerCase())) continue;
      const before = text.slice(0,part.index), after = text.slice(part.index! + token.length);
      const key = quoted && /(?:[=!]==?|\[)\s*$/.test(before);
      const argument = /^\s*(?::|=(?!=|>))/.test(after);
      if (quoted && !key && !argument) continue;
      const prev = found.get(name);
      if (!prev || (key && !prev.key) || (argument && !prev.argument)) {
        found.set(name, { line, key: key || !!prev?.key, argument: argument || !!prev?.argument });
      }
      if (found.size >= 96) return found;
    }
  }
  return found;
}

// Evidence for runner-driven tests is explicitly separate from CALLS. Require
// an assertion and either two shared identifiers or a named, exercised key.
// A common name or an equally plausible alternative stays unresolved.
function related(test: ImpactFunction, rows: Lines, index: Index) {
  const scores = new Map<string, { target: ImpactFunction; line: number; score: number; names: string[]; distinctive: boolean }>();
  for (const [name, usage] of terms(rows)) {
    const candidates = index.get(name);
    if (!candidates || candidates.length > 6) continue;
    for (const {target, term} of candidates) {
      const item = scores.get(target.id) ?? { target, line: term.line, names: [], score: 0, distinctive: false };
      const named = test.name.toLowerCase().includes(name.toLowerCase());
      const keyed = term.key && usage.argument;
      item.distinctive ||= candidates.length === 1 && named && (keyed || (name.length >= 9 && /[a-z][A-Z]/.test(name)));
      item.score += (keyed ? 5 : 0) + (candidates.length === 1 ? 3 : 1) + (name.length >= 12 ? 2 : 0);
      if (keyed || candidates.length === 1) item.line = term.line;
      item.names.push(name);
      scores.set(target.id,item);
    }
  }
  const [first, second] = [...scores.values()].sort((a,b) => b.score - a.score);
  if (!first || first.score === second?.score || (!first.distinctive && (first.names.length < 2 || first.score < 4))) return;
  return {
    target: first.target, targetLine: first.line,
    reason: "The edited test and implementation both reference " + first.names.slice(0,3).join(", ") + ". No call path was resolved.",
  };
}

// In adjacent loops, a literal from a completed case can contradict the
// selected assertion. Prefer a collection bound by an enclosing loop. A
// missing or unchanged binding must not fall back to an unrelated input.
function loopExample(test: ImpactFunction, source: string[], stop: number, added: Lines) {
  if (!/\.(?:java|cs|[cm]?[jt]sx?)$/.test(test.file)) return;
  if (!source.slice(test.line-1, stop-1).some(line=>/^\s*for(?:each)?\s*\(/.test(line))) return;
  type Scope = { vars: Map<string,number>; collection?: number };
  const stack: Scope[] = [{ vars:new Map() }];
  for (let n=test.line; n<stop; n++) {
    const raw = source[n-1];
    if (raw.length>1000 || raw.includes("/*")) return {};
    const code = raw.replace(/\/\/.*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60[^\x60]*\x60/g," ");
    const binding = /^\s*(?:[\w.$<>,?]+(?:\[\])*\s+)*([$\w]+)\s*=(?![=>])/.exec(code);
    if (binding) stack.at(-1)!.vars.set(binding[1],n);
    const loop = /^\s*for(?:each)?\s*\([^(){};]+?(?::|\s(?:of|in)\s)\s*([$\w]+)\s*\)\s*\{/.exec(code);
    for (const brace of code.matchAll(/[{}]/g)) {
      if (brace[0]==="}") {
        if (stack.length===1) return;
        stack.pop();
      } else {
        const scope: Scope = {vars:new Map()};
        if (loop && brace.index===loop[0].length-1) {
          scope.collection=0;
          for (let i=stack.length-1;i>=0;i--) {
            const line=stack[i].vars.get(loop[1]);
            if (line) { scope.collection=line; break; }
          }
        }
        stack.push(scope);
      }
    }
  }
  for (const scope of stack.reverse()) {
    if (scope.collection===undefined) continue;
    const example=added.get(scope.collection);
    return example && example.length<=170 ? {example,exampleLine:scope.collection} : {};
  }
}

function assertionIn(test: ImpactFunction, source: string[] = [], added?: Lines, callLine?: number) {
  let assertion: string | undefined, testLine = test.line, best = -1;
  const end = Math.min(test.end ?? test.line, test.line + 240, source.length);
  for (let line = test.line; line <= end; line++) {
    let value = source[line-1].trim();
    // Compiler checks are executable specifications of a type change.
    // Preserve the actual statement, including two adjacent negative cases.
    if (/\.[cm]?tsx?$/.test(test.file) && /^\/\/\s*@ts-expect-error\b/.test(value) && added?.has(line)) {
      const examples: string[] = [];
      for (let at=line; at<end && at<line+4; at+=2) {
        const directive = added.get(at), expr = added.get(at+1);
        if (!directive || !/^\/\/\s*@ts-expect-error\b/.test(directive) || !expr || expr.startsWith("//")) break;
        examples.push(directive,expr);
      }
      if (examples.length) return {assertion:examples.join("\n"), testLine:line};
    }
    if (value.length > 200 || /^(?:#|\/\/|\*|\/\*|"""|''')/.test(value)) continue;
    const php = /\.php$/i.test(test.file) && /^(?:\$this->|(?:self|static|Assert)::)assert[A-Z]\w*\s*\(/.test(value);
    const gtest = /\.(?:cc|cpp|hpp|h)$/i.test(test.file) && /^(?:EXPECT|ASSERT)_\w+\s*\(/.test(value);
    const ruby = /\.rb$/.test(test.file) && /\.(?:must|wont)_\w+\b|^expect\(.+\)\.to\b/.test(value);
    const cs = /\.cs$/.test(test.file) && /\.Should(?:Be|Equal|Throw|Not)\w*\s*\(/.test(value);
    const guard = /\.go$/.test(test.file) && /^if .+\{$/.test(value) && /^t\.(?:Fatal|Error)f?\(/.test(source[line]?.trim());
    const rust = /\.rs$/.test(test.file) && /^assert(?:_eq|_ne)?!\(/.test(value);
    if (/\.[cm]?[jt]sx?$/.test(test.file) && /^assert\.(?:deepStrictEqual|deepEqual)\(.*\{$/.test(value)) {
      const chunk = source.slice(line-1,Math.min(end,line+7)).map(s=>s.trim());
      const last = chunk.findIndex(s=>/^\}\);?$/.test(s));
      if (last>0 && chunk.slice(0,last+1).join("").length<400) value = chunk.slice(0,last+1).join("\n");
    }
    if (guard) {
      value += "\n" + source[line].trim();
      if (source[line+1]?.trim() === "}") value += "\n}";
    } else if (php || gtest || rust) {
      // PHPUnit and GoogleTest often split expected values across lines.
      // Show a bounded, complete statement at its actual starting line.
      for (let at = line + 1; !value.endsWith(";") && at <= Math.min(end, line + 5); at++) {
        const part = source[at-1].trim();
        if (!part || value.length + part.length >= 512 || /^(?:[{}]|\/\/|#|\/\*)/.test(part)) break;
        value += "\n" + part;
      }
      if (!value.endsWith(");")) continue;
    } else if (!ruby && !cs && !/^(?:(?:await )?(?:assert\b|assert[A-Z]|assert_(?:eq|ne)!\(|self\.assert|expect\(|t\.assert\.\w+\(|Assert\.\w+\(|(?:EXPECT|ASSERT)_\w+\(|t\.(?:is|deepEqual|true|false|throws|equal)\b|require\.(?:Equal|True|False)\b))/.test(value)) continue;
    if (/[({,]$/.test(value)) continue;
    const score = (added?.has(line) ? 3 : 0)
      + (value.includes("\n") ? 2 : 0) + (line === callLine ? 5 : 0) + (guard ? 3 : 0)
      + (/\bis\s+(?:copy\.(?:deep)?copy|pickle\.loads)\(|assert\.strictEqual\(this,/.test(value) ? 3 : 0)
      + (/==|\bin\b|\b(?:Equal|is|deepEqual)\(|\.to[A-Z]/.test(value) ? 1 : 0)
      + (/^assert\s.*["']/.test(value) ? 1 : 0);
    if (score > best) { assertion = value; testLine = line; best = score; }
  }
  // Show a real changed setup or parameter case alongside the assertion.
  // It is a source excerpt, never an inferred runtime observation.
  const loop = assertion && added && loopExample(test,source,testLine,added);
  if (loop) return { assertion, testLine, ...loop };
  let example: string | undefined, exampleLine: number | undefined, top = 0;
  for (const [n, text] of added ?? []) {
    if (!assertion || n >= testLine || text.length > 170 || text.length < 5 ||
        /^(?:#|\/\/|\*|@|def |async def |func |test\(|it\(|assert|require\.|self\.assert|["']{3})/.test(text)) continue;
    if (!/["'\x60]|\b(?:\d+|true|false|True|False)\b/.test(text)) continue;
    // Prefer associative input keys also present in the expected output
    // over incidental literals such as fixture dates.
    const expectedKey = /\.php$/i.test(test.file) && [...text.matchAll(/["'](\w+)["']\s*=>/g)]
      .some(([,key]) => assertion.includes('"' + key + '"') || assertion.includes("'" + key + "'"));
    const weight = (/^let \w+ = &?\[/.test(text) ? 8 : 0) + (/^\(.*[,)]$/.test(text) ? 6 : 0) + (/\w+\(.*\)\./.test(text) ? 6 : 0)
      + (n === callLine ? 7 : 0)
      + (expectedKey ? 8 : 0)
      + (/[:=]/.test(text) ? 2 : 0) + (/["']/.test(text) ? 2 : 0) + (/\d/.test(text) ? 1 : 0)
      + (/\b(?:get|post|request|query|invoke|call|run)\b|[Rr]equest\(/.test(text) ? 2 : 0);
    const score = weight + (/^\(\s*[[(].*,.*[\])]/.test(text) ? 3 : 0);
    if (score > top) { top = score; example = text; exampleLine = n; }
  }
  return { assertion, testLine, ...(example && {example, exampleLine}) };
}

// Rust assertion macros contain token trees. Two explicit trait calls on
// the same value are useful evidence, but can never connect a head test
// to a removed override via a call edge. Use only consecutive added lines.
function traitEvidence(test: ImpactFunction, rows: Lines, changes: TraitChange[]): TestEvidence | undefined {
  let best: TestEvidence | undefined;
  for (const [line, text] of rows) {
    const check = /^assert_(?:eq|ne)!\(([\w:]+)\(&(\w+)\),/.exec(text);
    const next = /^let (\w+) = ([\w:]+)\(&(\w+)\);$/.exec(rows.get(line+1) ?? "");
    if (!check || !next || check[2] !== next[3]) continue;
    const matches = changes.filter(c => c.retained.file === test.file &&
      check[1] === c.removedTrait+"::"+c.method && next[2] === c.retainedTrait+"::"+c.method);
    if (matches.length !== 1) continue;
    const block = [text, next[0]];
    for (let at = line+2; at <= line+4; at++) {
      const assertion = rows.get(at);
      if (!assertion || !/^assert_(?:eq|ne)!\(/.test(assertion) ||
          !assertion.slice(assertion.indexOf("(")+1).startsWith(next[1]+".")) break;
      block.push(assertion);
    }
    if (block.length < 3) continue;
    const setup = rows.get(line-1);
    const example = setup?.startsWith("let "+check[2]+" = ") ? setup : undefined;
    // Prefer an example with a literal input over an empty constructor.
    if (best && !example?.includes('"')) continue;
    const target = matches[0].removed;
    best = {test, kind:"related", target, targetLine:target.line, testLine:line,
      example, exampleLine:example ? line-1 : undefined, assertion:block.join("\n"),
      reason:"This test compares "+check[1]+" and "+next[2]+" on the same value. The removed override exists only before the PR."};
  }
  return best;
}

export function buildTestMap(data: PRGraphData, analysis: PRAnalysis, sources: {head: Source[]; base: Source[]}): TestMap {
  const changed = analysis.changed.filter(fn => fn.revision === "head" && (fn.status === "added" || fn.status === "modified"));
  const tests = changed.filter(fn => fn.isTest);
  const removed = analysis.changed.filter(fn => fn.isTest && fn.status === "deleted");
  const targets = new Set(changed.filter(fn => !fn.isTest && !fn.testSupport).map(fn => fn.id));
  const paths = new Map<string, Map<string, ImpactPath>>();
  const unchanged = new Map<string, ImpactFunction>();
  const rank = (path: ImpactPath) => path.edges.length + path.edges.filter(e => e.inferred).length * 10;
  for (const path of analysis.paths) {
    const origin = path.edges[0]?.from, target = path.edges.at(-1)?.to;
    if (!origin?.isTest || !target || target.isTest || target.testSupport || !targets.has(target.id) || path.revision !== "head") continue;
    if (path.edges.some((e,i) => e.from.revision !== "head" || e.to.revision !== "head" ||
      (i > 0 && e.from.id !== path.edges[i-1].to.id))) continue;
    if (origin.status === "unchanged") unchanged.set(origin.id, origin);
    if (!paths.has(origin.id)) paths.set(origin.id, new Map());
    const endpoints = paths.get(origin.id)!;
    const prior = endpoints.get(target.id);
    if (!prior || rank(path) < rank(prior)) endpoints.set(target.id, path);
  }


  const files = new Set(changed.map(fn => fn.file));
  for (const test of unchanged.values()) files.add(test.file);
  const head = new Map(sources.head.filter(s => files.has(s.path)).map(s => [s.path,s.content.split("\n")]));
  const lines = edits(data, head, changed);
  const index: Index = new Map();
  for (const fn of changed) {
    const rows = lines.get(fn.id);
    if (!rows || fn.isTest || fn.testSupport || fn.typeOnly || /(?:^|\/)(?:tests?|specs?|__tests__)\/|[._-](?:test|spec)\./i.test(fn.file)) continue;
    for (const [name,term] of terms(rows)) {
      if (!index.has(name)) index.set(name, []);
      const candidates = index.get(name)!;
      if (candidates.length < 7) candidates.push({target:fn,term});
    }
  }
  // Restrict branch hints to a changed condition and an existing graph path.
  // A method may be reached with a different flag, so never infer coverage
  // from a link or from a shared word in a test description.
  const focus: NonNullable<TestMap["focus"]> = [];
  const guards = new Map<string, {options: Set<string>; flags?: string[]; literal?: string; contract?: string}>();
  const constants = new Map<string,string | undefined>();
  for (const {path,content} of sources.head) {
    if (!path.endsWith(".cs")) continue;
    const classes = [...content.matchAll(/^[ \t]*(?:(?:public|internal|static|sealed|partial)\s+)*class\s+(\w+)/gm)];
    if (classes.length!==1) continue;
    for (const m of content.matchAll(/^[ \t]*(?:public|internal)\s+const string (\w+)\s*=\s*"([\w.-]{1,48})";/gm)) {
      const key = classes[0][1]+"."+m[1];
      constants.set(key,constants.has(key) ? undefined : m[2]);
    }
  }
  for (const fn of changed) {
    if (!targets.has(fn.id)) continue;
    const options = new Set<string>();
    let flags: string[] | undefined, literal: string | undefined, contract: string | undefined;
    for (const {text} of statements(lines.get(fn.id) ?? new Map())) {
      if (fn.file.endsWith(".php") && fn.status==="added" && /^public function \w+\(.*\).*;$/.test(text))
        contract = fn.name.split(".")[0];
      const arm = /^(\w+\.\w+)\s*=>/.exec(text);
      if (arm && fn.file.endsWith(".cs")) { literal = constants.get(arm[1]); continue; }
      if (!/\b(?:if|when|case|unless)\b/.test(text)) continue;
      for (const hit of text.matchAll(/\.(\w{4,})\b(?!\s*\()/g)) {
        if (!generic.has(hit[1].toLowerCase())) options.add(hit[1]);
      }
      const mask = /\bif\s*\(\s*\(\s*\w+\s*&\s*\(([\w |]+)\)\s*\)\s*!=\s*0/.exec(text);
      if (mask) flags = mask[1].split("|").map(v=>v.trim()).filter(Boolean);
    }
    if (options.size || flags?.length || literal || contract) guards.set(fn.id,{options,flags,literal,contract});
  }
  const focused = new Set<string>();
  let inspected = 0;
  for (const [id, targets] of paths) {
    if (inspected > 20_000) break;
    for (const path of targets.values()) {
      const test = path.edges[0].from, target = path.edges.at(-1)!.to;
      const check = guards.get(target.id);
      if (!check) continue;
      const source = head.get(test.file);
      if (!source) continue;
      const at = path.edges[0].line;
      if (check.flags && path.edges.length===1 && at) {
        // A different symbol could alias a flag. State exactly what was passed.
        const [owner,method] = target.name.split(".");
        const args = [...(source[at-1] ?? "").matchAll(/\.(\w+)\(\s*(\w+)\.(\w+)\s*\)/g)]
          .filter(m => m[1]===method && m[2]===owner);
        if (args.length===1) {
          const different = !check.flags.includes(args[0][3]);
          focus.push({test,target,line:at,different,detail:"This call passes "+args[0][3]+". The edited guard checks "+check.flags.join(" or ")+"."});
          if (!different) focused.add(id);
          break;
        }
      }
      const end = Math.min(test.end ?? test.line,test.line+150,source.length);
      let match = false;
      for (let line=test.line; line<=end && ++inspected<=20_000; line++) {
        const value = source[line-1].trim();
        if (value.length>300 || /^(?:#|\/\/|\*|\/\*|@)/.test(value)) continue;
        const code = value.replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\/\/.*|#.*/g," ");
        const option = code.match(/\b\w+\b/g)?.find(word=>check.options.has(word));
        const literal = check.literal && value.includes('"'+check.literal+'"');
        const mock = check.contract && /\b(?:mock|createMock|createStub|mockBuilder)\s*\(\s*(\w+)::class\b/i.exec(code)?.[1]===check.contract;
        if (!option && !literal && !mock) continue;
        focus.push({test,target,line,detail:mock ? "This test mocks "+check.contract+", whose contract changed." :
          literal ? 'Test source mentions "'+check.literal+'", the constant in the new switch case.' :
          "Test source mentions "+option+" from the edited condition."});
        focused.add(id);
        match=true;
        break;
      }
      if (match) break;
    }
  }
  const edited = tests.map((test): TestEvidence => {
    const endpoints = paths.get(test.id), rows = lines.get(test.id);

    // A wrapper may be closer to the test than the branch it exercises.
    // Use a shared key to choose among existing paths, never to add an edge.
    const hint = rows && related(test, rows, index);
    const matched = hint && endpoints?.get(hint.target.id);
    const path = matched ?? (endpoints && [...endpoints.values()].sort((a,b) => rank(a) - rank(b))[0]);
    const evidence = { test, ...assertionIn(test, head.get(test.file), rows, path?.edges[0].line) };
    if (path) {
      const target = path.edges.at(-1)!.to;
      const reason = path.edges.some(e => e.inferred) ? "Static path includes an inferred call." : "Static call path found.";
      const edits = lines.get(target.id);
      const targetLine = matched ? hint!.targetLine : (edits && statements(edits).next().value?.line) ?? target.line;
      return { ...evidence, kind:"path", reason, target, path, targetLine };
    }
    if (rows && analysis.traitChanges && test.file.endsWith(".rs")) {
      const comparison = traitEvidence(test, rows, analysis.traitChanges);
      if (comparison) return comparison;
    }
    if (evidence.assertion?.startsWith("//") && evidence.assertion.includes("@ts-expect-error")) {
      const refs = analysis.typeReferences?.filter(ref => ref.file===test.file && ref.line>=test.line && ref.line<=(test.end ?? test.line));
      if (refs?.length && refs.every(r=>r.target.id===refs[0].target.id)) {
        return {...evidence,kind:"related",target:refs[0].target,targetLine:refs[0].target.line,
          reason:"A type reference connects this compiler expectation to the edited declaration. This is a compile-time check."};
      }
    }
    if (hint && evidence.assertion) return { ...evidence, kind:"related", ...hint };
    return { ...evidence, kind:"unresolved", reason:"No path to a changed function was resolved in this index." };
  });
  const order = {path:0, related:1, unresolved:2};
  edited.sort((a,b) => order[a.kind] - order[b.kind]);
  const existing = [...unchanged.values()].sort((a,b)=>Number(focused.has(b.id))-Number(focused.has(a.id)));
  return { edited, unchanged: existing, removed, ...(focus.length && {focus}) };
}
