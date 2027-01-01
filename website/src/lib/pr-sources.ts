import JSZip from "jszip";
import type { PRGraphData, PRNode } from "./pr-mock-data";

type Source = { path: string; content: string };
export interface PRSources {
  head: Source[];
  /** Only the preimages of changed and deleted files. Reuse unchanged head files. */
  base: Source[];
  baseCommit?: string;
  typePaths?: Record<string,string>;
  typePathExclusions?: string[];
  recoveredTests?: {found: number; loaded: number};
  partial: boolean;
  notes: string[];
}

export const PR_SOURCE = /\.(py|[cm]?[jt]s|[jt]sx|java|c|h|cpp|hpp|cc|cs|go|rs|rb|php|swift|kt|kts)$/i;
const SKIP = /(^|\/)(\.git|\.venv|venv|node_modules|dist|build|vendor|coverage|__pycache__|target)\/|\.min\.[cm]?js$/i;
const SHA = /^[a-f0-9]{40}$/i;
const validRepo = (repo: string) => /^[\w-]+\/(?!\.{1,2}$)[\w.-]+$/.test(repo);
const safePath = (path: string) => path && !/[\\\0]/.test(path) && !path.split("/").some(p => !p || p === "." || p === "..");
const MiB = 1024 * 1024;
const MAX_FILE = 384 * 1024;
const MAX_BYTES = 8 * MiB;
const MAX_FILES = 1200;
const RAW_LIMIT = 72;
const decoder = new TextDecoder("utf-8", { fatal: true });

// GitHub archives and recursive tree responses often lack a Content-Length.
async function read(url: string, signal: AbortSignal, limit: number, ms = 10_000) {
  const abort = AbortSignal.any([signal, AbortSignal.timeout(ms)]);
  const response = await fetch(url, { signal: abort, credentials: "omit" });
  if (!response.ok || !response.body || Number(response.headers.get("content-length")) > limit) {
    void response.body?.cancel();
    throw new Error("Source unavailable or too large.");
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > limit) {
      void reader.cancel();
      throw new Error("Download limit reached.");
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
  return bytes;
}

function raw(repo: string, sha: string, path: string, signal: AbortSignal) {
  const name = path.split("/").map(encodeURIComponent).join("/");
  return read(`https://raw.githubusercontent.com/${repo}/${sha}/${name}`, signal, MAX_FILE, 5500);
}

type Entry = { path: string; size: number; bytes: () => Promise<Uint8Array> };

// Support unambiguous, local aliases in a single root TS project. Never
// load extends, execute a config, or fetch anything from paths in the config.
function localTypePaths(text: string) {
  try {
    const json = text.replace(/"(?:\\.|[^"\\])*"|\/\/[^\n]*|\/\*[\s\S]*?\*\//g,
      token => token.startsWith("/") ? " " : token);
    const config = JSON.parse(json);
    const {paths,baseUrl} = config.compilerOptions;
    if (config.extends || config.references || (baseUrl && ![".","./"].includes(baseUrl)) ||
        !paths || typeof paths !== "object" || Array.isArray(paths)) return;
    const aliases: Record<string,string> = Object.create(null);
    const entries = Object.entries(paths);
    if (entries.length>64) return;
    for (const [key,values] of entries) {
      if (!/^[\w@.-][\w@./-]*(?:\/\*)?$/.test(key) || !Array.isArray(values) ||
          values.length !== 1 || typeof values[0] !== "string" || key.length>200) return;
      const value = values[0].replace(/^\.\//,"");
      if (value.length>300 || !safePath(value) || !/^[\w@./*-]+$/.test(value) ||
        (value.split("*").length !== key.split("*").length)) return;
      aliases[key] = value;
    }
    if (Object.keys(aliases).length) return aliases;
  } catch { /* Unsupported config. Keep relative imports only. */ }
}

async function archive(repo: string, sha: string, signal: AbortSignal) {
  const bytes = await read(`/api/github-zip/${repo}/${sha}`, signal, 20 * MiB, 12_000);
  const zip = await JSZip.loadAsync(bytes) as JSZip & { comment?: string };
  if (zip.comment && zip.comment !== sha) throw new Error("Archive revision mismatch.");
  const entries: Entry[] = [];
  let attributes: Entry | undefined, config: Entry | undefined;
  const typePathExclusions: string[] = [];
  zip.forEach((name, entry) => {
    if (entry.dir || !name.includes("/") || entry.unsafeOriginalName !== name) return;
    const path = name.slice(name.indexOf("/") + 1);
    if (path.endsWith("/tsconfig.json") && !SKIP.test(path)) typePathExclusions.push(path.slice(0,-"tsconfig.json".length));
    if ((!PR_SOURCE.test(path) && path !== ".gitattributes" && path !== "tsconfig.json") || !safePath(path)) return;
    // Read GitHub's central directory length *before* inflating. JSZip exposes
    // this through CompressedObject but omits it from the public type.
    // Empty entries are converted to a promise of the empty string.
    const data = (entry as JSZip.JSZipObject & { _data?: { uncompressedSize?: number } | Promise<unknown> })._data;
    const size = data instanceof Promise ? 0 : data?.uncompressedSize;
    if (size == null) throw new Error("Missing file size.");
    const source = { path, size, bytes: () => entry.async("uint8array") };
    if (path === ".gitattributes") attributes = source;
    else if (path === "tsconfig.json") config = source;
    else entries.push(source);
  });
  // Some archives omit .gitattributes itself. Check for a missing test
  // suite independently, even when there is no policy file to inspect.
  let excluded = false;
  try {
    excluded = !!attributes && attributes.size < 64 * 1024 &&
      /^[^#\n]*?(?:test|spec)[^\n]*?\s+export-ignore\b/im.test(decoder.decode(await attributes.bytes()));
  } catch { /* A malformed attributes file does not invalidate the archive. */ }
  let typePaths: Record<string,string> | undefined;
  if (config && typePathExclusions.length<=64 && config.size < 64 * 1024) {
    try { typePaths = localTypePaths(decoder.decode(await config.bytes())); } catch { /* Ignore unreadable config. */ }
  }
  return {entries, excluded, typePaths, typePathExclusions};
}

const family = (path: string) => path.split(".").pop()?.toLowerCase()
  .replace(/^[cm]?[jt]sx?$/, "js").replace(/^(c|h|cc|cpp|hpp)$/, "cpp");
const isTest = (path:string) => /\.(?:Tests?|Specs?)\/|(^|\/)(__tests__|tests?|specs?)\/|(^|\/)test_|[._-](test|spec)\./i.test(path) || /(?:Tests?|Specs?)\./.test(path);
const stem = (path: string) => path.split("/").pop()!.replace(/\.[^.]+$/, "")
  .replace(/^test_|[._-]?(tests?|spec)$/gi, "").toLowerCase();

// Use a bounded neighborhood for monorepos. Reserve room for callers *and*
// tests even when a single folder could consume the whole file budget.
function prioritize(entries: Entry[], changes: PRNode[]) {
  const paths = new Set(changes.filter(n => n.status !== "deleted").map(n => n.file));
  const dirs = new Set(changes.map(n => n.file.slice(0, n.file.lastIndexOf("/") + 1)));
  const roots = new Set(changes.map(n => n.file.split("/")[0]));
  const families = new Set(changes.map(n => family(n.file)));
  const names = new Set(changes.map(n => stem(n.file)));
  const rank = (path: string) => {
    if (paths.has(path)) return 0;
    const language = families.has(family(path)) ? 0 : 10;
    if (names.has(stem(path))) return language + 1;
    if (dirs.has(path.slice(0, path.lastIndexOf("/") + 1))) return language + 2;
    if (roots.has(path.split("/")[0])) return language + 3;
    return language + 4;
  };
  const groups = new Map<number, { code: Entry[]; tests: Entry[] }>();
  for (const entry of entries) {
    if (!paths.has(entry.path) && SKIP.test(entry.path)) continue;
    const key = rank(entry.path);
    if (!groups.has(key)) groups.set(key, { code: [], tests: [] });
    const { code, tests } = groups.get(key)!;
    (isTest(entry.path) ? tests : code).push(entry);
  }
  const sorted: Entry[] = [];
  for (const [, { code, tests }] of [...groups].sort(([a], [b]) => a - b)) {
    for (let i = 0; i < code.length || i < tests.length; i++) {
      if (code[i]) sorted.push(code[i]);
      if (tests[i]) sorted.push(tests[i]);
    }
  }
  return sorted;
}

// Apply unified hunks backwards only if every changed line, context line,
// hunk offset and total matches. GitHub sometimes omits or truncates patches.
export function preimage(node: PRNode, head: string): string | undefined {
  if (!node.gitDiff) return node.previousFilename && node.additions === 0 && node.deletions === 0 ? head : undefined;
  if (node.gitDiff.length > MAX_FILE * 2) return;
  const lines = head.split("\n");
  if (!lines[lines.length - 1]) lines.pop();
  const old: string[] = [];
  let cursor = 0, added = 0, removed = 0, left = 0, right = 0;
  let previous = "", oldMissingNewline = false;
  for (const line of node.gitDiff.split("\n")) {
    if (!line) continue;
    if (line === "\\ No newline at end of file") {
      if (previous !== "+") oldMissingNewline = true;
      continue;
    }
    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line);
    if (hunk) {
      if (left || right) return;
      left = Number(hunk[2] ?? 1);
      right = Number(hunk[4] ?? 1);
      const start = Number(hunk[3]) - (right ? 1 : 0);
      if (start < cursor || start > lines.length) return;
      while (cursor < start) old.push(lines[cursor++]);
      if (old.length !== Number(hunk[1]) - (left ? 1 : 0)) return;
      continue;
    }
    const op = line[0], value = line.slice(1);
    previous = op;
    if (op !== "-" && op !== "+" && op !== " ") return;
    if (op !== "-" && (--right < 0 || value !== lines[cursor++])) return;
    if (op !== "+") {
      if (--left < 0) return;
      old.push(value);
    }
    if (op === "+") added++;
    if (op === "-") removed++;
  }
  if (left || right || added !== node.additions || removed !== node.deletions) return;
  const original = old.concat(lines.slice(cursor));
  const newline = cursor < lines.length ? head.endsWith("\n") : !oldMissingNewline;
  return original.join("\n") + (newline && original.length ? "\n" : "");
}

export async function loadPRSources(
  data: PRGraphData, signal: AbortSignal, progress: (label: string) => void,
): Promise<PRSources> {
  signal.throwIfAborted();
  const { repo, commit, baseCommit, headRepo, headSizeKB } = data.metadata;
  if (!validRepo(repo) || !SHA.test(commit)) throw new Error("A full GitHub commit is required.");
  const changes = data.nodes.filter(n => n.type === "File" && safePath(n.file)
    && (PR_SOURCE.test(n.file) || (n.previousFilename && PR_SOURCE.test(n.previousFilename))));
  const current = changes.filter(n => n.status !== "deleted" && PR_SOURCE.test(n.file));
  const result: PRSources = { head: [], base: [], partial: false, notes: [] };
  const note = (message: string) => { result.partial = true; result.notes.push(message); };
  const unavailable = (paths: string[], revision: string) => {
    const missing = [...new Set(paths)];
    if (!missing.length) return;
    const tests = missing.filter(path => isTest(path)).length;
    const count = (n: number) => n === 1 ? "file" : "files";
    note(`${missing.length} changed source ${count(missing.length)} unavailable at the ${revision}` +
      (tests ? ` (${tests} test ${count(tests)}).` : "."));
  };
  if (!changes.length) {
    note("No changed files matched the supported source languages.");
    return result;
  }

  progress("Loading repository source at " + commit.slice(0, 8));
  const origin = headRepo && validRepo(headRepo) ? headRepo : repo;
  const headEntry = (path: string, size: number): Entry =>
    ({ path, size, bytes: () => raw(origin, commit, path, signal) });
  let entries: Entry[] = [];
  let limit = MAX_FILES;
  const extraTests = new Set<string>();
  const treeFiles = async () => {
    const bytes = await read(`https://api.github.com/repos/${repo}/git/trees/${commit}?recursive=1`, signal, 16 * MiB);
    const tree = JSON.parse(decoder.decode(bytes));
    if (tree.truncated) note("GitHub truncated the repository tree.");
    const files = new Map<string, number>();
    for (const item of tree.tree) {
      if (item.type === "blob" && typeof item.path === "string" && PR_SOURCE.test(item.path)
          && safePath(item.path) && Number.isSafeInteger(item.size) && item.size >= 0) files.set(item.path, item.size);
    }
    return files;
  };
  try {
    if (headSizeKB > 150 * 1024) throw new Error("Use a bounded source selection.");
    const bundle = await archive(repo, commit, signal);
    entries = bundle.entries;
    if (bundle.typePaths && !data.nodes.some(n => n.file.endsWith("tsconfig.json") || n.previousFilename?.endsWith("tsconfig.json"))) {
      result.typePaths = bundle.typePaths;
      result.typePathExclusions = bundle.typePathExclusions;
    }
    if (!entries.length) throw new Error("Empty source archive.");
    // Git archives omit paths marked export-ignore, including entire test
    // suites. Recover missing PR files first at the same head SHA. Rank them
    // with the archive so changed files share the usual byte and file limits.
    const present = new Set(entries.map(e => e.path));
    const omitted = new Set(current.map(n => n.file).filter(path => !present.has(path)));
    if (omitted.size) {
      progress("Recovering changed sources and tests missing from the archive");
      const extra = Array.from(omitted, path => headEntry(path, 0));
      entries.push(...prioritize(extra, changes).slice(0, RAW_LIMIT));
    }
    const families = new Set(changes.map(c => family(c.file)));
    const hasTests = entries.some(e => !omitted.has(e.path) && !SKIP.test(e.path) && isTest(e.path) && families.has(family(e.path)));
    if ((bundle.excluded || !hasTests || [...omitted].some(path => isTest(path))) && omitted.size < RAW_LIMIT) {
      progress("Checking for tests excluded from the source archive");
      try {
        const tree = await treeFiles();
        const missing: Entry[] = [];
        for (const [path,size] of tree) {
          if (present.has(path) || omitted.has(path) || !isTest(path) || SKIP.test(path) || !families.has(family(path))) continue;
          extraTests.add(path);
          if (size <= MAX_FILE) missing.push(headEntry(path,size));
        }
        // Prefer matching modules, their contracts and their public entry
        // points. Stop after two batches even if an entire suite is absent.
        const stems = new Set(changes.map(c => stem(c.file).replace(/interface$/,"")));
        const affinity = (path: string) => {
          const name = stem(path);
          if (stems.has(name)) return 0;
          if (name.length >= 3 && [...stems].some(v => v.startsWith(name))) return 1;
          return 2;
        };
        const candidates = prioritize(missing,changes).map(e=>({e,rank:affinity(e.path)}));
        candidates.sort((a,b)=>a.rank-b.rank);
        entries.push(...candidates.slice(0,Math.min(16,RAW_LIMIT-omitted.size)).map(c=>c.e));
      } catch {
        signal.throwIfAborted();
        note("Could not check the pinned tree for tests excluded from the archive.");
      }
    }
  } catch {
    signal.throwIfAborted();
    progress("Finding related sources and tests");
    limit = RAW_LIMIT;
    let files = new Map<string, number>();
    try {
      files = await treeFiles();
    } catch {
      signal.throwIfAborted();
      note("Repository tree unavailable. Only changed files could be requested.");
    }
    for (const n of current) if (!files.has(n.file)) files.set(n.file, 0);
    entries = Array.from(files, ([path, size]) => headEntry(path, size));
  }

  const ranked = prioritize(entries, changes);
  const head = new Map<string, string>();
  let budget = MAX_BYTES;
  const deadline = Date.now() + 20_000;
  async function collect(candidates: Entry[], cap: number, target: Map<string, string>) {
    const eligible = candidates.filter(e => e.size >= 0 && e.size <= MAX_FILE).slice(0, cap);
    for (let i = 0; i < eligible.length && budget > 0 && Date.now() < deadline; i += 8) {
      signal.throwIfAborted();
      if (i % 40 === 0) progress(`Reading ${i + 1} of ${eligible.length} source files`);
      const batch = await Promise.all(eligible.slice(i, i + 8).map(async e => {
        try {
          const bytes = await e.bytes();
          if (bytes.length <= MAX_FILE && !bytes.includes(0)) {
            return { path: e.path, content: decoder.decode(bytes), size: bytes.length };
          }
        } catch { signal.throwIfAborted(); }
      }));
      for (const file of batch) if (file && file.size <= budget) {
        target.set(file.path, file.content);
        budget -= file.size;
      }
    }
  }
  await collect(ranked, limit, head);
  if (head.size < ranked.length) note(`Read ${head.size} of ${ranked.length} eligible source files within browser limits.`);
  unavailable(current.map(n => n.file).filter(path => !head.has(path)), "PR head");
  if (extraTests.size) {
    const loaded = [...extraTests].filter(path => head.has(path)).length;
    result.recoveredTests = {found:extraTests.size, loaded};
    if (loaded < extraTests.size) note(`Recovered ${loaded} of ${extraTests.size} additional test files excluded from the archive. Test paths may be incomplete.`);
  }
  result.head = Array.from(head, ([path, content]) => ({ path, content }));

  const missing: string[] = [];
  const base = new Map<string, string>();
  const encoder = new TextEncoder();
  budget = MAX_BYTES;
  for (const node of changes) {
    const path = node.previousFilename ?? node.file;
    if (node.status === "added" || !safePath(path) || !PR_SOURCE.test(path)) continue;
    const content = node.status === "deleted" ? "" : head.get(node.file);
    const old = content == null ? undefined : preimage(node, content);
    const size = old == null ? 0 : encoder.encode(old).length;
    if (old == null || size > MAX_FILE || size > budget) missing.push(path);
    else { base.set(path, old); budget -= size; }
  }
  // base.sha may have advanced independently. Never substitute its files for
  // the common ancestor used by GitHub's three-dot pull request comparison.
  if (missing.length && SHA.test(baseCommit) && budget > 0) {
    progress("Checking original definitions at the merge base");
    try {
      const url = `https://api.github.com/repos/${repo}/compare/${baseCommit}...${commit}?per_page=1`;
      const bytes = await read(url, signal, 6 * MiB);
      const sha = JSON.parse(decoder.decode(bytes)).merge_base_commit?.sha;
      if (SHA.test(sha)) {
        result.baseCommit = sha;
        await collect(missing.map(path => ({ path, size: 0, bytes: () => raw(repo, sha, path, signal) })), 24, base);
      }
    } catch { signal.throwIfAborted(); }
  }
  unavailable(missing.filter(path => !base.has(path)), "merge base");
  result.base = Array.from(base, ([path, content]) => ({ path, content }));
  signal.throwIfAborted();
  return result;
}
