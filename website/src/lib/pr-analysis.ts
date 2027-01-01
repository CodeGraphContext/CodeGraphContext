import { expandNamespaces } from "./pr-namespaces";
import { parseFilesIntoGraph } from "./parser";
import { loadPRSources, PR_SOURCE } from "./pr-sources";
import { analyzeImpact } from "./pr-impact";
import { enrichDispatch } from "./pr-dispatch";
import { enrichPHP } from "./pr-php-dispatch";
import { buildTestMap } from "./pr-test-map";
import { buildGuide } from "./pr-guide";
import { buildFindings } from "./pr-findings";
import type { PRGraphData, PRLink, PRNode } from "./pr-mock-data";
import type { CodeGraph, ImpactFunction, PRAnalysis } from "./pr-impact-types";

type Source = { path: string; content: string };
const empty = (): CodeGraph => ({ nodes: [], links: [], files: [] });
// Session memory only. Don't retain repository contents or cross-contaminate forks.
const cache = new Map<string, PRAnalysis>();

export async function indexPullRequest(
  data: PRGraphData, signal: AbortSignal, progress: (message: string) => void,
): Promise<PRAnalysis> {
  const { repo, prNumber, commit, baseCommit, source } = data.metadata;
  if (source !== "github") throw new Error("Load the latest revision to trace calls.");
  const key = [repo, prNumber, commit, baseCommit].join("/");
  const cached = cache.get(key);
  if (cached) return cached;
  if (!data.nodes.some(n => PR_SOURCE.test(n.file) || (n.previousFilename && PR_SOURCE.test(n.previousFilename)))) {
    throw new Error("No files in this diff use a language supported by the browser indexer.");
  }
  const sources = await loadPRSources(data, signal, progress);
  signal.throwIfAborted();
  const touched = new Set(data.files);
  const previous = sources.head.filter(f => !touched.has(f.path)).concat(sources.base);
  const notes = new Set(sources.notes);
  if (data.files.length < data.metadata.changedFilesCount) notes.add("GitHub returned only part of the changed file list.");
  let partial = sources.partial || data.files.length < data.metadata.changedFilesCount;
  async function index(files: Source[], revision: string) {
    if (!files.length) return empty();
    const label = "Indexing " + revision + " · " + files.length.toLocaleString() + " files";
    progress(label);
    const graph = await parseFilesIntoGraph(expandNamespaces(files), (_, percent) => {
      if (percent >= 50 && percent < 90) progress(label + " · " + Math.round((percent - 50) * 2.5) + "%");
    }, { prAnalysis: true, typePaths: sources.typePaths, typePathExclusions: sources.typePathExclusions,
      indexVariables: false, maxNodes: 70000, maxEdges: 90000, signal });
    enrichDispatch(graph, files);
    enrichPHP(graph, files);
    if (graph.truncated || graph.files.length < files.length) {
      partial = true;
      notes.add("Some sources or links were skipped due to parsing or index limits.");
    }
    return graph;
  }

  // The pre-PR tree uses the same untouched files and the original versions
  // of edited/deleted files. Link each revision independently, including tests.
  const head = await index(sources.head, "PR head");
  const base = await index(previous, "base");
  signal.throwIfAborted();
  if (!head.files.length && !base.files.length) throw new Error("CGC couldn't index any source files for this PR.");
  progress("Tracing callers and tests…");
  const result = analyzeImpact(data, head, base, sources);
  result.notes.forEach(note => notes.add(note));
  const graph = head.files.length ? head : base;
  const report: PRAnalysis = {
    ...result, notes: [...notes], partial: partial || result.notes.length > 0,
    filesIndexed: graph.files.length,
    functionsIndexed: graph.nodes.filter(n => n.type === "Function" && !n.typeOnly).length,
    callsIndexed: graph.links.filter(l => l.type === "CALLS").length,
    baseCommit: sources.baseCommit,
    recoveredTests: sources.recoveredTests,
  };
  // Type references are navigation evidence, never runtime edges.
  const types = report.changed.filter(fn => fn.typeOnly && fn.revision === "head");
  if (types.length) {
    const edited = new Set(report.changed.filter(t=>t.isTest && t.revision==="head").map(t=>JSON.stringify([t.file,t.name])));
    const changed = new Map(types.map(fn => [JSON.stringify([fn.file,fn.line,fn.name]),fn]));
    const byId = new Map(head.nodes.map(node => [node.id,node]));
    const uses = head.links.filter(edge => edge.type === "USES_TYPE" && edge.line_number);
    const incoming = new Map<number,typeof uses>();
    for (const edge of uses) {
      if (!incoming.has(edge.target)) incoming.set(edge.target,[]);
      incoming.get(edge.target)!.push(edge);
    }
    report.typeReferences = [];
    // Only follow one intermediate typed value. Never turn type references
    // into a test execution path or traverse arbitrary client code.
    for (const [id,edges] of incoming) {
      const to = byId.get(id);
      if (!to) continue;
      const target = changed.get(JSON.stringify([to.file,to.line_number,to.qualifiedName || to.name]));
      if (!target) continue;
      for (const edge of edges) {
        const from = byId.get(edge.source);
        if (!from) continue;
        const ref = {name:from.qualifiedName || from.name,file:from.file,line:edge.line_number!};
        report.typeReferences.push({...ref,target});
        if (!from.typeOnly && !from.typedValue) continue;
        for (const use of incoming.get(from.id) ?? []) {
          const consumer = byId.get(use.source);
          if (consumer?.isTest) report.typeReferences.push({name:consumer.qualifiedName || consumer.name,
            file:consumer.file,line:use.line_number!,via:ref,target});
          if (report.typeReferences.length>=2000) break;
        }
        if (report.typeReferences.length>=2000) break;
      }
      if (report.typeReferences.length>=2000) break;
    }
    const rank = (ref: {file:string; name:string; via?:unknown}) =>
      edited.has(JSON.stringify([ref.file,ref.name])) ? 0 : ref.via ? 2 : 1;
    report.typeReferences.sort((a,b)=>rank(a)-rank(b));
  }
  progress("Checking paths for review findings…");
  report.testMap = buildTestMap(data, report, sources);
  report.guide = buildGuide(data, report, sources);
  report.findings = buildFindings(data, report, sources);
  if (!report.partial) {
    if (cache.size >= 4) cache.delete(cache.keys().next().value);
    cache.set(key, report);
  }
  return report;
}

/** A fresh, revision-consistent head subgraph for CGC's interactive explorer.
 * ForceGraph mutates nodes and link endpoints, so never pass cached records. */
export function explorerData(data: PRGraphData, impact: PRAnalysis): PRGraphData {
  const symbols = new Map<string, PRNode>();
  const calls = new Map<string, PRLink>();
  const patches = new Map(data.nodes.map(node => [node.file, node.gitDiff]));
  function include(fn: ImpactFunction, directCaller = false) {
    if (fn.revision === "base") return;
    const direct = fn.status !== "unchanged";
    const existing = symbols.get(fn.id);
    if (existing) {
      if (directCaller && !direct) existing.prZone = "primary";
      return;
    }
    symbols.set(fn.id, {
      id: fn.id, name: fn.name, file: fn.file, type: "Function", line_number: fn.line,
      prZone: direct ? "direct" : directCaller ? "primary" : "secondary",
      status: fn.status, isTest: fn.isTest, val: direct ? 10 : 5,
    });
  }
  impact.changed.forEach(fn => include(fn));
  for (const path of impact.paths) {
    if (path.revision !== "head") continue;
    for (const edge of path.edges) {
      include(edge.from, edge.to.status !== "unchanged");
      include(edge.to);
      const id = JSON.stringify([edge.from.id, edge.to.id]);
      calls.set(id, { id, source: edge.from.id, target: edge.to.id, type: "CALLS", inferred: edge.inferred });
    }
  }
  for (const edge of impact.addedEdges) {
    include(edge.from); include(edge.to);
    const id = JSON.stringify([edge.from.id, edge.to.id]);
    calls.set(id, { id, source: edge.from.id, target: edge.to.id, type: "CALLS", inferred: edge.inferred });
  }
  const nodes = [...symbols.values()];
  const files = [...new Set(nodes.map(n => n.file))];
  const withPatch = new Set<string>();
  for (const node of nodes) {
    if (node.prZone !== "direct" || withPatch.has(node.file)) continue;
    node.gitDiff = patches.get(node.file);
    withPatch.add(node.file);
  }
  return { nodes, files, links: [...calls.values()], fileContents: Object.create(null),
    metadata: { ...data.metadata, callGraph: true, directChanges: nodes.filter(n => n.prZone === "direct").length,
      impactedCount: nodes.filter(n => n.prZone !== "direct").length } };
}
