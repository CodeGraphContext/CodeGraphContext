import type { PRGraphData, PRNode } from "./pr-mock-data";
import type { CodeGraph, CodeNode, ImpactEdge, ImpactFunction, ImpactPath, ImpactReport, TraitChange } from "./pr-impact-types";

type Revision = ImpactFunction["revision"];
type Span = { fn: ImpactFunction; end: number };
const MAX_HOPS = 8;
const MAX_TARGETS_PER_CALLER = 4;
// A parameterized test may exercise a family of overloads. Preserve each
// destination up to the per-test and global traversal bounds.
const MAX_TARGETS_PER_TEST = 16;
const MAX_PATHS = 10000;

// A helper in a tests/ directory is not necessarily a test. Prefer the
// parser's test annotations and framework registrations over filename guesses.
function isTest(node: CodeNode) {
  if (node.isTest != null) return node.isTest;
  if (/\.py$/i.test(node.file)) return /^test(?:_|$|[A-Z])/.test(node.name);
  if (/_test\.go$/i.test(node.file)) return /^Test(?:[A-Z_]|$)/.test(node.name);
  return /(?:^|\/)(?:tests?|specs?|__tests__)\/|[._-](?:test|spec)\.|(?:Test|Tests)\./i.test(node.file)
    && /^(?:test|spec|it)(?:[A-Z_ ]|$)/.test(node.name);
}

// A test helper is allowed inside a path, never as its production endpoint.
function inTestTree(file: string) {
  return /(?:^|\/)(?:tests?|specs?|__tests__|fixtures?|testdata|test_support|testutils|__mocks__|features\/(?:support|step_definitions)|[^/]*\.tests?)\//i.test(file)
    || /(?:^|\/)(?:test_[^/]*|conftest\.py|features\/step_definitions\.rb)$|[._-](?:test|spec)s?\.[^/]+$/i.test(file)
    || /(?:Tests?|Spec)\.(?:cs|java|php|kt)$/.test(file);
}

type Sources = { head: {path:string; content:string}[]; base: {path:string; content:string}[] };

function identity(node: CodeNode, file = node.file) {
  const sig = node.signature;
  return sig ? [file, sig.name, sig.genericArity, sig.parameters] : [file, node.qualifiedName || node.name];
}

// Preserve exact identities first. A secondary key must select precisely one
// definition in each revision, including overloaded names and repeated bodies.
function continuity(data: PRGraphData, head: CodeGraph, base: CodeGraph, renames: Map<string,string>, sources?: Sources) {
  const corresponding = new Map<number,CodeNode>();
  const moved = new Map<number,CodeNode>();
  if (head.truncated || base.truncated) return { corresponding, moved };
  const beforeFiles = new Set(base.files), afterFiles = new Set(head.files);
  const edited = new Set(data.nodes.filter(f => f.type === "File" && f.prZone === "direct" &&
    (f.status === "added" || beforeFiles.has(f.previousFilename ?? f.file)) &&
    (f.status === "deleted" || afterFiles.has(f.file))).map(f => f.file));
  type Candidates = Map<string,CodeNode|null>;
  function record(map: Candidates, key: string, node: CodeNode) {
    map.set(key, map.has(key) ? null : node);
  }
  function candidates(graph:CodeGraph, old:boolean) {
    const keys = new Map<string, CodeNode|null>(), scopes = new Map<string,CodeNode|null>();
    for (const node of graph.nodes) {
      if (node.type !== "Function" || !node.line_number) continue;
      const file = old ? renames.get(node.file) ?? node.file : node.file;
      if (!edited.has(file)) continue;
      record(keys,JSON.stringify(identity(node,file)),node);
      const sig = node.signature;
      const prefix = sig?.name.match(/^(\w+)::/)?.[1];
      if (!sig || !prefix || !/\.(?:h|hpp|hh|hxx|cc|cpp|cxx|ipp|inl)$/i.test(file)) continue;
      // e.g. project::draw(project::Color) vs project::draw(Color).
      // Keep nested, external and conflicting overloads separate.
      const params = sig.parameters.map(p => p.replace(/(?<![\w:])(\w+)::/g,
        (token,scope) => scope === prefix ? "" : token));
      record(scopes,JSON.stringify([file,sig.name,sig.genericArity,params]),node);
    }
    return { keys, scopes };
  }
  const before = candidates(base,true), after = candidates(head,false);
  const oldOnly = new Set<CodeNode>(), newOnly = new Set<CodeNode>();
  for (const [key,value] of before.keys) if (value && !after.keys.has(key)) oldOnly.add(value);
  for (const [key,value] of after.keys) if (value && !before.keys.has(key)) newOnly.add(value);
  for (const [key,old] of before.scopes) {
    const next = after.scopes.get(key);
    if (old && next && oldOnly.has(old) && newOnly.has(next)) {
      corresponding.set(old.id,next);
      oldOnly.delete(old); newOnly.delete(next);
    }
  }
  if (!sources || !oldOnly.size || !newOnly.size) return { corresponding,moved };

  // If a method moved onto a receiver field, normalize that field only when
  // the caller switches to it in the same replacement block. Do not equate
  // arbitrary receiver changes in otherwise similar implementations.
  const redirects = new Map<string,{name:string;receiver:string}|null>();
  for (const file of data.nodes) {
    const blocks = (file.gitDiff ?? "").split(/^(?![+-]).*$/m);
    for (const block of blocks) {
      if (block.length > 2048) continue;
      const pair = /^-.*\b(self|this)\.(\w+)\(([^\n]*)\n(?=\+)/m.exec(block);
      if (!pair) continue;
      const updated = block.slice(pair.index+pair[0].length).split("\n-",1)[0]
        .replace(/^\+/gm,"").replace(/\s/g,"");
      const call = /\b(self|this)\.(\w+)\.(\w+)\((.*)/.exec(updated);
      if (!call || pair[1] !== call[1] || pair[3].replace(/\s/g,"") !== call[4]) continue;
      const name = call[3], receiver = call[1]+"."+call[2];
      const key = (file.previousFilename ?? file.file)+"\n"+pair[2];
      const prior = redirects.get(key);
      redirects.set(key, prior === null || prior && (prior.name !== name || prior.receiver !== receiver)
        ? null : {name,receiver});
    }
  }
  function bodies(nodes:Set<CodeNode>, files:Sources["head"], old:boolean) {
    const contents = new Map(files.map(f=>[f.path,f.content]));
    const lines = new Map<string,string[]>();
    const results = new Map<string, CodeNode|null>();
    for (const node of nodes) {
      if (!node.end_line || node.end_line - node.line_number! > 400 || node.rustImpl || node.typeOnly ||
          node.testSupport || isTest(node) || inTestTree(node.file) || !/^\w+$/.test(node.name)) continue;
      if (!lines.has(node.file)) lines.set(node.file,contents.get(node.file)?.split("\n") ?? []);
      const text = lines.get(node.file)!.slice(node.line_number!-1,node.end_line).join("\n");
      if (text.length < 32 || text.length > 24000) continue;
      const name = /\b(\w+)\s*\(/.exec(text);
      if (!name || name[1] !== node.name) continue;
      const parts: string[] = (text.slice(0,name.index)+"("+text.slice(name.index+name[0].length))
        .match(/"(?:\\[^\n]|[^"\\\n])*"|\w+|[^\s]/g) ?? [];
      if (parts.length < 14) continue;
      const sig = node.signature;
      const key = JSON.stringify([node.file.split(".").pop(),sig?.genericArity,sig?.parameters]);
      // The formatter may add a trailing comma to a multiline Rust declaration.
      if (node.file.endsWith(".rs")) {
        const end = parts.indexOf(")");
        if (parts[end-1] === ",") parts.splice(end-1,1);
      }
      const body = parts.join(" ");
      const redirect = old && redirects.get(node.file+"\n"+node.name);
      if (redirect) {
        const [root,field] = redirect.receiver.split(".");
        record(results,key+body.split(root+" . "+field+" . ").join(root+" . "),node);
      } else record(results,key+body,node);
    }
    return results;
  }
  const previous = bodies(oldOnly,sources.base,true), current = bodies(newOnly,sources.head,false);
  for (const [key,old] of previous) {
    const next = current.get(key);
    if (!old || !next || corresponding.has(old.id)) continue;
    const redirect = redirects.get(old.file+"\n"+old.name);
    if (redirect && redirect.name !== next.name) continue;
    corresponding.set(old.id,next);
    moved.set(next.id,old);
  }
  return { corresponding,moved };
}

// Parser ids are local to a worker. Match definitions by qualified name within
// the same logical file, preserving overloads and GitHub's explicit renames.
function indexGraph(graph: CodeGraph, revision: Revision, renames: Map<string, string>, pairs: ReturnType<typeof continuity>) {
  const byNode = new Map<number, ImpactFunction>();
  const byFile = new Map<string, Span[]>();
  const symbols = new Map<string, ImpactFunction>();
  const hashes = new Map<string, number>();
  const impls = new Map<string, { fn: ImpactFunction; type: string; trait: string; method: string; key: string }>();
  const ordinals = new Map<string, number>();
  for (const node of graph.nodes) {
    if (node.type !== "Function" || !node.line_number) continue;
    const file = renames.get(node.file) ?? node.file;
    const name = node.qualifiedName || node.name;
    const previous = revision === "head" && pairs.moved.get(node.id);
    const current = revision === "base" && pairs.corresponding.get(node.id);
    const keyParts = current ? identity(current) : identity(node,file);
    const key = JSON.stringify(keyParts);
    const ordinal = ordinals.get(key) ?? 0;
    ordinals.set(key, ordinal + 1);
    const test = isTest(node);
    const fn: ImpactFunction = {
      id: JSON.stringify([...keyParts, ordinal]), name, file: node.file, line: node.line_number,
      status: "unchanged", isTest: test, revision, end: node.end_line,
      ...(previous && {movedFrom:{name:previous.qualifiedName ?? previous.name,file:previous.file,line:previous.line_number!}}),
      ...(node.typedValue && {typedValue:true}),
      ...(node.typeOnly && {typeOnly:true}),
      ...(!test && (node.testSupport || inTestTree(node.file)) && {testSupport:true}),
    };
    byNode.set(node.id, fn);
    symbols.set(fn.id, fn);
    if (node.rustImpl) impls.set(fn.id, { fn, ...node.rustImpl, method: node.name,
      key: JSON.stringify([file, node.rustImpl.type, node.name]) });
    if (node.sourceHash != null) hashes.set(fn.id, node.sourceHash);
    if (!byFile.has(node.file)) byFile.set(node.file, []);
    byFile.get(node.file)!.push({ fn, end: node.end_line ?? fn.line });
  }

  const edges = new Map<string, ImpactEdge>();
  const chained = new Set<string>();
  for (const link of graph.links) {
    if (link.type !== "CALLS") continue;
    const from = byNode.get(link.source);
    const to = byNode.get(link.target);
    if (!from || !to || from.typeOnly || to.typeOnly) continue;
    if (link.chained) chained.add(to.id);
    // Count each caller/callee relationship once, even after line shifts.
    const key = from.id + "\n" + to.id;
    const current = edges.get(key);
    if (!current || (current.inferred && link.confidence === "resolved")) {
      edges.set(key, { from, to, line: link.line_number, inferred: link.confidence !== "resolved" });
    }
  }
  const incoming = new Map<string, ImpactEdge[]>();
  for (const edge of edges.values()) {
    if (!incoming.has(edge.to.id)) incoming.set(edge.to.id, []);
    incoming.get(edge.to.id)!.push(edge);
  }
  // Break shortest-path ties in favour of a chained operation over the
  // initial factory call, retaining both edges for graph exploration.
  if (chained.size) for (const paths of incoming.values()) {
    paths.sort((a,b) => Number(chained.has(b.from.id)) - Number(chained.has(a.from.id)));
  }
  return { byFile, symbols, hashes, impls, edges, incoming, files: new Set(graph.files), revision,
    comments:graph.commentLines, truncated: graph.truncated };
}
type GraphIndex = ReturnType<typeof indexGraph>;

// A deleted override can have a surviving namesake. Only describe it as
// unchanged when both snapshots contain the same method body.
function compareTraits(base: GraphIndex, head: GraphIndex): TraitChange[] {
  const removed = new Map<string, typeof base.impls>();
  for (const [id, item] of base.impls) {
    if (item.fn.status !== "deleted") continue;
    if (!removed.has(item.key)) removed.set(item.key, new Map());
    removed.get(item.key)!.set(id, item);
  }
  const pairs: TraitChange[] = [];
  for (const [id, item] of head.impls) {
    const candidates = removed.get(item.key);
    if (!candidates || item.fn.status !== "unchanged" || !head.hashes.has(id) ||
        head.hashes.get(id) !== base.hashes.get(id)) continue;
    for (const prior of candidates.values()) {
      if (prior.trait === item.trait) continue;
      pairs.push({ removed: prior.fn, retained: item.fn, method: item.method,
        type: item.type, removedTrait: prior.trait, retainedTrait: item.trait });
      if (pairs.length === 32) return pairs;
    }
  }
  return pairs;
}

function patchLines(file: PRNode) {
  const oldLines: number[] = [];
  const newLines: number[] = [];
  let before = 0, after = 0, inHunk = false;
  for (const line of file.gitDiff?.split("\n") ?? []) {
    const match = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (match) {
      before = Number(match[1]);
      after = Number(match[2]);
      inHunk = true;
    } else if (inHunk) {
      if (line[0] === "+") newLines.push(after++);
      if (line[0] === "-") oldLines.push(before++);
      if (line[0] === " ") { before++; after++; }
    }
  }
  const partial = (!inHunk && !(file.additions === 0 && file.deletions === 0))
    || (file.additions != null && file.additions !== newLines.length)
    || (file.deletions != null && file.deletions !== oldLines.length);
  return { oldLines, newLines, partial };
}

// Definition ranges from a syntax tree nest or are disjoint. Sweep line
// coordinates so an edit to a nested function doesn't dirty its parent.
function markLines(spans: Span[], lines: number[], touched: Set<string>) {
  spans.sort((a, b) => a.fn.line - b.fn.line || b.end - a.end);
  const active: Span[] = [];
  let cursor = 0;
  for (const line of lines) {
    while (cursor < spans.length && spans[cursor].fn.line <= line) active.push(spans[cursor++]);
    while (active.length && active[active.length - 1].end < line) active.pop();
    if (active.length) touched.add(active[active.length - 1].fn.id);
  }
}

function classify(data: PRGraphData, head: GraphIndex, base: GraphIndex, notes: Set<string>) {
  const changed = new Map<string, ImpactFunction>();
  const comparable = new Set<string>();
  const commentOnly: string[] = [];
  for (const file of data.nodes) {
    if (file.type !== "File" || file.prZone !== "direct") continue;
    const oldName = file.previousFilename ?? file.file;
    const oldSpans = base.byFile.get(oldName) ?? [];
    const newSpans = head.byFile.get(file.file) ?? [];
    const diff = patchLines(file);
    const filter = (lines:number[], comments?: Set<number>) => lines.filter(n => !comments?.has(n));
    const oldCode = filter(diff.oldLines, base.comments?.get(oldName));
    const newCode = filter(diff.newLines, head.comments?.get(file.file));
    const existing = file.status === "modified" && !file.previousFilename && head.files.has(file.file) && base.files.has(oldName);
    if (existing && !diff.partial && (diff.oldLines.length || diff.newLines.length) && !oldCode.length && !newCode.length) {
      commentOnly.push(file.file);
      continue;
    }
    if (!oldSpans.length && !newSpans.length) continue;
    const complete = (head.files.has(file.file) || file.status === "deleted")
      && (base.files.has(oldName) || file.status === "added");
    if (!complete) notes.add("Some changed files have only one indexed revision. Their call changes are omitted.");
    const touched = new Set<string>();
    if (file.status !== "added" && file.status !== "deleted") {
      const { partial } = diff;
      if (partial) {
        // GitHub can omit diffs even for plain source. Compare like-for-like
        // function bodies when the source loader obtained both snapshots.
        for (const { fn } of newSpans) {
          const a = base.hashes.get(fn.id), b = head.hashes.get(fn.id);
          if (a != null && b != null && a !== b) touched.add(fn.id);
          if (base.symbols.has(fn.id) && (a == null || b == null)) {
            notes.add("GitHub omitted some patch lines. Changes inside existing functions may be missing.");
          }
        }
      }
      markLines(oldSpans, oldCode, touched);
      markLines(newSpans, newCode, touched);
    }
    for (const { fn } of [...oldSpans, ...newSpans]) {
      if (complete) comparable.add(fn.id);
      const previous = base.symbols.get(fn.id);
      const current = head.symbols.get(fn.id);
      if (current?.movedFrom) fn.status = "modified";
      else if (complete && !previous && (!base.truncated || file.status === "added")) fn.status = "added";
      else if (complete && !current && (!head.truncated || file.status === "deleted")) fn.status = "deleted";
      else if (touched.has(fn.id)) fn.status = "modified";
      if (fn.status !== "unchanged") changed.set(fn.id, current ?? fn);
    }
  }
  return { changed, comparable, commentOnly };
}

// Multi-source reverse BFS. Never splice a base edge into a head path. One
// shortest chain per origin/target suffices to explain a possible impact.
function trace(graph: GraphIndex, result: ImpactReport, seen: Map<string, Set<string>>, skipped: Set<string>, prior?: Map<string, ImpactEdge[]>) {
  const reached = new Map<string, Set<string>>();
  const queue: { fn: ImpactFunction; target: string; edges: ImpactEdge[] }[] = [];
  for (const fn of graph.symbols.values()) {
    if (fn.status !== "unchanged" && !fn.isTest && !fn.testSupport) queue.push({ fn, target: fn.id, edges: [] });
  }
  for (let i = 0; i < queue.length; i++) {
    const { fn, target, edges } = queue[i];
    for (const edge of graph.incoming.get(fn.id) ?? []) {
      const caller = edge.from;
      const targets = reached.get(caller.id) ?? new Set<string>();
      if (caller.id === target || targets.has(target)) continue;
      const shown = seen.get(caller.id) ?? new Set<string>();
      if (edges.length >= MAX_HOPS || targets.size >= (caller.isTest ? MAX_TARGETS_PER_TEST : MAX_TARGETS_PER_CALLER)
        || (result.paths.length >= MAX_PATHS && !shown.has(target))) {
        if (caller.isTest || caller.status === "unchanged") skipped.add(caller.id);
        continue;
      }
      targets.add(target);
      reached.set(caller.id, targets);
      const path = [edge, ...edges];
      if (!caller.isTest) queue.push({ fn: caller, target, edges: path });
      if (caller.testSupport) continue;
      if (prior && prior.size < MAX_PATHS) prior.set(caller.id + "\n" + target, path);
      if (shown.has(target)) continue;
      if (!shown.size) {
        if (caller.isTest) {
          // Historical paths remain inspectable, but only current tests count.
          if (graph.revision === "head") result.tests.push(caller);
        } else if (caller.status === "unchanged") result.callers.push(caller);
      }
      shown.add(target);
      seen.set(caller.id, shown);
      result.paths.push({ edges: path, revision: graph.revision });
    }
  }
}

function priority(path: ImpactPath) {
  const source = path.edges[0].from;
  if (source.isTest && source.status !== "unchanged") return 0;
  if (source.isTest) return 1;
  return source.status === "unchanged" ? 2 : 3;
}

export function analyzeImpact(data: PRGraphData, headGraph: CodeGraph, baseGraph: CodeGraph, sources?: Sources): ImpactReport {
  const notes = new Set<string>();
  const renames = new Map<string, string>();
  for (const file of data.nodes) if (file.previousFilename) renames.set(file.previousFilename, file.file);
  const pairs = continuity(data, headGraph, baseGraph, renames, sources);
  const head = indexGraph(headGraph, "head", new Map(),pairs);
  const base = indexGraph(baseGraph, "base", renames,pairs);
  const { changed, comparable, commentOnly } = classify(data, head, base, notes);
  const result: ImpactReport = {
    changed: [...changed.values()].sort((a, b) => Number(a.isTest) - Number(b.isTest)),
    callers: [], tests: [], paths: [], addedEdges: [], removedEdges: [], nearby: [], notes: [],
  };
  if (commentOnly.length) result.commentOnly = commentOnly;
  if (base.impls.size && head.impls.size && !base.truncated && !head.truncated) {
    const pairs = compareTraits(base, head);
    if (pairs.length) result.traitChanges = pairs;
  }
  // Give even uncalled definitions some navigable local context. Outgoing
  // dependencies are separate from the reverse-call blast radius.
  const nearbyCount = new Map<string, number>();
  for (const graph of [head, base]) {
    for (const edge of graph.edges.values()) {
      if (changed.get(edge.from.id) !== edge.from) continue;
      const count = nearbyCount.get(edge.from.id) ?? 0;
      if (count < 6) {
        result.nearby.push(edge);
        nearbyCount.set(edge.from.id, count + 1);
      }
    }
  }
  if (headGraph.truncated || baseGraph.truncated) {
    notes.add("CGC reached its indexing limit. The graph is partial and call changes are omitted.");
  } else {
    function delta(current: GraphIndex, previous: GraphIndex, output: ImpactEdge[]) {
      for (const [key, edge] of current.edges) {
        if (previous.edges.has(key)) continue;
        // Only compare relationships with evidence on both sides (or a
        // genuine file creation/deletion), never omissions due to file caps.
        const known = (fn: ImpactFunction) => comparable.has(fn.id) || previous.symbols.has(fn.id);
        if (known(edge.from) && known(edge.to) && (comparable.has(edge.from.id) || comparable.has(edge.to.id))) {
          output.push(edge);
        }
      }
    }
    delta(head, base, result.addedEdges);
    delta(base, head, result.removedEdges);
  }
  const seen = new Map<string, Set<string>>();
  const skipped = new Set<string>();
  trace(head, result, seen, skipped);
  const prior = new Map<string, ImpactEdge[]>();
  trace(base, result, seen, skipped, prior);
  for (const path of result.paths) {
    if (path.revision !== "head") continue;
    const origin = path.edges[0].from;
    if (origin.status === "added") continue;
    // Look up a separate trace. Never join a base call to a head call.
    for (let i = path.edges.length - 1; i >= 0; i--) {
      const to = path.edges[i].to;
      if (to.status === "added") continue;
      const original = prior.get(origin.id + "\n" + to.id);
      if (original) path.previous = original;
      break;
    }
  }
  if ([...skipped].some(id => !seen.has(id))) {
    notes.add(`Some callers fall outside the limit of ${MAX_HOPS} calls or ${MAX_PATHS.toLocaleString("en-US")} paths.`);
  }
  result.paths.sort((a, b) => Number(a.revision === "base") - Number(b.revision === "base")
    || priority(a) - priority(b) || a.edges.length - b.edges.length);
  result.notes = [...notes];
  return result;
}
