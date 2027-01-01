import type { PRGraphData, PRLink, PRNode } from "./pr-mock-data";

interface GitHubPR {
  title: string;
  user: { login: string } | null;
  head: { sha: string; ref: string; repo?: { full_name: string; size?: number } | null };
  base: { ref: string; sha?: string };
  created_at: string;
  changed_files: number;
  additions: number;
  deletions: number;
}

interface GitHubFile {
  filename: string;
  previous_filename?: string;
  status: string;
  additions: number;
  deletions: number;
  patch?: string;
}

function validPR(owner: string, repo: string, number: number) {
  return /^[a-z0-9][a-z0-9-]{0,38}$/i.test(owner)
    && /^[a-z0-9_.-]{1,100}$/i.test(repo) && repo !== "." && repo !== ".."
    && Number.isSafeInteger(number) && number > 0;
}

export function parsePRUrl(value: string): { owner: string; repo: string; number: number } | null {
  const match = value.trim().match(
    /^(?:https:\/\/)?(?:www\.)?github\.com\/([^/]+)\/([^/]+)\/pull\/([1-9]\d*)(?:\/(?:files|changes|checks|commits)(?:\/[0-9a-f]{7,40})?)?\/?(?:[?#].*)?$/i,
  );
  if (!match) return null;
  const [, owner, repo, rawNumber] = match;
  const number = Number(rawNumber);
  return validPR(owner, repo, number) ? { owner, repo, number } : null;
}

class PublicRateLimit extends Error {}

async function github<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(`https://api.github.com/repos/${path}`, { signal, credentials: "omit" });
  if (response.status === 429 || (response.status === 403 && response.headers.get("x-ratelimit-remaining") === "0")) {
    const reset = Number(response.headers.get("x-ratelimit-reset")) * 1000;
    const when = Number.isFinite(reset) && reset > Date.now() && reset < Date.now() + 86400000
      ? "Try again after " + new Date(reset).toLocaleTimeString() + "." : "Try again later.";
    throw new PublicRateLimit("GitHub’s public API rate limit was reached. " + when);
  }
  if (response.status === 403) throw new Error("GitHub denied access. Check that this pull request is public.");
  if (response.status === 404) {
    throw new Error("GitHub could not find this resource. Check the link and that the repository is public.");
  }
  if (!response.ok) throw new Error(`GitHub returned an error (${response.status}). Try again later.`);
  return response.json();
}

const jsFile = /\.[cm]?[jt]sx?$/;
const esImport = /^(?:import|export)\b(?:[^'";]*?\bfrom\b)?\s*['"](\.{1,2}\/[^'"]+)['"]/;
const commonJS = /^(?:(?:const|let|var)\b[^=;]*=\s*)?require\(\s*['"](\.{1,2}\/[^'"]+)['"]\s*\)/;

// Resolve relative paths without allowing a reference to escape the repository root.
function relativeTo(file: string, path: string): string | null {
  const parts = file.split("/").slice(0, -1);
  for (const name of path.split("/")) {
    if (name === "..") {
      if (!parts.length) return null;
      parts.pop();
    } else if (name !== "." && name) {
      parts.push(name);
    }
  }
  return parts.join("/");
}

function importPaths(file: string, line: string): string[] {
  if (jsFile.test(file)) {
    const match = line.match(esImport) ?? line.match(commonJS);
    if (!match) return [];
    const path = relativeTo(file, match[1]);
    return path === null ? [] : [path];
  }
  if (file.endsWith(".py")) {
    const match = line.match(/^(?:from\s+([.\w]+)\s+import\b|import\s+([\w.]+)(?=\s|,|$))/);
    if (!match) return [];
    const module = match[1] || match[2];
    const dots = module.match(/^\.+/)?.[0].length || 0;
    const path = module.slice(dots).replace(/\./g, "/");
    if (!path) return [];
    if (!dots) return [path, `src/${path}`];
    const relative = relativeTo(file, "../".repeat(dots - 1) + path);
    return relative === null ? [] : [relative];
  }
  return [];
}

/** File-level hints, never call edges. Match only explicit imports with a single
 * target among the changed files. Deleted lines and deleted files are excluded. */
export function findPRImports(nodes: PRNode[], fileContents?: Record<string, string>): PRLink[] {
  const files = nodes.filter(n => n.type === "File" && n.prZone === "direct" && n.status !== "deleted");
  const jsTargets = new Map<string, string | null>();
  const pyTargets = new Map<string, string | null>();
  for (const { id, file } of files) {
    const targets = file.endsWith(".py") ? pyTargets : jsTargets;
    const aliases = new Set<string>();
    if (file.endsWith(".py")) {
      aliases.add(file.slice(0, -3).replace(/\/__init__$/, ""));
    } else {
      aliases.add(file);
      if (jsFile.test(file)) {
        const base = file.replace(jsFile, "");
        aliases.add(base).add(base.replace(/\/index$/, ""));
      }
    }
    for (const alias of aliases) {
      targets.set(alias, targets.has(alias) ? null : id);
    }
  }

  const links: PRLink[] = [];
  for (const node of files) {
    if (!jsFile.test(node.file) && !node.file.endsWith(".py")) continue;
    const targets = node.file.endsWith(".py") ? pyTargets : jsTargets;
    const source = fileContents?.[node.file];
    const seen = new Set<string>();
    for (const line of (source ?? node.gitDiff ?? "").split("\n")) {
      if (source == null && line[0] !== "+" && line[0] !== " ") continue;
      const code = source == null ? line.slice(1) : line;
      const paths = importPaths(node.file, code.trimStart());
      if (!paths.length) continue;
      const matches = paths.filter(path => targets.has(path));
      if (matches.length !== 1) continue;
      const target = targets.get(matches[0]);
      if (!target || target === node.id || seen.has(target)) continue;
      seen.add(target);
      links.push({ id: `import-${links.length}`, source: node.id, target, type: "IMPORTS" });
    }
  }
  return links;
}

export async function fetchGitHubPR(
  owner: string, repo: string, number: number, signal: AbortSignal,
): Promise<PRGraphData> {
  if (!validPR(owner, repo, number)) throw new Error("Invalid GitHub pull request link.");
  const path = `${owner}/${repo}/pulls/${number}`;
  const pr = await github<GitHubPR>(path, signal);
  // GitHub's PR files endpoint returns at most 3,000 files. Keep the full count
  // separately so the report can label a partial view rather than undercounting.
  const count = Math.min(3000, pr.changed_files);
  const changes: GitHubFile[] = [];
  for (let page = 1; page <= Math.ceil(count / 100); page++) {
    changes.push(...await github<GitHubFile[]>(`${path}/files?per_page=100&page=${page}`, signal));
  }
  return reportData(owner, repo, number, pr, changes);
}

// A small saved diff keeps the landing example from consuming a visitor's
// GitHub quota. Call paths and findings are always computed from source.
const exampleSHA = "01993d21dc7d6fa8f0acf657425d2fead9b2ddea";
export async function fetchReviewPR(
  owner: string, repo: string, number: number, signal: AbortSignal, landing = false,
): Promise<PRGraphData> {
  if (owner.toLowerCase() !== "psf" || repo.toLowerCase() !== "requests" || number !== 1385) {
    return fetchGitHubPR(owner, repo, number, signal);
  }
  if (!landing) {
    try {
      return await fetchGitHubPR(owner, repo, number, signal);
    } catch (err) {
      if (!(err instanceof PublicRateLimit)) throw err;
    }
  }
  signal.throwIfAborted();
  const response = await fetch("/pr-data/requests-1385-revision.json", { signal, credentials:"omit" });
  if (!response.ok) throw new Error("The saved example is unavailable. Paste another public PR URL above.");
  const saved: { source:string; pr:GitHubPR; files:GitHubFile[] } = await response.json();
  if (saved.source !== "https://github.com/psf/requests/pull/1385" || saved.pr.head.sha !== exampleSHA) {
    throw new Error("The saved PR revision did not match.");
  }
  const data = reportData("psf", "requests", 1385, saved.pr, saved.files);
  data.metadata.pinned = landing ? "example" : "limit";
  return data;
}

function reportData(owner: string, repo: string, number: number, pr: GitHubPR, changes: GitHubFile[]): PRGraphData {
  const count = Math.min(3000, pr.changed_files);
  const nodes: PRNode[] = [];
  for (const file of changes) {
    nodes.push({
      id: file.filename,
      file: file.filename,
      name: file.filename.split("/").pop() || file.filename,
      type: "File",
      prZone: "direct",
      status: file.status === "added" ? "added" : file.status === "removed" ? "deleted" : "modified",
      additions: file.additions,
      deletions: file.deletions,
      previousFilename: file.previous_filename,
      gitDiff: file.patch,
      val: 4 + Math.min(4, Math.round((file.additions + file.deletions) / 15)),
    });
  }
  const files = nodes.map(n => n.file);
  if (files.length !== count || new Set(files).size !== count) {
    throw new Error("The list of changed files is incomplete or the PR changed while loading. Try again.");
  }
  return {
    metadata: {
      source: "github",
      repo: `${owner}/${repo}`,
      prNumber: number,
      prTitle: pr.title,
      author: pr.user?.login ?? "ghost",
      sourceBranch: pr.head.ref,
      targetBranch: pr.base.ref,
      commit: pr.head.sha,
      baseCommit: pr.base.sha,
      headRepo: pr.head.repo?.full_name,
      headSizeKB: pr.head.repo?.size,
      timestamp: pr.created_at,
      changedFilesCount: pr.changed_files,
      additions: pr.additions,
      deletions: pr.deletions,
      directChanges: nodes.length,
      impactedCount: 0,
      violationsCount: 0,
      orphansCount: 0,
    },
    files,
    fileContents: Object.create(null),
    nodes,
    links: findPRImports(nodes),
  };
}

// Only request full source when the user opens a file, pinned to the displayed SHA.
export async function fetchPRSource(data: PRGraphData, path: string, signal: AbortSignal): Promise<string> {
  const { repo, commit, source } = data.metadata;
  const unavailable = new Error("Source unavailable for this file. View the changes on GitHub.");
  if (source !== "github" || !data.nodes.some(n => n.file === path && n.status !== "deleted")) {
    throw unavailable;
  }
  const encoded = path.split("/").map(encodeURIComponent).join("/");
  const result = await github<{ content?: string; encoding?: string }>(
    `${repo}/contents/${encoded}?ref=${encodeURIComponent(commit)}`, signal,
  );
  if (result.encoding !== "base64" || typeof result.content !== "string") throw unavailable;
  const bytes = Uint8Array.from(atob(result.content), c => c.charCodeAt(0));
  if (bytes.includes(0)) throw unavailable;
  return new TextDecoder().decode(bytes);
}
