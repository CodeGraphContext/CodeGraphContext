import type { ImpactEdge, ImpactFunction, ImpactPath, PRAnalysis } from "./pr-impact-types";
import type { PRReport } from "./pr-report";

export const findingLabels = {
  regression: "Potential regression", test: "Test to add", question: "Review question",
} as const;

export const endOf = (path: ImpactPath) => path.edges[path.edges.length - 1].to;
export const startOf = (path: ImpactPath) => path.edges[0].from;
export const chain = (path: ImpactPath) => [startOf(path), ...path.edges.map(e => e.to)];
export const label = (fn: ImpactFunction) =>
  fn.isTest ? "Test" : fn.status === "unchanged" ? "Unchanged" : fn.status === "deleted" ? "Removed" : "Changed";

// Dots in a generated test description or argument are part of the name.
export function diagramName(name: string) {
  if (name.length > 25 && /^[\w$]+(?:\.[\w$]+)+$/.test(name)) return name.slice(name.lastIndexOf(".") + 1);
  return name;
}

export function sourceUrl(report: PRReport, analysis: PRAnalysis, fn: ImpactFunction, line = fn.line) {
  const sha = fn.revision === "base" ? analysis.baseCommit : report.meta.commit;
  // A reconstructed preimage may not have a known merge-base SHA. Do not
  // send reviewers to line numbers on the (possibly newer) target branch.
  if (!sha) return report.github + "/files";
  const file = fn.file.split("/").map(encodeURIComponent).join("/");
  return `https://github.com/${report.meta.repo}/blob/${sha}/${file}#L${line}`;
}

export function representative(impact: PRAnalysis): ImpactPath | undefined {
  const first = impact.paths[0];
  if (!first) return;
  return impact.paths.find(p => p.revision === first.revision && p.edges.length >= 2 &&
    startOf(p).isTest && startOf(p).status !== "unchanged") ?? first;
}

/** A readable slice of the real, directed call graph. The selected trace
 * always gets a slot, then we prefer a mix of tests and production code. */
export function neighborhood(impact: PRAnalysis, path?: ImpactPath, focus?: ImpactFunction) {
  const sequence = path ? chain(path) : [];
  const hub = focus ?? sequence[Math.max(0, sequence.length - 2)] ?? impact.changed[0];
  const incoming: ImpactEdge[] = [], outgoing: ImpactEdge[] = [];
  if (!hub) return { hub, incoming, outgoing };
  const seen = new Set<string>();
  function add(edge: ImpactEdge) {
    if (edge.from.revision !== hub.revision) return;
    const enters = edge.to.id === hub.id;
    if (!enters && edge.from.id !== hub.id) return;
    const key = enters ? "in:" + edge.from.id : "out:" + edge.to.id;
    if (seen.has(key)) return;
    seen.add(key);
    (enters ? incoming : outgoing).push(edge);
  }
  path?.edges.forEach(add);
  for (const p of impact.paths) p.edges.forEach(add);
  impact.nearby.forEach(add);
  impact.addedEdges.forEach(add);
  impact.removedEdges.forEach(add);
  function sample(items: ImpactEdge[], key: "from" | "to") {
    if (items.length <= 3) return items;
    const alternative = items.find(e => e[key].isTest !== items[0][key].isTest);
    return alternative ? [items[0], alternative, ...items.slice(1).filter(e => e !== alternative)].slice(0, 3) : items.slice(0, 3);
  }
  return { hub, incoming: sample(incoming, "from"), outgoing: sample(outgoing, "to") };
}
