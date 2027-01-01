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

/** A finding follows the latest live revision. Never carry a stale finding ID. */
export function findingUrl(url: string, id?: string) {
  const parsed = new URL(url, "https://cgc.codes");
  parsed.searchParams.delete("finding");
  if (id) parsed.searchParams.set("finding", id);
  return url.startsWith("/") ? parsed.pathname + parsed.search + parsed.hash : parsed.href;
}

// Keep untrusted file paths within a single inline code span in GitHub Markdown.
// A fence longer than any run of backticks also protects pipes, links and @mentions.
function literal(path: string) {
  const clean = path.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, " ");
  const fence = "`".repeat(1 + Math.max(0, ...(clean.match(/`+/g) ?? []).map(run => run.length)));
  return `${fence} ${clean} ${fence}`;
}

const heading = { regression: "Potential regression", test: "Test to add", question: "Review question" };

// Do not let a user-controlled title, path or symbol trigger a GitHub mention,
// close a Markdown link, or consume the comment budget.
function bounded(value: string, size: number) {
  return value.length > size ? value.slice(0, size - 1) + "…" : value;
}

function prose(value: string, size: number) {
  const clean = bounded(value, size).replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, " ");
  return clean.replace(/[\\`*_{}[\]()<>#+!|~@&]/g, "\\$&");
}

function findingMarkdown(report: PRReport, url: string, impact: PRAnalysis) {
  const findings = impact.findings?.filter(f => f.path.edges.length) ?? [];
  if (!findings.length) return [];
  const lines = ["", "**Review findings**", ""];
  for (const finding of findings.slice(0, 8)) {
    const { path, kind, line } = finding;
    const target = path.edges[path.edges.length - 1].to;
    const before = path.revision === "base";
    const sha = before ? impact.baseCommit : report.meta.commit;
    const source = target.file.split("/").map(encodeURIComponent).join("/").replace(/\(/g, "%28").replace(/\)/g, "%29");
    const atLine = sha && source.length <= 1500;
    const href = atLine ? `https://github.com/${report.meta.repo}/blob/${sha}/${source}#L${line}` : report.github + "/files";
    const steps = [path.edges[0].from, ...path.edges.map(e => e.to)];
    const chain = steps.map(fn => bounded(fn.name, 90)).join(" → ");
    const revision = before ? "before PR" : "PR head";
    const inferred = path.edges.some(e => e.inferred) ? ", includes inferred calls" : "";
    lines.push(
      `- **[${heading[kind]}](${findingUrl(url, finding.id)})** · ${prose(finding.title, 180)}  `,
      `  ${prose(finding.detail, 500)}  `,
      `  ${literal(chain)} (${revision}${inferred})  `,
      `  [${atLine ? "Source" : "PR diff"}](${href}) · ${literal(bounded(target.file, 200) + ":" + line)}`,
    );
  }
  if (findings.length > 8) lines.push("", `[View all ${findings.length} findings](${findingUrl(url)})`);
  return lines;
}

export function reviewMarkdown(report: PRReport, url: string, impact?: PRAnalysis) {
  const { files, coverage, additions, deletions, meta, source, commit, fromPatches } = report;
  if (impact) {
    const { changed, callers, tests, paths, addedEdges, removedEdges } = impact;
    const lines = [
      `### [Blast radius · ${meta.repo} #${meta.prNumber}](${url})`, "",
      `**${changed.length} changed ${changed.some(f=>f.typeOnly)?"symbols":"functions"}** · ${callers.length} unchanged callers · ${tests.length} linked tests`,
      `CGC indexed ${impact.filesIndexed} files at ${literal(commit)}. ${impact.partial ? "Partial analysis. " : ""}Static paths only. Tests were not run.`,
    ];
    const guide = impact.guide;
    if (impact.recoveredTests) lines.push("", "Recovered "+impact.recoveredTests.loaded+" of "+impact.recoveredTests.found+" additional test files missing from the archive.");
    if (impact.typeReferences?.length) {
      lines.push("", "**Compile-time dependencies**", "");
      for (const ref of impact.typeReferences.slice(0,3)) {
        lines.push("- "+literal(bounded([ref.name,ref.via?.name,ref.target.name].filter(Boolean).join(" → "),180)));
      }
    }
    if (guide?.context) lines.push("",prose(guide.context.summary,350));
    const question = guide?.edits[0]?.question ?? guide?.context?.question;
    if (!impact.findings?.length && question) lines.push("", "**[Question from the diff]("+report.github+"/files)** · "+prose(question,260));
    const comparison = impact.traitChanges?.[0];
    if (comparison) {
      lines.push("", "**Trait methods**", "",
        "- Removed override · " + literal(bounded(comparison.removed.name,140)),
        "- Unchanged · " + literal(bounded(comparison.retained.name,140)));
      if (guide?.traitNote) lines.push("", prose(guide.traitNote,260));
    }
    if (guide?.edits.length) {
      lines.push("", "**What changes**", "");
      for (const edit of guide.edits) {
        lines.push("- " + literal(bounded(edit.fn.name,110)) + " · " + prose(edit.explanation,260));
        if (edit.testNote) lines.push("  " + prose(edit.testNote,240));
      }
    }
    if (guide?.path) {
      const path = guide.path;
      const trace = [path.edges[0].from,...path.edges.map(e=>e.to)].map(n=>bounded(n.name,90)).join(" → ");
      lines.push("", "**Read first** · " + literal(trace) + (path.edges.some(e=>e.inferred) ? " (includes inferred calls)" : "") +
        (path.revision === "base" ? " (before PR)" : ""));
    }
    if (impact.testMap) {
      const {edited, unchanged, removed} = impact.testMap;
      const total = (kind:string) => edited.filter(i=>i.kind===kind).length;
      const testUrl = new URL(findingUrl(url), "https://cgc.codes");
      testUrl.searchParams.set("view","tests");
      lines.push("", "**[Test evidence](" + testUrl.href + ")**","",
        edited.length + " edited test " + (edited.length === 1 ? "function" : "functions") + " · " + total("path") + " with paths · " + total("related") + " likely related · " + total("unresolved") + " unresolved",
        unchanged.length + " unchanged tests with paths at the PR head · " + removed.length + " removed", "");
      for (const item of edited.slice(0,5)) {
        const summary = item.kind === "related" ? item.target?.typeOnly ? "Type reference" : "Likely related by identifier" : item.kind === "unresolved" ? "Unresolved" :
          item.path?.edges.some(e=>e.inferred) ? "Inferred path" : "Call path";
        const file = item.test.file.split("/").map(encodeURIComponent).join("/").replace(/\(/g,"%28").replace(/\)/g,"%29");
        const href = file.length > 900 ? report.github+"/files" : "https://github.com/" + meta.repo + "/blob/" + meta.commit + "/" + file + "#L" + (item.testLine ?? item.test.line);
        const trace = item.path?.edges.map(e => bounded(e.to.name,65)).join(" → ");
        lines.push("- [" + summary + "](" + href + ") · " + literal(bounded(item.test.name,130)) +
          (trace ? " → " + literal(trace) : item.target ? " · " + literal(bounded(item.target.name,95)) : ""));
      }
      for (const item of (impact.testMap.focus ?? []).slice(0,3)) {
        lines.push("- "+literal(bounded(item.test.name,130))+" · "+prose(item.detail,180));
      }
      if (edited.length>5) lines.push("- " + (edited.length-5) + " more in the test report");
    }
    const evidence = findingMarkdown(report, url, impact);
    if (evidence.length) lines.push(...evidence);
    else if (paths.length && !guide?.path) {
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
