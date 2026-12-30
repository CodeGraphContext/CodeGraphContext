import React, {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocation, useParams, useSearchParams } from "react-router-dom";
import JSZip from "jszip";
import {
  AlertCircle,
  Box,
  ExternalLink,
  Layers,
  Loader2,
  Maximize2,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { fetchRepositoryFiles } from "../lib/repo-fetcher";
import { parseFilesIntoGraph } from "../lib/parser";
import {
  type RepoRef,
  getPublicZipUrl,
  getZipProxyUrl,
  repoRefFromRoute,
} from "../lib/repo-provider";
import {
  buildFullExploreUrl,
  parseEmbedParams,
  type EmbedLayout,
  type EmbedTheme,
} from "../lib/embed";

const ForceGraph2D = lazy(() => import("react-force-graph-2d"));
const ForceGraph3D = lazy(() => import("react-force-graph-3d"));

interface EmbedNode {
  id: string;
  name: string;
  type: string;
  file: string;
  val: number;
  degree: number;
  callers: number;
  callees: number;
  x?: number;
  y?: number;
  z?: number;
}

interface EmbedLink {
  source: string;
  target: string;
  type: string;
}

interface EmbedGraphData {
  nodes: EmbedNode[];
  links: EmbedLink[];
  totalNodes: number;
  totalLinks: number;
  truncated: boolean;
  label: string;
}

const IGNORED_DIRS = new Set([
  "node_modules",
  ".git",
  ".github",
  "dist",
  "build",
  "out",
  "coverage",
  ".next",
  ".nuxt",
  "__pycache__",
  "venv",
  ".venv",
  "env",
  ".env",
  ".tox",
  "eggs",
  "target",
  ".gradle",
  ".idea",
  "cmake-build-debug",
  "bin",
  "obj",
  "packages",
  "vendor",
  "Pods",
  ".build",
  "DerivedData",
  ".dart_tool",
  ".vscode",
]);

const SOURCE_FILE_PATTERN =
  /\.(js|ts|jsx|tsx|py|c|h|cpp|hpp|cc|cs|go|rs|rb|php|swift|kt|kts|dart)$/;

const NODE_COLORS: Record<string, string> = {
  Repository: "#a855f7",
  Directory: "#f59e0b",
  Folder: "#f59e0b",
  File: "#38bdf8",
  Class: "#4ade80",
  Interface: "#2dd4bf",
  Trait: "#86efac",
  Function: "#facc15",
  Method: "#facc15",
  Module: "#f87171",
  Variable: "#fb923c",
  Enum: "#a78bfa",
  Struct: "#818cf8",
  Macro: "#fb7185",
  Record: "#2dd4bf",
  Union: "#a8a29e",
  Property: "#bef264",
  Annotation: "#f472b6",
  Parameter: "#94a3b8",
  Other: "#64748b",
};

const EDGE_COLORS: Record<string, string> = {
  CONTAINS: "#64748b",
  CALLS: "#c084fc",
  IMPORTS: "#38bdf8",
  INHERITS: "#4ade80",
  IMPLEMENTS: "#2dd4bf",
  INCLUDES: "#86efac",
  HAS_PARAMETER: "#facc15",
};

const THEME_TOKENS: Record<
  EmbedTheme,
  {
    bg: string;
    panelBg: string;
    panelBorder: string;
    text: string;
    muted: string;
    subtleBg: string;
    inputBg: string;
    linkAlpha: string;
    dimLinkAlpha: string;
    labelBg: string;
    labelText: string;
    accent: string;
  }
> = {
  dark: {
    bg: "#06060a",
    panelBg: "rgba(10, 10, 16, 0.82)",
    panelBorder: "rgba(255, 255, 255, 0.11)",
    text: "#f8fafc",
    muted: "#94a3b8",
    subtleBg: "rgba(255, 255, 255, 0.06)",
    inputBg: "rgba(255, 255, 255, 0.05)",
    linkAlpha: "rgba(148, 163, 184, 0.34)",
    dimLinkAlpha: "rgba(148, 163, 184, 0.06)",
    labelBg: "rgba(6, 6, 10, 0.78)",
    labelText: "rgba(248, 250, 252, 0.92)",
    accent: "#a855f7",
  },
  light: {
    bg: "#f8fafc",
    panelBg: "rgba(255, 255, 255, 0.88)",
    panelBorder: "rgba(15, 23, 42, 0.12)",
    text: "#0f172a",
    muted: "#475569",
    subtleBg: "rgba(15, 23, 42, 0.05)",
    inputBg: "rgba(15, 23, 42, 0.04)",
    linkAlpha: "rgba(71, 85, 105, 0.28)",
    dimLinkAlpha: "rgba(71, 85, 105, 0.06)",
    labelBg: "rgba(255, 255, 255, 0.88)",
    labelText: "rgba(15, 23, 42, 0.9)",
    accent: "#7c3aed",
  },
};

function isPathIgnored(path: string): boolean {
  const parts = path.split(/[/\\]/);
  return parts.some((part) => IGNORED_DIRS.has(part));
}

function getEndpointId(endpoint: string | number | { id?: string | number } | undefined): string {
  if (endpoint == null) return "";
  if (typeof endpoint === "object") return String(endpoint.id ?? "");
  return String(endpoint);
}

function formatNodeType(raw: unknown): string {
  const s = typeof raw === "string" ? raw.trim() : "";
  if (!s) return "Other";
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function normalizeGraph(
  rawNodes: any[],
  rawLinks: any[],
  maxNodes: number,
  label: string,
  alreadyTruncated = false
): EmbedGraphData {
  const nodeMap = new Map<string, Omit<EmbedNode, "degree" | "callers" | "callees">>();

  for (const n of rawNodes) {
    if (!n || n.id == null) continue;
    const id = String(n.id);
    if (nodeMap.has(id)) continue;
    const type = formatNodeType(n.type ?? n.label ?? n._labels?.[0]);
    const file = String(n.file ?? n.path ?? n.properties?.path ?? n.properties?.file ?? "");
    const name = String(n.name ?? n.label ?? n.properties?.name ?? file ?? id);
    const val = Number.isFinite(Number(n.val)) && Number(n.val) > 0 ? Number(n.val) : 3;
    nodeMap.set(id, { id, name, type, file, val });
  }

  const validLinks: EmbedLink[] = [];
  const degreeCount = new Map<string, number>();
  const callerCount = new Map<string, number>();
  const calleeCount = new Map<string, number>();

  for (const l of rawLinks) {
    if (!l) continue;
    const source = getEndpointId(l.source ?? l.from);
    const target = getEndpointId(l.target ?? l.to);
    if (!source || !target || !nodeMap.has(source) || !nodeMap.has(target)) continue;
    const type = String(l.type ?? "RELATED").toUpperCase();
    validLinks.push({ source, target, type });
    degreeCount.set(source, (degreeCount.get(source) ?? 0) + 1);
    degreeCount.set(target, (degreeCount.get(target) ?? 0) + 1);
    if (type === "CALLS") {
      calleeCount.set(source, (calleeCount.get(source) ?? 0) + 1);
      callerCount.set(target, (callerCount.get(target) ?? 0) + 1);
    }
  }

  let keptNodes: EmbedNode[] = Array.from(nodeMap.values()).map((n) => ({
    ...n,
    degree: degreeCount.get(n.id) ?? 0,
    callers: callerCount.get(n.id) ?? 0,
    callees: calleeCount.get(n.id) ?? 0,
  }));

  let truncated = alreadyTruncated;
  let keptLinks = validLinks;

  if (keptNodes.length > maxNodes) {
    truncated = true;
    keptNodes.sort((a, b) => {
      const aRepo = a.type === "Repository" ? 1 : 0;
      const bRepo = b.type === "Repository" ? 1 : 0;
      if (aRepo !== bRepo) return bRepo - aRepo;
      return b.degree - a.degree;
    });
    keptNodes = keptNodes.slice(0, maxNodes);
    const allowedIds = new Set(keptNodes.map((n) => n.id));
    keptLinks = validLinks.filter((l) => allowedIds.has(l.source) && allowedIds.has(l.target));
  }

  return {
    nodes: keptNodes,
    links: keptLinks,
    totalNodes: nodeMap.size,
    totalLinks: validLinks.length,
    truncated,
    label,
  };
}

async function fetchWithProgress(
  url: string,
  onProgress: (loaded: number, total: number) => void
): Promise<Response> {
  const response = await fetch(url);
  if (!response.ok || !response.body) return response;

  const contentLength = response.headers.get("content-length");
  const total = contentLength ? parseInt(contentLength, 10) : 0;
  let loaded = 0;
  const reader = response.body.getReader();
  const stream = new ReadableStream({
    async start(controller) {
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) {
            controller.close();
            break;
          }
          loaded += value.byteLength;
          onProgress(loaded, total);
          controller.enqueue(value);
        }
      } catch (err) {
        controller.error(err);
      }
    },
  });

  return new Response(stream, {
    headers: response.headers,
    status: response.status,
    statusText: response.statusText,
  });
}

async function fetchWithFallbackProxies(
  url: string,
  onProgress?: (loaded: number, total: number) => void
): Promise<Response> {
  if (!url) throw new Error("URL is empty");

  try {
    const res = onProgress ? await fetchWithProgress(url, onProgress) : await fetch(url);
    if (res.ok) return res;
  } catch {
    // Fall through to CORS proxies
  }

  const proxies = [
    {
      url: (u: string) => `https://corsproxy.io/?${encodeURIComponent(u)}`,
      type: "direct" as const,
    },
    {
      url: (u: string) => `https://api.codetabs.com/v1/proxy?quest=${encodeURIComponent(u)}`,
      type: "direct" as const,
    },
    {
      url: (u: string) => `https://api.allorigins.win/raw?url=${encodeURIComponent(u)}`,
      type: "direct" as const,
    },
  ];

  let lastError: unknown = null;
  for (const proxy of proxies) {
    try {
      const proxied = proxy.url(url);
      const res = onProgress ? await fetchWithProgress(proxied, onProgress) : await fetch(proxied);
      if (res.ok) return res;
      if (res.status === 403 || res.status === 429) continue;
    } catch (err) {
      lastError = err;
    }
  }
  throw lastError instanceof Error
    ? lastError
    : new Error("Failed to fetch repository archive.");
}

async function tryFetchBranchZip(
  ref: RepoRef,
  branch: string,
  onProgress: (text: string, value: number) => void
): Promise<{ path: string; content: string }[] | null> {
  const candidates = [getZipProxyUrl(ref, branch), getPublicZipUrl(ref, branch)];
  for (const url of candidates) {
    try {
      onProgress(`Downloading ${branch} archive...`, 15);
      const res = url.startsWith("/")
        ? await fetch(url)
        : await fetchWithFallbackProxies(url);
      if (!res.ok) continue;
      const contentType = res.headers.get("content-type") || "";
      if (contentType.includes("text/html") || contentType.includes("application/json")) {
        continue;
      }
      const buffer = await res.arrayBuffer();
      const jszip = await JSZip.loadAsync(buffer);
      const files: { path: string; content: string }[] = [];
      const tasks: Promise<void>[] = [];
      jszip.forEach((path, entry) => {
        if (!entry.dir && SOURCE_FILE_PATTERN.test(path) && !isPathIgnored(path)) {
          tasks.push(
            entry.async("text").then((content) => {
              const slashIdx = path.indexOf("/");
              files.push({ path: slashIdx >= 0 ? path.substring(slashIdx + 1) : path, content });
            })
          );
        }
      });
      if (tasks.length === 0) return null;
      await Promise.all(tasks);
      return files;
    } catch {
      // Try next candidate or fall back to fetchRepositoryFiles
    }
  }
  return null;
}

async function loadBundleFromUrl(
  bundleUrl: string,
  fallbackLabel: string,
  maxNodes: number,
  onProgress: (text: string, value: number) => void
): Promise<EmbedGraphData> {
  onProgress("Downloading graph bundle...", 20);
  const res = await fetch(bundleUrl);
  if (!res.ok) {
    throw new Error(`Failed to fetch bundle (HTTP ${res.status}).`);
  }

  const contentType = (res.headers.get("content-type") || "").toLowerCase();
  const lowerUrl = bundleUrl.toLowerCase();
  const looksLikeJson =
    contentType.includes("application/json") || /\.json(\?|#|$)/.test(lowerUrl);
  const looksLikeBase64 = /\.(base64|txt)(\?|#|$)/.test(lowerUrl);

  if (looksLikeJson) {
    onProgress("Parsing JSON graph...", 70);
    const json = await res.json();
    const rawNodes = Array.isArray(json?.nodes) ? json.nodes : [];
    const rawLinks = Array.isArray(json?.links)
      ? json.links
      : Array.isArray(json?.edges)
        ? json.edges
        : [];
    if (rawNodes.length === 0) {
      throw new Error("Bundle JSON does not contain any graph nodes.");
    }
    const label = String(json?.metadata?.repo || fallbackLabel || "Graph bundle");
    return normalizeGraph(rawNodes, rawLinks, maxNodes, label);
  }

  onProgress("Unzipping bundle...", 55);
  let buffer: ArrayBuffer;
  if (looksLikeBase64) {
    const base64Text = (await res.text()).trim();
    const binary = atob(base64Text);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    buffer = bytes.buffer;
  } else {
    buffer = await res.arrayBuffer();
  }

  const jszip = await JSZip.loadAsync(buffer);
  const nodesFile = jszip.file("nodes.jsonl");
  const edgesFile = jszip.file("edges.jsonl");
  if (!nodesFile || !edgesFile) {
    throw new Error("Invalid CGC bundle: missing nodes.jsonl or edges.jsonl.");
  }

  let repoLabel = fallbackLabel;
  const metaFile = jszip.file("metadata.json");
  if (metaFile) {
    try {
      const meta = JSON.parse(await metaFile.async("text"));
      if (meta?.repo) repoLabel = String(meta.repo);
    } catch {
      // ignore invalid metadata
    }
  }

  const rawNodes = (await nodesFile.async("text"))
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      try {
        const obj = JSON.parse(line);
        const { _id, _labels, ...props } = obj;
        return {
          id: String(_id),
          name: props.name || props.label || props.path || "Unknown",
          type: Array.isArray(_labels) && _labels[0] ? _labels[0] : "Other",
          file: props.path || props.file || "",
          val:
            Array.isArray(_labels) &&
            ["Repository", "Class", "Interface", "Trait"].includes(_labels[0])
              ? 5
              : 3,
        };
      } catch {
        return null;
      }
    })
    .filter(Boolean);

  const rawLinks = (await edgesFile.async("text"))
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      try {
        const obj = JSON.parse(line);
        return {
          source: String(obj.from),
          target: String(obj.to),
          type: String(obj.type || "RELATED").toUpperCase(),
        };
      } catch {
        return null;
      }
    })
    .filter(Boolean);

  return normalizeGraph(rawNodes, rawLinks, maxNodes, repoLabel);
}

const Embed: React.FC = () => {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const { owner, repo, "*": gitlabSplat } = useParams();

  const isGitlabRoute = location.pathname.startsWith("/embed/gitlab/");
  const repoRef = useMemo(
    () =>
      isGitlabRoute
        ? repoRefFromRoute("gitlab", undefined, undefined, gitlabSplat)
        : repoRefFromRoute("github", owner, repo),
    [isGitlabRoute, gitlabSplat, owner, repo]
  );

  const embedParams = useMemo(() => parseEmbedParams(searchParams), [searchParams]);
  const [layout, setLayout] = useState<EmbedLayout>(embedParams.layout);
  const theme: EmbedTheme = embedParams.theme;
  const tokens = THEME_TOKENS[theme];

  useEffect(() => {
    setLayout(embedParams.layout);
  }, [embedParams.layout]);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const graphRef = useRef<any>(null);
  const hasFittedRef = useRef(false);

  const [size, setSize] = useState<{ width: number; height: number }>({
    width: typeof window !== "undefined" ? window.innerWidth : 800,
    height: typeof window !== "undefined" ? window.innerHeight : 500,
  });

  const [graphData, setGraphData] = useState<EmbedGraphData | null>(null);
  const [loading, setLoading] = useState(true);
  const [progressText, setProgressText] = useState("Preparing code graph...");
  const [progressValue, setProgressValue] = useState(5);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  const [searchQuery, setSearchQuery] = useState("");
  const [hoveredNode, setHoveredNode] = useState<EmbedNode | null>(null);
  const [selectedNode, setSelectedNode] = useState<EmbedNode | null>(null);

  const fullExploreUrl = useMemo(() => {
    if (!repoRef) return "https://cgc.codes/explore";
    return buildFullExploreUrl({
      owner: repoRef.owner,
      repo: repoRef.repo,
      provider: repoRef.provider,
      bundleUrl: embedParams.bundleUrl,
    });
  }, [repoRef, embedParams.bundleUrl]);

  // Keep canvas sized cleanly to the exact iframe viewport
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const updateSize = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        setSize({ width: Math.round(rect.width), height: Math.round(rect.height) });
      }
    };

    updateSize();
    const observer = new ResizeObserver(updateSize);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Load graph data from bundle_url or repository source
  useEffect(() => {
    const abortController = new AbortController();
    hasFittedRef.current = false;
    setSelectedNode(null);
    setHoveredNode(null);
    setError(null);
    setLoading(true);
    setProgressText("Initializing...");
    setProgressValue(5);

    const run = async () => {
      try {
        if (embedParams.bundleUrl) {
          const data = await loadBundleFromUrl(
            embedParams.bundleUrl,
            repoRef?.fullPath || "Graph bundle",
            embedParams.maxNodes,
            (text, value) => {
              if (!abortController.signal.aborted) {
                setProgressText(text);
                setProgressValue(value);
              }
            }
          );
          if (!abortController.signal.aborted) {
            setGraphData(data);
            setProgressValue(100);
          }
          return;
        }

        if (!repoRef) {
          throw new Error("Invalid repository path for embed view.");
        }

        let files: { path: string; content: string }[] | null = null;
        if (embedParams.branch) {
          files = await tryFetchBranchZip(repoRef, embedParams.branch, (text, value) => {
            if (!abortController.signal.aborted) {
              setProgressText(text);
              setProgressValue(value);
            }
          });
        }

        if (!files) {
          const fetched = await fetchRepositoryFiles(repoRef, {
            onProgressText: (text) => {
              if (!abortController.signal.aborted) setProgressText(text);
            },
            onProgressValue: (value) => {
              if (!abortController.signal.aborted) setProgressValue(value);
            },
            isPathIgnored,
            fetchWithProgress,
            fetchWithFallbackProxies,
          });
          files = fetched.files;
        }

        if (abortController.signal.aborted) return;

        setProgressText(`Parsing ${files.length} files into graph...`);
        setProgressValue(58);

        const parsed = await parseFilesIntoGraph(
          files,
          (msg, pct) => {
            if (!abortController.signal.aborted && pct >= 0) {
              setProgressText(msg || "Parsing AST...");
              setProgressValue(Math.max(58, Math.min(96, pct)));
            }
          },
          {
            indexVariables: false,
            maxNodes: embedParams.maxNodes,
            maxEdges: embedParams.maxNodes * 4,
            signal: abortController.signal,
          }
        );

        if (abortController.signal.aborted) return;

        const normalized = normalizeGraph(
          parsed.nodes || [],
          parsed.links || [],
          embedParams.maxNodes,
          repoRef.fullPath,
          Boolean(parsed.truncated)
        );
        setGraphData(normalized);
        setProgressValue(100);
      } catch (err: any) {
        if (abortController.signal.aborted) return;
        const message =
          err instanceof Error
            ? err.message
            : "Unable to load this repository graph.";
        setError(message);
      } finally {
        if (!abortController.signal.aborted) {
          setLoading(false);
        }
      }
    };

    run();
    return () => abortController.abort();
  }, [
    repoRef?.fullPath,
    repoRef?.provider,
    embedParams.bundleUrl,
    embedParams.branch,
    embedParams.maxNodes,
    reloadNonce,
  ]);

  const normalizedSearch = searchQuery.trim().toLowerCase();

  const matchingNodeIds = useMemo(() => {
    if (!graphData || !normalizedSearch) return null;
    const matches = new Set<string>();
    for (const node of graphData.nodes) {
      if (
        node.name.toLowerCase().includes(normalizedSearch) ||
        node.file.toLowerCase().includes(normalizedSearch) ||
        node.type.toLowerCase().includes(normalizedSearch)
      ) {
        matches.add(node.id);
      }
    }
    return matches;
  }, [graphData, normalizedSearch]);

  const fitGraphToView = useCallback(() => {
    const fg = graphRef.current;
    if (!fg) return;
    try {
      if (typeof fg.zoomToFit === "function") {
        fg.zoomToFit(450, 48);
      }
    } catch {
      // Ignore if graph isn't initialized yet
    }
  }, []);

  const handleEngineStop = useCallback(() => {
    if (!hasFittedRef.current) {
      hasFittedRef.current = true;
      fitGraphToView();
    }
  }, [fitGraphToView]);

  const handleNodeClick = useCallback((node: any) => {
    if (!node) return;
    setSelectedNode(node as EmbedNode);
    const fg = graphRef.current;
    if (!fg) return;
    try {
      if (layout === "2d" && typeof fg.centerAt === "function") {
        fg.centerAt(node.x, node.y, 400);
      } else if (layout === "3d" && typeof fg.cameraPosition === "function") {
        const dist = 120;
        const hypot = Math.hypot(node.x || 0, node.y || 0, node.z || 0) || 1;
        const ratio = 1 + dist / hypot;
        fg.cameraPosition(
          {
            x: (node.x || 0) * ratio,
            y: (node.y || 0) * ratio,
            z: (node.z || 0) * ratio,
          },
          node,
          500
        );
      }
    } catch {
      // Ignore camera errors
    }
  }, [layout]);

  const getNodeColor = useCallback(
    (node: any): string => {
      const base = NODE_COLORS[node.type] || NODE_COLORS.Other;
      if (matchingNodeIds && !matchingNodeIds.has(node.id)) {
        return theme === "dark" ? "rgba(100,116,139,0.2)" : "rgba(148,163,184,0.25)";
      }
      return base;
    },
    [matchingNodeIds, theme]
  );

  const getLinkColor = useCallback(
    (link: any): string => {
      if (matchingNodeIds) {
        const srcId = getEndpointId(link.source);
        const tgtId = getEndpointId(link.target);
        if (matchingNodeIds.has(srcId) || matchingNodeIds.has(tgtId)) {
          return EDGE_COLORS[link.type] || tokens.accent;
        }
        return tokens.dimLinkAlpha;
      }
      if (selectedNode) {
        const srcId = getEndpointId(link.source);
        const tgtId = getEndpointId(link.target);
        if (srcId === selectedNode.id || tgtId === selectedNode.id) {
          return EDGE_COLORS[link.type] || tokens.accent;
        }
        return tokens.dimLinkAlpha;
      }
      return tokens.linkAlpha;
    },
    [matchingNodeIds, selectedNode, tokens]
  );

  const paintNode2D = useCallback(
    (node: any, ctx: CanvasRenderingContext2D, globalScale: number) => {
      const isSelected = selectedNode?.id === node.id;
      const isHovered = hoveredNode?.id === node.id;
      const isMatched = !matchingNodeIds || matchingNodeIds.has(node.id);
      const baseRadius = Math.max(2.4, Math.min(9, 2.2 + Math.sqrt(node.degree || 0) * 0.9));
      const radius = isSelected || isHovered ? baseRadius * 1.4 : baseRadius;
      const color = getNodeColor(node);

      if (isSelected || isHovered) {
        ctx.beginPath();
        ctx.arc(node.x, node.y, radius + 3 / Math.max(globalScale, 0.5), 0, 2 * Math.PI);
        ctx.fillStyle = theme === "dark" ? "rgba(168, 85, 247, 0.28)" : "rgba(124, 58, 237, 0.22)";
        ctx.fill();
      }

      ctx.beginPath();
      ctx.arc(node.x, node.y, radius, 0, 2 * Math.PI);
      ctx.fillStyle = color;
      ctx.fill();

      const shouldShowLabel =
        isSelected ||
        isHovered ||
        (matchingNodeIds !== null && isMatched && matchingNodeIds.size <= 40) ||
        (embedParams.showLabels && isMatched && globalScale >= 0.65) ||
        (isMatched && globalScale >= 2.2);

      if (shouldShowLabel && node.name) {
        const fontSize = Math.max(9, Math.min(13, 11 / Math.max(globalScale * 0.7, 0.55)));
        ctx.font = `500 ${fontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
        const label = node.name.length > 28 ? `${node.name.slice(0, 27)}…` : node.name;
        const textWidth = ctx.measureText(label).width;
        const padX = 4;
        const padY = 2;
        const boxY = node.y + radius + 3;

        ctx.fillStyle = tokens.labelBg;
        ctx.fillRect(
          node.x - textWidth / 2 - padX,
          boxY,
          textWidth + padX * 2,
          fontSize + padY * 2
        );
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        ctx.fillStyle = tokens.labelText;
        ctx.fillText(label, node.x, boxY + padY);
      }
    },
    [
      selectedNode,
      hoveredNode,
      matchingNodeIds,
      getNodeColor,
      embedParams.showLabels,
      theme,
      tokens,
    ]
  );

  // Build force-graph clone only when data changes so 2D/3D switches stay smooth
  const activeGraphData = useMemo(() => {
    if (!graphData) return { nodes: [], links: [] };
    return {
      nodes: graphData.nodes.map((n) => ({ ...n })),
      links: graphData.links.map((l) => ({ ...l })),
    };
  }, [graphData, layout]);

  useEffect(() => {
    hasFittedRef.current = false;
  }, [layout]);

  const titleLabel = graphData?.label || repoRef?.fullPath || "CodeGraphContext";

  return (
    <div
      ref={containerRef}
      style={{
        backgroundColor: tokens.bg,
        color: tokens.text,
      }}
      className="fixed inset-0 w-screen h-screen overflow-hidden select-none font-sans"
    >
      {/* Slim translucent header bar */}
      {!embedParams.hideHeader && (
        <header
          style={{
            backgroundColor: tokens.panelBg,
            borderColor: tokens.panelBorder,
          }}
          className="absolute top-2.5 left-2.5 right-2.5 z-20 flex items-center justify-between gap-2 px-3 py-1.5 rounded-xl border backdrop-blur-md"
        >
          <div className="flex items-center gap-2 min-w-0">
            <span
              style={{ backgroundColor: tokens.accent }}
              className="w-2 h-2 rounded-full shrink-0"
            />
            <span className="text-xs font-semibold truncate">{titleLabel}</span>
            {embedParams.branch && (
              <span
                style={{ backgroundColor: tokens.subtleBg, color: tokens.muted }}
                className="hidden sm:inline-block text-[10px] font-mono px-1.5 py-0.5 rounded shrink-0"
              >
                {embedParams.branch}
              </span>
            )}
            {graphData && (
              <span
                style={{ color: tokens.muted }}
                className="hidden md:inline-block text-[10px] font-mono shrink-0"
              >
                {graphData.nodes.length.toLocaleString()} nodes ·{" "}
                {graphData.links.length.toLocaleString()} edges
                {graphData.truncated ? " (trimmed)" : ""}
              </span>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {graphData && (
              <div
                style={{ backgroundColor: tokens.inputBg, borderColor: tokens.panelBorder }}
                className="hidden sm:flex items-center gap-1.5 px-2 py-1 rounded-lg border"
              >
                <Search className="w-3 h-3 opacity-60" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Filter symbols..."
                  aria-label="Filter graph symbols"
                  className="bg-transparent outline-none text-[11px] w-24 md:w-32 placeholder:opacity-50"
                />
                {searchQuery && (
                  <button
                    type="button"
                    onClick={() => setSearchQuery("")}
                    aria-label="Clear filter"
                    className="opacity-60 hover:opacity-100"
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </div>
            )}

            <button
              type="button"
              onClick={() => setLayout((prev) => (prev === "2d" ? "3d" : "2d"))}
              title={`Switch to ${layout === "2d" ? "3D" : "2D"} view`}
              style={{ backgroundColor: tokens.subtleBg, borderColor: tokens.panelBorder }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[10px] font-mono font-semibold uppercase hover:opacity-90 transition-opacity"
            >
              {layout === "2d" ? (
                <>
                  <Box className="w-3 h-3" />
                  <span>3D</span>
                </>
              ) : (
                <>
                  <Layers className="w-3 h-3" />
                  <span>2D</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={fitGraphToView}
              title="Fit graph to view"
              aria-label="Fit graph to view"
              style={{ backgroundColor: tokens.subtleBg, borderColor: tokens.panelBorder }}
              className="inline-flex items-center justify-center p-1.5 rounded-lg border hover:opacity-90 transition-opacity"
            >
              <Maximize2 className="w-3 h-3" />
            </button>

            <a
              href={fullExploreUrl}
              target="_blank"
              rel="noopener noreferrer"
              title="Open full explorer"
              style={{ backgroundColor: tokens.subtleBg, borderColor: tokens.panelBorder }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[10px] font-semibold hover:opacity-90 transition-opacity"
            >
              <span className="hidden sm:inline">Explore</span>
              <ExternalLink className="w-3 h-3" />
            </a>
          </div>
        </header>
      )}

      {/* Main Graph Viewport */}
      {loading ? (
        <div className="w-full h-full flex flex-col items-center justify-center px-6 text-center gap-3">
          <Loader2
            className="w-7 h-7 animate-spin"
            style={{ color: tokens.accent }}
          />
          <div className="space-y-1 max-w-xs w-full">
            <p className="text-xs font-semibold truncate">{titleLabel}</p>
            <p className="text-[11px] font-mono" style={{ color: tokens.muted }}>
              {progressText}
            </p>
            <div
              className="w-full h-1 rounded-full overflow-hidden mt-2"
              style={{ backgroundColor: tokens.subtleBg }}
            >
              <div
                className="h-full rounded-full transition-all duration-300"
                style={{
                  width: `${Math.max(4, Math.min(100, progressValue))}%`,
                  backgroundColor: tokens.accent,
                }}
              />
            </div>
          </div>
        </div>
      ) : error ? (
        <div className="w-full h-full flex flex-col items-center justify-center px-6 text-center">
          <div
            style={{
              backgroundColor: tokens.panelBg,
              borderColor: tokens.panelBorder,
            }}
            className="max-w-sm w-full rounded-2xl border p-5 backdrop-blur-md space-y-3"
          >
            <div className="flex items-center justify-center gap-2 text-rose-400">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <h1 className="text-xs font-semibold">Unable to load graph embed</h1>
            </div>
            <p className="text-[11px] leading-relaxed" style={{ color: tokens.muted }}>
              {error}
            </p>
            <div className="flex items-center justify-center gap-2 pt-1">
              <button
                type="button"
                onClick={() => setReloadNonce((n) => n + 1)}
                style={{
                  backgroundColor: tokens.subtleBg,
                  borderColor: tokens.panelBorder,
                }}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border text-[11px] font-medium hover:opacity-90 transition-opacity"
              >
                <RefreshCw className="w-3 h-3" />
                Retry
              </button>
              <a
                href={fullExploreUrl}
                target="_blank"
                rel="noopener noreferrer"
                style={{ backgroundColor: tokens.accent }}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[11px] font-medium text-white hover:opacity-90 transition-opacity"
              >
                Open full explorer
                <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </div>
        </div>
      ) : (
        <Suspense
          fallback={
            <div className="w-full h-full flex items-center justify-center">
              <Loader2 className="w-6 h-6 animate-spin" style={{ color: tokens.accent }} />
            </div>
          }
        >
          {layout === "3d" ? (
            <ForceGraph3D
              ref={graphRef}
              width={size.width}
              height={size.height}
              graphData={activeGraphData}
              backgroundColor={tokens.bg}
              nodeColor={getNodeColor}
              nodeLabel={(n: any) => `${n.name} (${n.type})`}
              nodeVal={(n: any) => Math.max(1, Math.min(8, 1.2 + Math.sqrt(n.degree || 0) * 0.6))}
              linkColor={getLinkColor}
              linkOpacity={0.55}
              linkWidth={0.6}
              cooldownTicks={90}
              onEngineStop={handleEngineStop}
              onNodeClick={handleNodeClick}
              onNodeHover={(node: any) => setHoveredNode(node || null)}
              onBackgroundClick={() => setSelectedNode(null)}
              showNavInfo={false}
            />
          ) : (
            <ForceGraph2D
              ref={graphRef}
              width={size.width}
              height={size.height}
              graphData={activeGraphData}
              backgroundColor={tokens.bg}
              nodeCanvasObject={paintNode2D}
              nodePointerAreaPaint={(node: any, color: string, ctx: CanvasRenderingContext2D) => {
                const r = Math.max(5, Math.min(12, 4 + Math.sqrt(node.degree || 0)));
                ctx.fillStyle = color;
                ctx.beginPath();
                ctx.arc(node.x, node.y, r, 0, 2 * Math.PI);
                ctx.fill();
              }}
              nodeLabel={(n: any) => `${n.name} (${n.type})${n.file ? ` — ${n.file}` : ""}`}
              linkColor={getLinkColor}
              linkWidth={(link: any) => {
                const srcId = getEndpointId(link.source);
                const tgtId = getEndpointId(link.target);
                if (selectedNode && (srcId === selectedNode.id || tgtId === selectedNode.id)) {
                  return 1.6;
                }
                return 0.7;
              }}
              linkDirectionalArrowLength={2.8}
              linkDirectionalArrowRelPos={1}
              cooldownTicks={100}
              onEngineStop={handleEngineStop}
              onNodeClick={handleNodeClick}
              onNodeHover={(node: any) => setHoveredNode(node || null)}
              onBackgroundClick={() => setSelectedNode(null)}
            />
          )}
        </Suspense>
      )}

      {/* Search match count badge when filtering */}
      {!embedParams.hideHeader && matchingNodeIds && !loading && !error && (
        <div
          style={{
            backgroundColor: tokens.panelBg,
            borderColor: tokens.panelBorder,
            color: tokens.muted,
          }}
          className="absolute top-12 left-2.5 z-20 px-2 py-0.5 rounded-md border text-[10px] font-mono backdrop-blur-md"
        >
          {matchingNodeIds.size} match{matchingNodeIds.size === 1 ? "" : "es"}
        </div>
      )}

      {/* Compact clicked-node details card */}
      {selectedNode && !loading && !error && (
        <aside
          style={{
            backgroundColor: tokens.panelBg,
            borderColor: tokens.panelBorder,
          }}
          className="absolute bottom-2.5 left-2.5 z-20 max-w-[260px] w-[calc(100%-170px)] min-w-[180px] rounded-xl border p-2.5 backdrop-blur-md shadow-lg"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <span
                  className="w-2 h-2 rounded-full shrink-0"
                  style={{ backgroundColor: NODE_COLORS[selectedNode.type] || NODE_COLORS.Other }}
                />
                <span className="text-xs font-semibold truncate">{selectedNode.name}</span>
              </div>
              <span
                style={{ backgroundColor: tokens.subtleBg, color: tokens.muted }}
                className="inline-block mt-1 px-1.5 py-0.5 rounded text-[9px] font-mono uppercase tracking-wider"
              >
                {selectedNode.type}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setSelectedNode(null)}
              aria-label="Close node details"
              className="p-0.5 rounded opacity-60 hover:opacity-100"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>

          {selectedNode.file && (
            <p
              className="mt-1.5 text-[10px] font-mono truncate"
              style={{ color: tokens.muted }}
              title={selectedNode.file}
            >
              {selectedNode.file}
            </p>
          )}

          <div
            className="mt-2 pt-1.5 border-t flex items-center gap-3 text-[10px] font-mono"
            style={{ borderColor: tokens.panelBorder, color: tokens.muted }}
          >
            <span>
              <strong style={{ color: tokens.text }}>{selectedNode.callers}</strong> callers
            </span>
            <span>
              <strong style={{ color: tokens.text }}>{selectedNode.callees}</strong> callees
            </span>
            {selectedNode.degree !== selectedNode.callers + selectedNode.callees && (
              <span>
                <strong style={{ color: tokens.text }}>{selectedNode.degree}</strong> links
              </span>
            )}
          </div>
        </aside>
      )}

      {/* Subtle bottom-right watermark */}
      <a
        href="https://cgc.codes"
        target="_blank"
        rel="noopener noreferrer"
        style={{
          backgroundColor: tokens.panelBg,
          borderColor: tokens.panelBorder,
          color: tokens.muted,
        }}
        className="absolute bottom-2.5 right-2.5 z-20 inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[10px] font-medium backdrop-blur-md hover:opacity-100 opacity-85 transition-opacity"
      >
        <span>Powered by</span>
        <span style={{ color: tokens.text }} className="font-semibold">
          CodeGraphContext
        </span>
      </a>
    </div>
  );
};

export default Embed;
