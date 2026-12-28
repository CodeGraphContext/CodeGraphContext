import type { PRAnalysis } from "./pr-impact-types";
import type { PRGraphData, PRNode } from "./pr-mock-data";

export interface ReportFile {
  path: string;
  folder: string;
  name: string;
  status: string;
  previousFilename?: string;
  patch?: string;
  additions?: number;
  deletions?: number;
  relations: { from: PRNode; to: PRNode; type: string }[];
}

export const MAP_LIMIT = 8;
const changedLines = (file: ReportFile) => (file.additions ?? 0) + (file.deletions ?? 0);

/** Some saved graphs omit a large patch but retain the complete new file. */
export function restoreAddedFiles(data: PRGraphData): PRGraphData {
  const nodes = data.nodes.map(node => {
    if (node.gitDiff || node.status !== "added" || node.type !== "File" || !node.additions || node.deletions !== 0) return node;
    const source = data.fileContents?.[node.file];
    if (typeof source !== "string" || source.includes("\0")) return node;
    const lines = source.replace(/\n$/, "").split("\n");
    if (lines.length !== node.additions) return node;
    return { ...node, gitDiff: `@@ -0,0 +1,${lines.length} @@\n+${lines.join("\n+")}` };
  });
  return { ...data, nodes, metadata: { ...data.metadata, source: "snapshot" } };
}

export function createReport(data: PRGraphData) {
  const { metadata: meta, nodes, links } = data;
  const byId = new Map(nodes.map(n => [n.id, n]));
  const direct = new Map<string, PRNode>();
  // Older symbol graphs store the same file patch on many nodes.
  for (const node of nodes) {
    if (node.prZone !== "direct") continue;
    if (!direct.has(node.file) || (!direct.get(node.file)?.gitDiff && node.gitDiff)) {
      direct.set(node.file, node);
    }
  }
  const byFile = new Map<string, ReportFile>();
  for (const path of data.files) {
    const node = direct.get(path);
    const patch = node?.gitDiff;
    const slash = path.lastIndexOf("/");
    byFile.set(path, {
      path,
      name: path.slice(slash + 1),
      folder: slash < 0 ? "/" : path.slice(0, slash),
      status: node?.previousFilename ? "renamed" : node?.type === "File" ? node.status : "changed",
      previousFilename: node?.previousFilename,
      patch,
      additions: node?.additions ?? (patch ? (patch.match(/^\+/gm) || []).length : undefined),
      deletions: node?.deletions ?? (patch ? (patch.match(/^-/gm) || []).length : undefined),
      relations: [],
    });
  }

  // Prefer a cross-file path connecting two of the larger edits.
  let reviewPath: ReportFile["relations"][number] | undefined;
  let largest = -1;
  for (const link of links) {
    const from = byId.get(link.source);
    const to = byId.get(link.target);
    if (!from || !to) continue;
    const relation = { from, to, type: link.type.toLowerCase() };
    byFile.get(from.file)?.relations.push(relation);
    if (to.file === from.file) continue;
    byFile.get(to.file)?.relations.push(relation);
    const score = [from, to].reduce((sum, node) => {
      const file = byFile.get(node.file);
      return sum + (file ? changedLines(file) : 0);
    }, 0);
    if (score > largest && from.name !== to.name && (byFile.has(from.file) || byFile.has(to.file))) {
      largest = score;
      reviewPath = relation;
    }
  }
  const files = [...byFile.values()].sort((a, b) =>
    changedLines(b) - changedLines(a) || a.path.localeCompare(b.path, "en")
  );
  const total = meta.changedFilesCount ?? files.length;
  const partial = files.length < total;
  const fromPatches = meta.additions == null || meta.deletions == null;
  const additions = meta.additions ?? files.reduce((n, file) => n + (file.additions ?? 0), 0);
  const deletions = meta.deletions ?? files.reduce((n, file) => n + (file.deletions ?? 0), 0);
  const path = `${meta.repo}/pull/${meta.prNumber}`;
  const live = meta.source === "github";
  const route = `/pr-reviewer/${path}${live ? "?live=1" : ""}`;
  const source = live ? "GitHub diff" : "Saved snapshot";
  return {
    meta, source, route, reviewPath, github: `https://github.com/${path}`, files, total, partial,
    additions, deletions, fromPatches,
    commit: meta.commit.slice(0, 8),
    coverage: partial ? `${files.length} of ${total} files loaded` : `${total} file${total === 1 ? "" : "s"}`,
  };
}

export type PRReport = ReturnType<typeof createReport>;

// Keep untrusted file paths within a single inline code span in GitHub Markdown.
// A fence longer than any run of backticks also protects pipes, links and @mentions.
function literal(path: string) {
  const clean = path.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, " ");
  const fence = "`".repeat(1 + Math.max(0, ...(clean.match(/`+/g) ?? []).map(run => run.length)));
  return `${fence} ${clean} ${fence}`;
}

export function reviewMarkdown(report: PRReport, url: string, impact?: PRAnalysis) {
  const { files, coverage, additions, deletions, meta, source, commit, fromPatches } = report;
  if (impact) {
    const { changed, callers, tests, paths, addedEdges, removedEdges } = impact;
    const lines = [
      `### [Blast radius · ${meta.repo} #${meta.prNumber}](${url})`, "",
      `**${changed.length} changed functions** · ${callers.length} unchanged callers · ${tests.length} linked tests`,
      `CGC indexed ${impact.filesIndexed} files at ${literal(commit)}. ${impact.partial ? "Partial analysis. " : ""}Static paths only. Tests were not run.`,
    ];
    if (paths.length) {
      lines.push("", "**Call paths**", "");
      const examples = [paths[0], paths.find(p => !p.edges[0].from.isTest)].filter(Boolean);
      for (const path of new Set(examples)) {
        const names = [path.edges[0].from.name, ...path.edges.map(e => e.to.name)];
        lines.push(`- ${literal(names.join(" → "))} (${path.revision === "base" ? "before PR" : "PR head"}${path.edges.some(e => e.inferred) ? ", inferred" : ""})`);
      }
    }
    lines.push("", `Call relationships · ${addedEdges.length} added · ${removedEdges.length} removed`,
      "", `[Explore in CodeGraphContext](${url}) · [View diff on GitHub](${report.github}/files)`);
    return lines.join("\n");
  }
  const lines = [
    `### [Change map · ${meta.repo} #${meta.prNumber}](${url})`,
    "",
    `**${coverage}** · ${literal(`+${additions} −${deletions}`)}${fromPatches ? " (visible patches only)" : ""} · ${source} at ${literal(commit)}`,
  ];
  if (files.length) {
    lines.push("", "**Largest file changes**", "");
    for (const file of files.slice(0, 3)) {
      const delta = file.additions == null ? "no line counts" : `+${file.additions} −${file.deletions}`;
      lines.push(`- ${literal(file.path)} · ${delta}`);
    }
  }
  const edge = report.reviewPath;
  if (edge) {
    const label = (node: PRNode) => literal(node.type === "File" ? node.file : node.name);
    lines.push("", `Review path · ${label(edge.from)} ${edge.type} ${label(edge.to)}`);
  }
  lines.push("", `[Explore in CodeGraphContext](${url}) · [View diff on GitHub](${report.github}/files)`);
  return lines.join("\n");
}

// Use the exact preview SVG, without external stylesheets, images or source code.
export async function renderCardPng(svg: SVGSVGElement): Promise<Blob> {
  const copy = svg.cloneNode(true) as SVGSVGElement;
  copy.removeAttribute("style");
  // XMLSerializer supplies the SVG namespace. React and icon components can
  // also set it as a plain attribute, producing a duplicate on serialization.
  copy.removeAttribute("xmlns");
  copy.querySelectorAll("svg[xmlns]").forEach(icon => icon.removeAttribute("xmlns"));
  const xml = new XMLSerializer().serializeToString(copy);
  const src = URL.createObjectURL(new Blob([xml], { type: "image/svg+xml;charset=utf-8" }));
  try {
    const image = new Image();
    image.src = src;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = 2400;
    canvas.height = 1350;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Canvas unavailable");
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("PNG export failed")), "image/png");
    });
  } finally {
    URL.revokeObjectURL(src);
  }
}
