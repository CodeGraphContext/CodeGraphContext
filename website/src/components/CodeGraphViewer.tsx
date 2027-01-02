import ForceGraph2D from "react-force-graph-2d";
import ForceGraph3D from "react-force-graph-3d";
import RepositorySummary from "./RepositorySummary";
import * as THREE from "three";
import { useCallback, useRef, useState, useEffect, useMemo } from "react";
import { useParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import {
  ArrowLeft, ZoomIn, ZoomOut, Maximize, FileCode, Search,
  Eye, EyeOff, Settings2, Palette, Star,
  ChevronRight, ChevronDown, Folder, FolderOpen,
  PanelLeftClose, PanelLeftOpen,
  Layers, Check, X, Code2, Sun, Moon, ChevronUp, Route,
  Download, UploadCloud, Menu, MessageSquare, Copy, Loader2, Zap, Flame, AlertTriangle
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { useTheme } from "next-themes";
import FlowchartSVG from "./FlowchartSVG";
import { packageCgcBundle, downloadBlob, publishCgcBundle } from "../lib/cgc-exporter";
import { exportSvg } from "../lib/svg-exporter";
import { packageInteractiveExport } from "../lib/html-exporter";
import { toast } from "sonner";
import { getOrCreateSessionId } from "../lib/utils";
import { generateNodeSummary, type NodeSummary, loadLLMConfig, saveLLMConfig, type LLMConfig, executeClientAIQuery, LLM_PROVIDERS, isLLMConfigured, resolveBaseUrl, ollamaOriginsCommand } from "../lib/summary-engine";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "./ui/alert-dialog";

const PALETTE = {
  dark: {
    bg: '#020202',
    panelBg: '#0d0d0d',
    text: '#ffffff',
    textSecondary: '#d4d4d8',
    mutedText: '#9ca3af',
    dimText: '#6b7280',
    border: 'rgba(255,255,255,0.07)',
    nodeLabel: 'rgba(255,255,255,0.9)',
    nodeLabelDim: 'rgba(255,255,255,0.1)',
    gridColor: '#0d0d14',
    canvasBg: '#020202',
    hoverBg: 'white/5',
    legendBg: 'bg-black/50 hover:bg-black/70',
    controlBg: 'bg-black/60',
    badgeBg: 'bg-black/40',
    viewportGradient: 'bg-[radial-gradient(circle_at_center,_#0a0a0a_0%,_#000_100%)]',
  },
  light: {
    bg: '#f5f5f7',
    panelBg: '#ffffff',
    text: '#1a1a1a',
    textSecondary: '#374151',
    mutedText: '#6b7280',
    dimText: '#9ca3af',
    border: 'rgba(0,0,0,0.1)',
    nodeLabel: 'rgba(0,0,0,0.85)',
    nodeLabelDim: 'rgba(0,0,0,0.08)',
    gridColor: '#e5e5ea',
    canvasBg: '#f5f5f7',
    hoverBg: 'black/5',
    legendBg: 'bg-white/80 hover:bg-white/90',
    controlBg: 'bg-white/80',
    badgeBg: 'bg-white/80',
    viewportGradient: 'bg-[radial-gradient(circle_at_center,_#f0f0f2_0%,_#e8e8ec_100%)]',
  },
} as const;

const DEFAULT_NODE_COLORS: Record<string, string> = {
  Repository: '#ffffff',
  Directory: '#f59e0b',
  File: '#42a5f5',
  Class: '#66bb6a',
  Interface: '#26a69a',
  Trait: '#81c784',
  Function: '#ffca28',
  Module: '#ef5350',
  Variable: '#ffa726',
  Enum: '#7e57c2',
  Struct: '#5c6bc0',
  Macro: '#ff7043',
  Record: '#4db6ac',
  Union: '#8d6e63',
  Property: '#dce775',
  Annotation: '#ec407a',
  Parameter: '#90a4ae',
  Other: '#78909c'
};

const DEFAULT_EDGE_COLORS: Record<string, string> = {
  CONTAINS: '#ffffff',
  CALLS: '#ab47bc',
  IMPORTS: '#42a5f5',
  INHERITS: '#66bb6a',
  IMPLEMENTS: '#26a69a',
  INCLUDES: '#81c784',
  HAS_PARAMETER: '#ffca28'
};

// ─── Visualization Modes ─────────────────────────────────────────────────────
type VisualizationMode = 'classic' | 'curvy' | 'icon' | 'neon' | 'galaxy' | 'mermaid' | 'city3d' | 'graph3d';

const VISUALIZATION_MODES: { id: VisualizationMode; name: string; description: string; previewColor: string }[] = [
  { id: 'classic', name: 'Classic', description: 'Standard colored circles', previewColor: '#42a5f5' },
  { id: 'curvy', name: 'Curvy 2D', description: 'Smooth Bezier curved edges', previewColor: '#ec407a' },
  { id: 'mermaid', name: 'Flowchart', description: 'SVG diagram with Bezier edges', previewColor: '#26c6da' },
  { id: 'icon', name: 'Icon', description: 'Emoji icons by node type', previewColor: '#ffca28' },
  { id: 'city3d', name: 'City 3D', description: '3D cityscape with buildings', previewColor: '#ff9800' },
  { id: 'graph3d', name: '3D Graph', description: 'Force-directed 3D with spheres', previewColor: '#42a5f5' },
  { id: 'neon', name: 'Neon Glow', description: 'Cyberpunk neon bloom effect', previewColor: '#00ff88' },
  { id: 'galaxy', name: 'Galaxy', description: 'Orbital rings by connections', previewColor: '#7e57c2' },
];

const EMOJI_MAP: Record<string, string> = {
  Repository: '🌐', Module: '🧩', Directory: '📁', File: '📄',
  Class: '🏛️', Struct: '🧊', Interface: '🔌', Trait: '🧬',
  Enum: '🔢', Annotation: '🏷️', Function: '⚙️',
  Macro: '🔧', Record: '📋', Union: '🔗', Property: '🏠',
};

// ─── City 3D Island Layout ───────────────────────────────────────────────────
interface CityPlatform {
  x: number; z: number; w: number; h: number;
  depth: number; name: string; path: string;
}

function countTreeLeaves(node: TreeNode, nodesByFile: Map<string, any[]>): number {
  if (!node.isDir) return Math.max(1, (nodesByFile.get(node.path) || []).length);
  if (node.children.length === 0) return 1;
  return node.children.reduce((sum, child) => sum + countTreeLeaves(child, nodesByFile), 0);
}

const PLATFORM_LAYER_H = 1.0;
const PLATFORM_PAD = 2.5;

function layoutCityIslands(
  items: TreeNode[],
  rect: { x: number; z: number; w: number; h: number },
  nodesByFile: Map<string, any[]>,
  positions: Map<number, { x: number; z: number; platformTop: number }>,
  platforms: CityPlatform[],
  depth: number = 0
) {
  if (items.length === 0) return;
  const weights = items.map(item => countTreeLeaves(item, nodesByFile));
  const total = weights.reduce((a, b) => a + b, 0) || 1;
  const isHoriz = rect.w >= rect.h;
  let offset = 0;
  const GAP = 3;

  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const ratio = weights[i] / total;
    let cr: { x: number; z: number; w: number; h: number };
    if (isHoriz) {
      const w = rect.w * ratio;
      cr = { x: rect.x + offset, z: rect.z, w: Math.max(w - GAP, 1), h: rect.h };
      offset += w;
    } else {
      const h = rect.h * ratio;
      cr = { x: rect.x, z: rect.z + offset, w: rect.w, h: Math.max(h - GAP, 1) };
      offset += h;
    }
    if (item.isDir) {
      platforms.push({ x: cr.x, z: cr.z, w: cr.w, h: cr.h, depth, name: item.name, path: item.path });
      const inner = {
        x: cr.x + PLATFORM_PAD, z: cr.z + PLATFORM_PAD,
        w: Math.max(cr.w - PLATFORM_PAD * 2, 1),
        h: Math.max(cr.h - PLATFORM_PAD * 2, 1),
      };
      layoutCityIslands(item.children, inner, nodesByFile, positions, platforms, depth + 1);
    } else {
      const nodes = nodesByFile.get(item.path) || [];
      if (nodes.length === 0) return;
      const platformTop = depth * PLATFORM_LAYER_H;
      const cols = Math.max(1, Math.ceil(Math.sqrt(nodes.length)));
      const rows = Math.ceil(nodes.length / cols);
      const cellW = cr.w / cols;
      const cellH = cr.h / rows;
      nodes.forEach((node: any, idx: number) => {
        positions.set(node.id, {
          x: cr.x + cellW * ((idx % cols) + 0.5),
          z: cr.z + cellH * (Math.floor(idx / cols) + 0.5),
          platformTop,
        });
      });
    }
  }
}

const CITY_HEIGHTS: Record<string, number> = {
  Class: 14, Interface: 12, Trait: 12, Struct: 13, Enum: 10,
  Function: 7, Module: 6, File: 2.5, Variable: 2, Annotation: 3,
  Parameter: 1.5, Other: 4, Repository: 0, Directory: 0,
};

const CITY_ARC_SEGMENTS = 24;

// ─── Tree Building ────────────────────────────────────────────────────────────
interface TreeNode {
  name: string;
  path: string;
  isDir: boolean;
  children: TreeNode[];
}

function buildTree(files: string[]): TreeNode[] {
  const root: TreeNode[] = [];

  for (const filePath of files) {
    const parts = filePath.split('/').filter(Boolean);
    let current = root;

    for (let i = 0; i < parts.length; i++) {
      const part = parts[i];
      const isLast = i === parts.length - 1;
      // For leaf nodes (files) we MUST store the original full path from data.files,
      // otherwise onFileClick won't match `n.file === path` in the graph data.
      const nodePath = isLast ? filePath : parts.slice(0, i + 1).join('/');

      let node = current.find(n => n.name === part);
      if (!node) {
        node = { name: part, path: nodePath, isDir: !isLast, children: [] };
        current.push(node);
      }
      current = node.children;
    }
  }

  // Sort: folders first, then files, each alphabetically
  const sortNodes = (nodes: TreeNode[]): TreeNode[] =>
    nodes
      .sort((a, b) => {
        if (a.isDir && !b.isDir) return -1;
        if (!a.isDir && b.isDir) return 1;
        return a.name.localeCompare(b.name);
      })
      .map(n => ({ ...n, children: sortNodes(n.children) }));

  return sortNodes(root);
}

// ─── Tree Item ────────────────────────────────────────────────────────────────
function TreeItem({
  node,
  depth,
  selectedFile,
  onFileClick,
  searchQuery,
}: {
  node: TreeNode;
  depth: number;
  selectedFile: string | null;
  onFileClick: (path: string | null) => void;
  searchQuery: string;
}) {
  const [open, setOpen] = useState(depth < 2);

  // Auto-expand when search active
  useEffect(() => {
    if (searchQuery) setOpen(true);
  }, [searchQuery]);

  const isMatch = node.name.toLowerCase().includes(searchQuery.toLowerCase());
  const hasMatchingDescendant = (n: TreeNode): boolean =>
    n.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
    n.children.some(hasMatchingDescendant);

  if (searchQuery && !hasMatchingDescendant(node) && !isMatch) return null;

  const indent = depth * 12;

  if (node.isDir) {
    return (
      <div>
        <button
          onClick={() => setOpen(o => !o)}
          className="w-full flex items-center gap-1 py-[3px] px-2 rounded-lg text-gray-400 hover:text-white hover:bg-purple-500/10 transition-colors group"
          style={{ paddingLeft: `${indent + 8}px` }}
        >
          {open
            ? <ChevronDown className="w-3 h-3 flex-shrink-0 text-gray-500" />
            : <ChevronRight className="w-3 h-3 flex-shrink-0 text-gray-500" />}
          {open
            ? <FolderOpen className="w-3.5 h-3.5 flex-shrink-0 text-amber-400 ml-0.5" />
            : <Folder className="w-3.5 h-3.5 flex-shrink-0 text-amber-400 ml-0.5" />}
          <span className="text-[13px] text-gray-300 group-hover:text-white truncate font-medium ml-1">
            {node.name}
          </span>
        </button>
        {open && (
          <div>
            {node.children.map(child => (
              <TreeItem
                key={child.path}
                node={child}
                depth={depth + 1}
                selectedFile={selectedFile}
                onFileClick={onFileClick}
                searchQuery={searchQuery}
              />
            ))}
          </div>
        )}
      </div>
    );
  }

  const isSelected = selectedFile === node.path;
  const ext = node.name.split('.').pop() || '';

  // Map extensions to colors
  const extColors: Record<string, string> = {
    py: '#ffca28', ts: '#42a5f5', tsx: '#42a5f5', js: '#f59e0b',
    jsx: '#f59e0b', rs: '#ef5350', go: '#26a69a', java: '#ef9a9a',
    c: '#90caf9', h: '#90caf9', cpp: '#7986cb', cs: '#b39ddb',
    rb: '#ef5350', php: '#9fa8da', swift: '#ffa726', kt: '#ab47bc',
    scala: '#e91e63', md: '#80cbc4', json: '#a5d6a7', yml: '#80deea',
    yaml: '#80deea', toml: '#ffcc02', sh: '#a5d6a7',
  };
  const dotColor = extColors[ext] || '#78909c';

  return (
    <button
      onClick={() => onFileClick(node.path)}
      className={`w-full flex items-center gap-2 py-[3px] px-2 rounded-lg text-[13px] transition-all group ${isSelected
        ? 'bg-purple-500/20 text-purple-200 border border-purple-500/20'
        : 'text-gray-400 hover:text-gray-200 hover:bg-purple-500/10 border border-transparent'
        }`}
      style={{ paddingLeft: `${indent + 20}px` }}
    >
      <div
        className="w-1.5 h-1.5 rounded-full flex-shrink-0"
        style={{ backgroundColor: dotColor, boxShadow: isSelected ? `0 0 6px ${dotColor}` : 'none' }}
      />
      <span className="truncate font-medium">{node.name}</span>
    </button>
  );
}

// ─── Main Component ───────────────────────────────────────────────────────────
const MIN_SIDEBAR_W = 180;
const MAX_SIDEBAR_W = 520;
const DEFAULT_SIDEBAR_W = 300;

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function getNodeDisplayName(node: any): string {
  const fallback = node?.name ?? node?.label ?? node?.uid ?? node?.node_type ?? node?.type ?? node?.id ?? 'Unknown';
  const displayName = String(fallback).trim();
  return displayName || 'Unknown';
}

function getGraphAwareNodeScale(totalNodes: number): number {
  const safeNodeCount = Math.max(totalNodes, 1);
  // High node count = smaller nodes to prevent overlap and visual clutter
  // Low node count = larger, more prominent nodes for readability
  return clamp(2.5 / (1 + Math.log10(safeNodeCount) * 0.95), 0.45, 2.5);
}

export default function CodeGraphViewer({ data: rawData, onClose }: { data: any, onClose: () => void }) {
  const { theme, setTheme } = useTheme();
  const isDark = theme !== 'light';
  const pal = isDark ? PALETTE.dark : PALETTE.light;

  const data = useMemo(() => ({
    ...rawData,
    nodes: (rawData?.nodes || []).map((node: any) => ({
      ...node,
      name: getNodeDisplayName(node),
    })),
    links: rawData?.links || [],
    files: rawData?.files || [],
  }), [rawData]);

  const fgRef = useRef<any>();
  const [dimensions, setDimensions] = useState({ width: window.innerWidth, height: window.innerHeight });
  const [hoverNode, setHoverNode] = useState<any>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [recentSearches, setRecentSearches] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem('cgc_recent_searches');
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });

  const addRecentSearch = (query: string) => {
    const trimmed = query.trim();
    if (!trimmed) return;
    setRecentSearches(prev => {
      const updated = [trimmed, ...prev.filter(q => q !== trimmed)].slice(0, 8);
      localStorage.setItem('cgc_recent_searches', JSON.stringify(updated));
      return updated;
    });
  };

  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [focusSet, setFocusSet] = useState<{ nodes: Set<number>, links: Set<any> } | null>(null);
  const [simulationReady, setSimulationReady] = useState(false);

  // AI query exploration states
  const [isAIMode, setIsAIMode] = useState(false);
  const [aiQuery, setAiQuery] = useState("");
  const [aiLoading, setAiLoading] = useState(false);
  const [aiResponse, setAiResponse] = useState<any | null>(null);
  const [aiError, setAiError] = useState<string | null>(null);

  // Publish and Export parameters
  const { owner, repo } = useParams();
  const defaultRepoName = data.metadata?.repo || (owner && repo ? `${owner}/${repo}` : "");
  const [showPublishModal, setShowPublishModal] = useState(false);
  const [showChatGPTModal, setShowChatGPTModal] = useState(false);
  const [publishRepo, setPublishRepo] = useState("");
  const [publishVersion, setPublishVersion] = useState("1.0.0");
  const [isPublishing, setIsPublishing] = useState(false);
  const [showWarningAlert, setShowWarningAlert] = useState(false);
  const [duplicateBundle, setDuplicateBundle] = useState<any | null>(null);
  const [showMobileMenu, setShowMobileMenu] = useState(false);

  // Dynamic ChatGPT Connection URL with pre-filled version-scoped query
  const metadata = data.metadata || {};
  const repoName = metadata.repo || (owner && repo ? `${owner}/${repo}` : "playground");
  const branchName = metadata.branch || "main";
  const commitSha = metadata.commit || "latest";
  const cleanCommit = commitSha.length === 40 && /^[0-9a-fA-F]+$/.test(commitSha) ? commitSha.substring(0, 7) : commitSha;

  // Standardized bundle/repository naming format we designed: owner__repo__branch__commit
  const [ownerPart, repoPart] = repoName.includes('/') ? repoName.split('/') : [owner || repoName, repo || ''];
  const cleanOwner = String(ownerPart).trim();
  const cleanRepo = String(repoPart).trim();
  const designedRepoName = cleanOwner && cleanRepo
    ? `${cleanOwner}__${cleanRepo}__${branchName}__${cleanCommit}`
    : repoName;

  const userId = getOrCreateSessionId();
  const chatgptPreFillPrompt = `Let's connect to codegraphcontext session: ${userId}`;
  const chatgptUrl = "https://chatgpt.com/g/g-6a1368599210819199a1c47d021020b6-codegraphcontext";

  const handleConnectChatGPT = () => {
    setShowChatGPTModal(true);
  };

  const handleCopyAndLaunchChatGPT = () => {
    navigator.clipboard.writeText(chatgptPreFillPrompt)
      .then(() => {
        toast.success("Prompt copied to clipboard!", {
          icon: "📋",
        });
      })
      .catch((err) => {
        console.warn("Failed to auto-copy prompt:", err);
      });
    window.open(chatgptUrl, "_blank", "noopener,noreferrer");
    setShowChatGPTModal(false);
  };

  const handleExport = async () => {
    try {
      const repoName = data.metadata?.repo || "unknown/code-graph";
      let filename = "";
      if (repoName.includes('/')) {
        const owner = repoName.split('/')[0];
        const repo = repoName.split('/')[1];
        const branch = data.metadata?.branch || "main";
        const commit = data.metadata?.commit || data.metadata?.version || "latest";
        const cleanCommit = commit.length === 40 && /^[0-9a-fA-F]+$/.test(commit) ? commit.substring(0, 7) : commit;
        filename = `${owner}__${repo}__${branch}__${cleanCommit}.cgc`;
      } else {
        filename = `${repoName}.cgc`;
      }

      const blob = await packageCgcBundle(repoName, data.nodes, data.links, data.metadata?.version || "1.0.0", data.metadata);
      downloadBlob(blob, filename);
      toast.success("CGC bundle exported successfully!");
    } catch (err: any) {
      console.error(err);
      toast.error("Failed to export bundle: " + err.message);
    }
  };

  const handleSvgExport = async () => {
    try {
      if (graphMode === 'mermaid') {
        const svgEl = document.getElementById('flowchart-svg');
        if (svgEl) {
          const svgString = `<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n` + svgEl.outerHTML;
          const blob = new Blob([svgString], { type: 'image/svg+xml' });
          downloadBlob(blob, 'flowchart-export.svg');
          toast.success("Flowchart SVG exported successfully!");
          return;
        }
      }

      await exportSvg(filteredData, nodeColors, edgeColors, isDark);
      toast.success("SVG exported successfully!");
    } catch (err: any) {
      toast.error("Failed to export SVG: " + err.message);
    }
  };

  const handleHtmlExport = async () => {
    try {
      let filename = "interactive-graph.zip";
      if (data.metadata?.repo) {
        filename = `${data.metadata.repo.replace(/\//g, '_')}_interactive.zip`;
      }

      const exportMode = graphMode === 'mermaid' ? 'mermaid' : 'classic';
      const blob = await packageInteractiveExport(
        filteredData.nodes,
        filteredData.links,
        data.metadata || {},
        nodeColors,
        edgeColors,
        exportMode
      );
      downloadBlob(blob, filename);
      toast.success("Interactive HTML exported successfully!");
    } catch (err: any) {
      toast.error("Failed to export Interactive HTML: " + err.message);
    }
  };

  const executePublishFlow = async () => {
    setIsPublishing(true);
    try {
      const blob = await packageCgcBundle(publishRepo, data.nodes, data.links, publishVersion, data.metadata);
      const result = await publishCgcBundle(blob, publishRepo, publishVersion);
      if (result.success) {
        toast.success(`Successfully published ${publishRepo} (v${publishVersion}) to the registry!`);
        setShowPublishModal(false);
      } else {
        toast.error(result.message || "Failed to publish bundle.");
      }
    } catch (err: any) {
      console.error(err);
      toast.error(err.message || "An error occurred during publishing.");
    } finally {
      setIsPublishing(false);
    }
  };

  const handlePublishSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!publishRepo || !publishRepo.includes("/")) {
      toast.error("Invalid repository name. Expected 'owner/repo' format.");
      return;
    }

    // Check if this repository and commit/branch is already pre-indexed in the manifest
    const commitSha = data.metadata?.commit || "";
    if (commitSha) {
      setIsPublishing(true);
      try {
        console.log(`[Publish] Checking if ${publishRepo} at commit ${commitSha} is already pre-indexed...`);
        const manifestRes = await fetch('/api/bundles');
        if (manifestRes.ok) {
          const manifestData = await manifestRes.json();
          const bundles = manifestData.bundles || [];

          const match = bundles.find((b: any) => {
            const sameRepo = b.repo && b.repo.toLowerCase() === publishRepo.toLowerCase();

            // The commit SHA can be stored in either b.commit or b.version (e.g. Hugging Face manifest)
            const targetCommit = (b.commit || b.version || "").toLowerCase();
            const currentCommit = commitSha.toLowerCase();

            const sameCommit = targetCommit && (
              currentCommit === targetCommit ||
              currentCommit.startsWith(targetCommit) ||
              targetCommit.startsWith(currentCommit)
            );

            return sameRepo && sameCommit;
          });

          if (match) {
            console.log("[Publish] Matching pre-indexed bundle found, showing custom alert dialog:", match);
            setDuplicateBundle(match);
            setIsPublishing(false);
            setShowWarningAlert(true);
            return;
          }
        }
      } catch (manifestErr) {
        console.warn("[Publish] Failed to fetch or check pre-indexed repos manifest:", manifestErr);
      } finally {
        setIsPublishing(false);
      }
    }

    await executePublishFlow();
  };

  // Path traversal states
  const [isPathMode, setIsPathMode] = useState(false);
  const [pathSource, setPathSource] = useState<any>(null);
  const [pathTarget, setPathTarget] = useState<any>(null);
  const [pathError, setPathError] = useState<string | null>(null);

  // Semantic Impact Analyzer states
  const [isImpactMode, setIsImpactMode] = useState(false);
  const [impactTarget, setImpactTarget] = useState<any>(null);
  const [impactResult, setImpactResult] = useState<any>(null);
  const [impactLoading, setImpactLoading] = useState(false);
  const [impactDepth, setImpactDepth] = useState(3);

  // Code viewer state
  const [codeContent, setCodeContent] = useState<string | null>(null);
  const [codeError, setCodeError] = useState<string | null>(null);
  const [codePanelWidth, setCodePanelWidth] = useState(420);
  const [codePanelTab, setCodePanelTab] = useState<'code' | 'entities' | 'architecture'>('code');
  const [highlightLine, setHighlightLine] = useState<number | null>(null);
  const [selectedNode, setSelectedNode] = useState<any | null>(null);
  const [nodeSummary, setNodeSummary] = useState<NodeSummary | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMConfig>(loadLLMConfig());
  const [showLlmSettings, setShowLlmSettings] = useState<boolean>(false);
  const llmProvider = llmConfig.provider === 'none' ? undefined : LLM_PROVIDERS[llmConfig.provider];
  // Keep the settings open while editing; a completed field would otherwise hide them unsaved.
  const editLlmConfig = (config: LLMConfig) => {
    setShowLlmSettings(true);
    setLlmConfig(config);
  };
  const isCodeResizing = useRef(false);
  const codeResizeStartX = useRef(0);
  const codeResizeStartW = useRef(420);
  const codeBodyRef = useRef<HTMLDivElement>(null);

  // Legend collapsible state
  const [legendCollapsed, setLegendCollapsed] = useState(() => window.innerWidth < 1024);

  const fileContents: Record<string, string> = data.fileContents || {};

  // LEGEND & CONFIG STATE
  const [nodeColors, setNodeColors] = useState(DEFAULT_NODE_COLORS);
  const [edgeColors, setEdgeColors] = useState(DEFAULT_EDGE_COLORS);
  const [visibleNodeTypes, setVisibleNodeTypes] = useState<Set<string>>(() => {
    const all = new Set(Object.keys(DEFAULT_NODE_COLORS));
    all.delete('Variable');
    all.delete('Parameter');
    return all;
  });
  const [showConfig, setShowConfig] = useState(false);
  const [lineWidth, setLineWidth] = useState(0.24);
  const [nodeSize, setNodeSize] = useState(3.0);
  const [graphMode, setGraphMode] = useState<VisualizationMode>('classic');
  const [showModeMenu, setShowModeMenu] = useState(false);
  const modeMenuRef = useRef<HTMLDivElement>(null);
  const [showExportMenu, setShowExportMenu] = useState(false);
  const exportMenuRef = useRef<HTMLDivElement>(null);

  // Sidebar resize / collapse
  const [sidebarWidth, setSidebarWidth] = useState(DEFAULT_SIDEBAR_W);
  const [collapsed, setCollapsed] = useState(window.innerWidth < 768);
  const isResizing = useRef(false);
  const resizeStartX = useRef(0);
  const resizeStartW = useRef(DEFAULT_SIDEBAR_W);

  useEffect(() => {
    const handleResize = () => {
      const w = window.innerWidth;
      setDimensions({
        width: w,
        height: window.innerHeight
      });
      if (w < 1024) {
        setLegendCollapsed(true);
      }
      if (w < 768) {
        setCollapsed(true);
      }
    };
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (modeMenuRef.current && !modeMenuRef.current.contains(e.target as Node)) {
        setShowModeMenu(false);
      }
      if (exportMenuRef.current && !exportMenuRef.current.contains(e.target as Node)) {
        setShowExportMenu(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  /* ── Drag-to-resize ── */
  const onDragStart = (e: React.MouseEvent) => {
    e.preventDefault();
    isResizing.current = true;
    resizeStartX.current = e.clientX;
    resizeStartW.current = sidebarWidth;

    const onMove = (ev: MouseEvent) => {
      if (!isResizing.current) return;
      const delta = ev.clientX - resizeStartX.current;
      const newW = Math.min(MAX_SIDEBAR_W, Math.max(MIN_SIDEBAR_W, resizeStartW.current + delta));
      setSidebarWidth(newW);
    };
    const onUp = () => {
      isResizing.current = false;
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const getRGBA = (hex: string, alpha: number) => {
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  };

  const filteredData = useMemo(() => {
    const visibleNodes = data.nodes.filter((n: any) => visibleNodeTypes.has(n.type));
    const nodeIds = new Set(visibleNodes.map((n: any) => n.id));
    const visibleLinks = data.links.filter((l: any) =>
      nodeIds.has(typeof l.source === 'object' ? l.source.id : l.source) &&
      nodeIds.has(typeof l.target === 'object' ? l.target.id : l.target)
    );
    return { nodes: visibleNodes, links: visibleLinks };
  }, [data, visibleNodeTypes]);

  const graphAwareNodeScale = useMemo(
    () => getGraphAwareNodeScale(filteredData.nodes.length),
    [filteredData.nodes.length]
  );

  const { degreeMap, maxDegree } = useMemo(() => {
    const dm = new Map<number, number>();
    for (const link of filteredData.links) {
      const sId = typeof link.source === 'object' ? link.source.id : link.source;
      const tId = typeof link.target === 'object' ? link.target.id : link.target;
      dm.set(sId, (dm.get(sId) || 0) + 1);
      dm.set(tId, (dm.get(tId) || 0) + 1);
    }
    let max = 0;
    for (const v of dm.values()) { if (v > max) max = v; }
    return { degreeMap: dm, maxDegree: max };
  }, [filteredData]);

  useEffect(() => {
    setSimulationReady(false);
  }, [filteredData]);

  const nodeCanvasObject = useCallback((node: any, ctx: any, globalScale: number) => {
    if (!visibleNodeTypes.has(node.type)) return;
    if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return;

    const isHovered = hoverNode && node.id === hoverNode.id;
    const isFocused = focusSet ? focusSet.nodes.has(node.id) : true;
    let baseColor = nodeColors[node.type] || nodeColors.Other;
    if (isImpactMode && impactResult) {
      if (node.id === impactTarget?.id) {
        baseColor = '#ef4444'; // Target is Crimson Red
      } else {
        const affected = impactResult.affected_nodes?.find((n: any) => n.uid === node.id);
        if (affected) {
          baseColor = affected.depth === 1 ? '#f97316' : '#eab308'; // Orange for direct, Yellow for indirect
        }
      }
    }
    const radius = node.val * 0.8 * nodeSize * graphAwareNodeScale;
    const opacity = isFocused ? (isHovered ? 1 : 0.9) : 0.05;
    const isMassive = filteredData.nodes.length > 3000;

    if (!Number.isFinite(radius)) return;

    if (isMassive && !isFocused && !isHovered) {
      ctx.fillStyle = getRGBA(baseColor, opacity);
      ctx.fillRect(node.x - radius, node.y - radius, radius * 2, radius * 2);
      return;
    }

    switch (graphMode) {
      case 'icon': {
        if (isHovered || (selectedFile && node.file === selectedFile && node.type === 'File')) {
          ctx.beginPath();
          ctx.arc(node.x, node.y, radius * (isHovered ? 2.5 : 2.0), 0, 2 * Math.PI, false);
          ctx.fillStyle = getRGBA(baseColor, isHovered ? (isFocused ? 0.3 : 0.1) : 0.1);
          ctx.fill();
        }
        ctx.save();
        const emojiSize = Math.max(14 / globalScale, (node.val || 1) * 2);
        ctx.font = `${emojiSize}px serif`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.globalAlpha = isFocused ? 1.0 : 0.3;
        ctx.fillText(EMOJI_MAP[node.type] || '❓', node.x, node.y);
        ctx.restore();
        break;
      }

      case 'neon': {
        if (isHovered || (selectedFile && node.file === selectedFile && node.type === 'File')) {
          ctx.beginPath();
          ctx.arc(node.x, node.y, radius * 3, 0, 2 * Math.PI, false);
          ctx.fillStyle = getRGBA(baseColor, 0.06);
          ctx.fill();
        }
        ctx.save();
        ctx.shadowColor = baseColor;
        ctx.shadowBlur = isFocused ? 20 : 3;
        ctx.beginPath();
        ctx.arc(node.x, node.y, radius, 0, 2 * Math.PI, false);
        ctx.fillStyle = isFocused ? baseColor : getRGBA(baseColor, opacity);
        ctx.fill();
        ctx.shadowBlur = isFocused ? 10 : 0;
        ctx.beginPath();
        ctx.arc(node.x, node.y, radius * 0.4, 0, 2 * Math.PI, false);
        ctx.fillStyle = isFocused ? (isDark ? 'rgba(255,255,255,0.9)' : 'rgba(0,0,0,0.5)') : getRGBA(isDark ? '#ffffff' : '#000000', opacity * 0.5);
        ctx.fill();
        ctx.restore();
        break;
      }

      case 'galaxy': {
        const degree = degreeMap.get(node.id) || 0;
        const ringCount = clamp(degree, 1, 5);

        if (isFocused) {
          const haloRadius = radius * 4;
          const grad = ctx.createRadialGradient(node.x, node.y, 0, node.x, node.y, haloRadius);
          grad.addColorStop(0, getRGBA(baseColor, isHovered ? 0.4 : 0.25));
          grad.addColorStop(0.4, getRGBA(baseColor, 0.08));
          grad.addColorStop(1, getRGBA(baseColor, 0));
          ctx.beginPath();
          ctx.arc(node.x, node.y, haloRadius, 0, 2 * Math.PI, false);
          ctx.fillStyle = grad;
          ctx.fill();

          for (let i = 0; i < ringCount; i++) {
            const ringR = radius * (1 + (i + 1) * 0.8);
            const ringAlpha = 0.35 - i * 0.06;
            ctx.beginPath();
            ctx.arc(node.x, node.y, ringR, 0, 2 * Math.PI, false);
            ctx.strokeStyle = getRGBA(baseColor, Math.max(ringAlpha, 0.05));
            ctx.lineWidth = isHovered ? 0.8 : 0.5;
            ctx.stroke();
          }
        } else {
          ctx.beginPath();
          ctx.arc(node.x, node.y, radius * 2, 0, 2 * Math.PI, false);
          ctx.fillStyle = getRGBA(baseColor, 0.02);
          ctx.fill();
        }

        ctx.beginPath();
        ctx.arc(node.x, node.y, isFocused ? radius * 0.5 : radius * 0.3, 0, 2 * Math.PI, false);
        ctx.fillStyle = isFocused ? (isDark ? '#ffffff' : '#1a1a1a') : getRGBA(isDark ? '#ffffff' : '#000000', opacity * 0.5);
        ctx.fill();
        break;
      }

      default: {
        const degree = degreeMap.get(node.id) || 0;
        const baseSize = Math.max(3, Math.min(2 + Math.sqrt(degree) * 1.5, 15)) * nodeSize * graphAwareNodeScale;

        // Glow for selected/highlighted
        if (isHovered || (selectedFile && node.file === selectedFile && node.type === 'File')) {
          const glowGradient = ctx.createRadialGradient(node.x, node.y, 0, node.x, node.y, baseSize * 4);
          glowGradient.addColorStop(0, getRGBA(baseColor, 0.4));
          glowGradient.addColorStop(1, 'transparent');
          ctx.beginPath();
          ctx.arc(node.x, node.y, baseSize * 4, 0, 2 * Math.PI, false);
          ctx.fillStyle = glowGradient;
          ctx.fill();
        } else if (isFocused && !isMassive) {
          const glowGradient = ctx.createRadialGradient(node.x, node.y, 0, node.x, node.y, baseSize * 2.5);
          glowGradient.addColorStop(0, getRGBA(baseColor, 0.15));
          glowGradient.addColorStop(1, 'transparent');
          ctx.beginPath();
          ctx.arc(node.x, node.y, baseSize * 2.5, 0, 2 * Math.PI, false);
          ctx.fillStyle = glowGradient;
          ctx.fill();
        }

        // Main circle
        ctx.beginPath();
        ctx.arc(node.x, node.y, baseSize, 0, 2 * Math.PI, false);
        ctx.fillStyle = isFocused ? getRGBA(baseColor, 0.8) : getRGBA(baseColor, 0.15);
        ctx.fill();

        // Border
        if (isHovered || (selectedFile && node.file === selectedFile && node.type === 'File')) {
          ctx.strokeStyle = '#ffffff';
          ctx.lineWidth = 2.5 / globalScale;
          ctx.stroke();
        } else if (isFocused) {
          ctx.strokeStyle = baseColor;
          ctx.lineWidth = 1.5 / globalScale;
          ctx.stroke();
        }
        break;
      }
    }

    const showLabel = isHovered || (isFocused && globalScale > (isMassive ? 5.0 : 2.0));

    if (showLabel) {
      const fontSize = Math.max(2, Math.round((isHovered ? 14 : 10) / globalScale));
      const labelY = graphMode === 'icon'
        ? node.y + Math.max(14 / globalScale, (node.val || 1) * 2) / 2 + fontSize / 2 + 2
        : node.y + radius + fontSize / 2 + 4;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = isFocused ? pal.nodeLabel : pal.nodeLabelDim;
      ctx.font = `${isHovered ? 'bold' : 'normal'} ${fontSize}px Inter, sans-serif`;
      if (isFocused && !isMassive) { ctx.shadowColor = isDark ? 'black' : 'white'; ctx.shadowBlur = 4; }
      ctx.fillText(node.name || 'Unknown', node.x, labelY);
      if (isFocused && !isMassive) ctx.shadowBlur = 0;
    }
  }, [filteredData.nodes.length, focusSet, graphAwareNodeScale, hoverNode, nodeColors, nodeSize, selectedFile, visibleNodeTypes, graphMode, degreeMap, pal, isDark, isImpactMode, impactResult, impactTarget]);

  const cityNodeThreeObject = useCallback((node: any) => {
    if (!visibleNodeTypes.has(node.type)) return new THREE.Object3D();
    // Directories and Repository are represented by platforms, not buildings
    if (node.type === 'Directory' || node.type === 'Repository') return new THREE.Object3D();

    let color = nodeColors[node.type] || nodeColors.Other;
    if (isImpactMode && impactResult) {
      if (node.id === impactTarget?.id) {
        color = '#ef4444';
      } else {
        const affected = impactResult.affected_nodes?.find((n: any) => n.uid === node.id);
        if (affected) {
          color = affected.depth === 1 ? '#f97316' : '#eab308';
        }
      }
    }
    const degree = degreeMap.get(node.id) || 0;
    const baseH = CITY_HEIGHTS[node.type] || 4;
    const bHeight = Math.max(1.5, (baseH + degree * 0.5) * nodeSize * 0.5);
    const bWidth = Math.max(1.8, 2.2 + (node.val || 2) * 0.15);
    const pTop = node.__platformTop || 0;

    // Main building body
    const geo = new THREE.BoxGeometry(bWidth, bHeight, bWidth);
    const mat = new THREE.MeshPhongMaterial({
      color: new THREE.Color(color),
      shininess: 40,
      specular: new THREE.Color(0x222222),
    });
    const building = new THREE.Mesh(geo, mat);
    building.position.y = pTop + bHeight / 2;

    // Wireframe edge overlay
    const edgeGeo = new THREE.EdgesGeometry(geo);
    const edgeMat = new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.08 });
    const wireframe = new THREE.LineSegments(edgeGeo, edgeMat);
    wireframe.position.y = pTop + bHeight / 2;

    // Glowing rooftop cap
    const roofGeo = new THREE.BoxGeometry(bWidth + 0.2, 0.2, bWidth + 0.2);
    const roofMat = new THREE.MeshPhongMaterial({
      color: new THREE.Color(color),
      emissive: new THREE.Color(color),
      emissiveIntensity: 0.6,
    });
    const roof = new THREE.Mesh(roofGeo, roofMat);
    roof.position.y = pTop + bHeight;

    const group = new THREE.Group();
    group.add(building);
    group.add(wireframe);
    group.add(roof);
    return group;
  }, [nodeColors, nodeSize, degreeMap, visibleNodeTypes, isImpactMode, impactResult, impactTarget]);

  const graph3dNodeThreeObject = useCallback((node: any) => {
    if (!visibleNodeTypes.has(node.type)) return new THREE.Object3D();

    let color = nodeColors[node.type] || nodeColors.Other;
    if (isImpactMode && impactResult) {
      if (node.id === impactTarget?.id) {
        color = '#ef4444';
      } else {
        const affected = impactResult.affected_nodes?.find((n: any) => n.uid === node.id);
        if (affected) {
          color = affected.depth === 1 ? '#f97316' : '#eab308';
        }
      }
    }
    const degree = degreeMap.get(node.id) || 0;
    const radius = Math.max(1.5, (node.val || 2) * 0.6 * nodeSize + degree * 0.15);

    const sphereGeo = new THREE.SphereGeometry(radius, 16, 12);
    const sphereMat = new THREE.MeshPhongMaterial({
      color: new THREE.Color(color),
      emissive: new THREE.Color(color),
      emissiveIntensity: 0.35,
      transparent: true,
      opacity: 0.92,
      shininess: 80,
    });
    const sphere = new THREE.Mesh(sphereGeo, sphereMat);

    const glowGeo = new THREE.SphereGeometry(radius * 1.4, 16, 12);
    const glowMat = new THREE.MeshBasicMaterial({
      color: new THREE.Color(color),
      transparent: true,
      opacity: 0.08,
      side: THREE.BackSide,
    });
    const glow = new THREE.Mesh(glowGeo, glowMat);

    const group = new THREE.Group();
    group.add(sphere);
    group.add(glow);

    return group;
  }, [nodeColors, nodeSize, degreeMap, visibleNodeTypes, isImpactMode, impactResult, impactTarget]);

  const graph3dLinkColor = useCallback((link: any) => {
    const baseColor = edgeColors[link.type] || '#ffffff';
    return baseColor;
  }, [edgeColors]);

  // Arc data stored during city3dData computation, drawn in city3dSetup
  const cityArcsRef = useRef<{ sx: number; sz: number; sy: number; tx: number; tz: number; ty: number; color: string }[]>([]);

  const cityPlatformsRef = useRef<CityPlatform[]>([]);
  const cityGridSizeRef = useRef(100);
  const city3dSetup = useRef(false);

  useEffect(() => {
    if (graphMode !== 'city3d') {
      city3dSetup.current = false;
      return;
    }
    const timer = setTimeout(() => {
      const fg = fgRef.current;
      if (!fg?.scene || city3dSetup.current) return;
      const scene = fg.scene();

      // Remove old city objects on re-render
      const toRemove = scene.children.filter((c: any) => c.name?.startsWith('city_'));
      toRemove.forEach((c: any) => scene.remove(c));

      const gs = cityGridSizeRef.current;

      // Grid floor
      const gridC1 = isDark ? 0x334455 : 0xbbbbcc;
      const gridC2 = isDark ? 0x1a1a2e : 0xddddee;
      const grid = new THREE.GridHelper(gs * 3, 60, gridC1, gridC2);
      grid.name = 'city_grid';
      grid.position.y = -0.5;
      scene.add(grid);

      // Main repo island
      const repoGeo = new THREE.BoxGeometry(gs + 8, 1.0, gs + 8);
      const repoMat = new THREE.MeshPhongMaterial({
        color: isDark ? 0x1a3a1a : 0x98d498,
        transparent: true, opacity: 0.7, shininess: 30,
      });
      const repoMesh = new THREE.Mesh(repoGeo, repoMat);
      repoMesh.name = 'city_repo';
      repoMesh.position.set(0, -0.5, 0);
      scene.add(repoMesh);

      // Repo island border
      const repoEdges = new THREE.EdgesGeometry(repoGeo);
      const repoLine = new THREE.LineSegments(repoEdges, new THREE.LineBasicMaterial({
        color: isDark ? 0x44aa44 : 0x2e7d32, transparent: true, opacity: 0.5,
      }));
      repoLine.name = 'city_repo_edge';
      repoLine.position.copy(repoMesh.position);
      scene.add(repoLine);

      // Folder island platforms
      const PLAT_COLORS_DARK = [0x2d5a27, 0x357a2e, 0x3d8a35, 0x45a03c, 0x4db543];
      const PLAT_COLORS_LIGHT = [0x66bb6a, 0x81c784, 0xa5d6a7, 0xc8e6c9, 0xe8f5e9];
      const platColors = isDark ? PLAT_COLORS_DARK : PLAT_COLORS_LIGHT;

      for (const plat of cityPlatformsRef.current) {
        const pH = 0.6;
        const baseY = plat.depth * PLATFORM_LAYER_H;
        const cx = plat.x + plat.w / 2;
        const cz = plat.z + plat.h / 2;
        const color = platColors[Math.min(plat.depth, platColors.length - 1)];

        const geo = new THREE.BoxGeometry(plat.w, pH, plat.h);
        const mat = new THREE.MeshPhongMaterial({
          color, transparent: true, opacity: 0.75, shininess: 20,
        });
        const mesh = new THREE.Mesh(geo, mat);
        mesh.name = `city_plat_${plat.path}`;
        mesh.position.set(cx, baseY + pH / 2, cz);
        scene.add(mesh);

        // Platform border
        const edgeGeo = new THREE.EdgesGeometry(geo);
        const edgeMat = new THREE.LineBasicMaterial({
          color: isDark ? 0x66cc66 : 0x388e3c, transparent: true, opacity: 0.4,
        });
        const edgeLine = new THREE.LineSegments(edgeGeo, edgeMat);
        edgeLine.name = `city_plat_edge_${plat.path}`;
        edgeLine.position.copy(mesh.position);
        scene.add(edgeLine);
      }

      // Draw arc edges directly in the scene
      for (const arc of cityArcsRef.current) {
        const dx = arc.tx - arc.sx;
        const dz = arc.tz - arc.sz;
        const dist = Math.sqrt(dx * dx + dz * dz);
        if (dist < 0.1) continue;
        const peakY = Math.max(arc.sy, arc.ty) + Math.min(35, Math.max(4, dist * 0.3));

        const pts = new Float32Array(CITY_ARC_SEGMENTS * 3);
        for (let i = 0; i < CITY_ARC_SEGMENTS; i++) {
          const t = i / (CITY_ARC_SEGMENTS - 1);
          pts[i * 3] = arc.sx + dx * t;
          pts[i * 3 + 2] = arc.sz + dz * t;
          // Quadratic bezier Y: start rooftop → peak → end rooftop
          pts[i * 3 + 1] = (1 - t) * (1 - t) * arc.sy + 2 * (1 - t) * t * peakY + t * t * arc.ty;
        }
        const geo = new THREE.BufferGeometry();
        geo.setAttribute('position', new THREE.BufferAttribute(pts, 3));
        const mat = new THREE.LineBasicMaterial({ color: arc.color, transparent: true, opacity: 0.3 });
        const line = new THREE.Line(geo, mat);
        line.name = 'city_arc';
        scene.add(line);
      }

      // Lights for Phong materials
      const existingLights = scene.children.filter((c: any) => c.isLight);
      if (existingLights.length < 3) {
        const ambient = new THREE.AmbientLight(0xffffff, 0.6);
        ambient.name = 'city_ambient';
        scene.add(ambient);
        const dir = new THREE.DirectionalLight(0xffffff, 0.8);
        dir.name = 'city_dir';
        dir.position.set(gs, gs, gs);
        scene.add(dir);
        const dir2 = new THREE.DirectionalLight(0x8888ff, 0.3);
        dir2.name = 'city_dir2';
        dir2.position.set(-gs, gs * 0.5, -gs);
        scene.add(dir2);
      }

      // Position camera for a good initial isometric-ish view of the city
      const cam = fg.camera();
      if (cam) {
        cam.position.set(gs * 0.45, gs * 0.4, gs * 0.55);
        cam.lookAt(0, 5, 0);
      }

      city3dSetup.current = true;
    }, 400);
    return () => clearTimeout(timer);
  }, [graphMode, isDark]);

  const handleZoom = (inOut: number) => {
    if (graphMode === 'city3d' || graphMode === 'graph3d') return;
    fgRef.current?.zoom(fgRef.current.zoom() * inOut, 400);
  };

  const toggleNodeType = (type: string) => {
    const next = new Set(visibleNodeTypes);
    if (next.has(type)) next.delete(type);
    else next.add(type);
    setVisibleNodeTypes(next);
  };

  const fileTree = useMemo(() => buildTree(data.files || []), [data.files]);

  const city3dData = useMemo(() => {
    if (graphMode !== 'city3d') return filteredData;

    const nodesByFile = new Map<string, any[]>();
    for (const node of filteredData.nodes) {
      const fp = node.file || '__unattached__';
      if (!nodesByFile.has(fp)) nodesByFile.set(fp, []);
      nodesByFile.get(fp)!.push(node);
    }

    const positions = new Map<number, { x: number; z: number; platformTop: number }>();
    const platforms: CityPlatform[] = [];
    const gridSize = Math.max(80, Math.sqrt(filteredData.nodes.length) * 7);
    const rootRect = { x: -gridSize / 2, z: -gridSize / 2, w: gridSize, h: gridSize };
    layoutCityIslands(fileTree, rootRect, nodesByFile, positions, platforms, 0);

    cityPlatformsRef.current = platforms;
    cityGridSizeRef.current = gridSize;
    city3dSetup.current = false; // force scene rebuild

    // Track which nodes are inside the city (placed by layout)
    const cityNodeIds = new Set(positions.keys());

    // Orphan nodes placed off-screen below the grid (hidden)
    const orphans = filteredData.nodes.filter((n: any) => !positions.has(n.id));
    orphans.forEach((node: any) => {
      positions.set(node.id, { x: 0, z: 0, platformTop: -100 });
    });

    // Build node lookup for building top Y computation
    const nodeMap = new Map<number, any>();
    const fixedNodes = filteredData.nodes.map((node: any) => {
      const pos = positions.get(node.id);
      const fixed = pos
        ? { ...node, fx: pos.x, fy: pos.platformTop === -100 ? -100 : 0, fz: pos.z, __platformTop: pos.platformTop }
        : { ...node, fx: 0, fy: -100, fz: 0, __platformTop: 0 };
      nodeMap.set(fixed.id, fixed);
      return fixed;
    });

    // Compute building rooftop Y for a node
    const roofY = (n: any) => {
      if (!n || n.type === 'Directory' || n.type === 'Repository') return 0;
      const deg = degreeMap.get(n.id) || 0;
      const baseH = CITY_HEIGHTS[n.type] || 4;
      const bH = Math.max(1.5, (baseH + deg * 0.5) * nodeSize * 0.5);
      return (n.__platformTop || 0) + bH;
    };

    // Precompute arcs for scene rendering (bypass library link handling)
    const arcs: typeof cityArcsRef.current = [];
    for (const l of filteredData.links) {
      const t = (l.type || '').toUpperCase();
      if (t === 'CONTAINS') continue;
      const sId = typeof l.source === 'object' ? l.source.id : l.source;
      const tId = typeof l.target === 'object' ? l.target.id : l.target;
      if (!cityNodeIds.has(sId) || !cityNodeIds.has(tId)) continue;
      const sn = nodeMap.get(sId);
      const tn = nodeMap.get(tId);
      if (!sn || !tn) continue;
      const color = edgeColors[t] || (isDark ? '#88ff88' : '#388e3c');
      arcs.push({ sx: sn.fx, sz: sn.fz, sy: roofY(sn), tx: tn.fx, tz: tn.fz, ty: roofY(tn), color });
    }
    cityArcsRef.current = arcs;

    // Pass empty links to ForceGraph3D — we draw arcs ourselves
    return { nodes: fixedNodes, links: [] as any[] };
  }, [graphMode, filteredData, fileTree, degreeMap, nodeSize, edgeColors, isDark]);

  const loadFileCode = useCallback((path: string) => {
    const content = fileContents[path];
    if (content != null) {
      setCodeContent(content);
      setCodeError(null);
      setCodePanelTab('code');
    } else {
      setCodeContent(null);
      setCodeError('Source not available');
      setCodePanelTab('entities');
    }
  }, [fileContents]);

  const onFileClick = (path: string | null, targetLine?: number) => {
    if (!path) {
      setSelectedFile(null);
      setFocusSet(null);
      setCodeContent(null);
      setCodeError(null);
      setHighlightLine(null);
      return;
    }

    setHighlightLine(targetLine || null);

    // Clear selectedNode if we manually clicked a file from tree
    if (!targetLine) {
      setSelectedNode(null);
    }

    if (path !== selectedFile) {
      setSelectedFile(path);
      loadFileCode(path);
    } else if (targetLine) {
      setCodePanelTab('code');
      setTimeout(() => {
        const el = codeBodyRef.current?.querySelector(`[data-line="${targetLine}"]`);
        el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }, 100);
    }

    const fileNode = data.nodes.find((n: any) => n.file === path && n.type === 'File');
    if (fileNode) {
      if (fgRef.current) {
        fgRef.current.centerAt(fileNode.x, fileNode.y, 800);
        fgRef.current.zoom(2.5, 800);
      }

      const nodesInFocus = new Set<number>();
      const linksInFocus = new Set<any>();
      nodesInFocus.add(fileNode.id);

      data.links.forEach((l: any) => {
        const sId = typeof l.source === 'object' ? l.source.id : l.source;
        const tId = typeof l.target === 'object' ? l.target.id : l.target;
        if (sId === fileNode.id || tId === fileNode.id) {
          nodesInFocus.add(sId);
          nodesInFocus.add(tId);
          linksInFocus.add(l);
        }
      });

      setFocusSet({ nodes: nodesInFocus, links: linksInFocus });
    }
  };

  const onGraphNodeClick = (node: any) => {
    if (isImpactMode) {
      setImpactTarget(node);
      setImpactResult(null);
      setFocusSet(null);
      return;
    }
    if (isPathMode) {
      if (!pathSource) {
        setPathSource(node);
      } else if (!pathTarget) {
        setPathTarget(node);
      } else {
        setPathSource(node);
        setPathTarget(null);
        setPathError(null);
      }
      return;
    }

    setSelectedNode(node);
    if (node.type !== 'File' && node.type !== 'Directory') {
      setCodePanelTab('architecture');
    }

    const filePath = node.file || node.properties?.path || node.properties?.file;
    if (!filePath) return;
    const lineNum = node.line_number ?? node.properties?.line_number;

    // Pass lineNum to preserve selectedNode
    onFileClick(filePath, lineNum ? Number(lineNum) : -1);
  };

  useEffect(() => {
    if (selectedNode) {
      setNodeSummary(generateNodeSummary(selectedNode, data.nodes, data.links));
    } else {
      setNodeSummary(null);
    }
  }, [selectedNode, data.links]);

  useEffect(() => {
    if (highlightLine && codeContent && codePanelTab === 'code') {
      setTimeout(() => {
        const el = codeBodyRef.current?.querySelector(`[data-line="${highlightLine}"]`);
        el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }, 150);
    }
  }, [highlightLine, codeContent, codePanelTab]);

  const fileEntities = useMemo(() => {
    if (!selectedFile) return [];
    return data.nodes.filter((n: any) => n.file === selectedFile && n.type !== 'File');
  }, [data.nodes, selectedFile]);

  const onCodeDragStart = (e: React.MouseEvent) => {
    e.preventDefault();
    isCodeResizing.current = true;
    codeResizeStartX.current = e.clientX;
    codeResizeStartW.current = codePanelWidth;
    const onMove = (ev: MouseEvent) => {
      if (!isCodeResizing.current) return;
      const delta = codeResizeStartX.current - ev.clientX;
      setCodePanelWidth(Math.min(800, Math.max(280, codeResizeStartW.current + delta)));
    };
    const onUp = () => {
      isCodeResizing.current = false;
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const calculatePath = useCallback(() => {
    if (!pathSource || !pathTarget) return;

    const sId = pathSource.id;
    const tId = pathTarget.id;

    const adj = new Map<any, Set<any>>();
    const edgeMap = new Map<string, any>();

    for (const link of filteredData.links) {
      const u = typeof link.source === 'object' ? link.source.id : link.source;
      const v = typeof link.target === 'object' ? link.target.id : link.target;
      if (!adj.has(u)) adj.set(u, new Set());
      if (!adj.has(v)) adj.set(v, new Set());
      adj.get(u)!.add(v);
      adj.get(v)!.add(u);

      edgeMap.set(`${u}-${v}`, link);
      edgeMap.set(`${v}-${u}`, link);
    }

    const queue: any[] = [sId];
    const visited = new Set<any>();
    visited.add(sId);
    const parent = new Map<any, any>();

    let found = false;

    while (queue.length > 0) {
      const curr = queue.shift()!;
      if (curr === tId) {
        found = true;
        break;
      }
      const neighbors = adj.get(curr) || new Set();
      for (const nxt of neighbors) {
        if (!visited.has(nxt)) {
          visited.add(nxt);
          parent.set(nxt, curr);
          queue.push(nxt);
        }
      }
    }

    if (!found) {
      setPathError("No path found between these nodes.");
      setFocusSet(null);
      return;
    }

    setPathError(null);
    const pathNodes = new Set<number>();
    const pathLinks = new Set<any>();

    let curr = tId;
    pathNodes.add(curr);
    while (curr !== sId) {
      const p = parent.get(curr);
      pathNodes.add(p);
      const link = edgeMap.get(`${p}-${curr}`);
      if (link) pathLinks.add(link);
      curr = p;
    }

    setFocusSet({ nodes: pathNodes, links: pathLinks });

    // Add extra polish: animate camera to show the path starting from the source node
    if (fgRef.current && typeof pathSource.x === 'number') {
      if (graphMode !== 'city3d' && graphMode !== 'graph3d') {
        // Move camera to source node
        fgRef.current.centerAt(pathSource.x, pathSource.y, 800);
        fgRef.current.zoom(2.0, 800);
      }
    }
  }, [pathSource, pathTarget, filteredData, graphMode]);

  const runImpactAnalysis = useCallback(async () => {
    if (!impactTarget) return;
    setImpactLoading(true);

    try {
      const response = await fetch('/api/tools/call', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          name: 'analyze_impact',
          arguments: {
            target: impactTarget.name,
            target_type: impactTarget.type.toLowerCase(),
            depth: impactDepth
          }
        })
      });

      if (response.ok) {
        const payload = await response.json();
        if (payload.status === 'ok' && payload.data && !payload.data.error) {
          const results = payload.data.results;
          setImpactResult(results);

          const pathNodes = new Set<any>();
          pathNodes.add(impactTarget.id);
          results.affected_nodes.forEach((n: any) => {
            pathNodes.add(n.uid);
          });

          const pathLinks = new Set<any>();
          for (const link of filteredData.links) {
            const u = typeof link.source === 'object' ? link.source.id : link.source;
            const v = typeof link.target === 'object' ? link.target.id : link.target;
            if (pathNodes.has(u) && pathNodes.has(v)) {
              pathLinks.add(link);
            }
          }

          setFocusSet({ nodes: pathNodes, links: pathLinks });

          if (fgRef.current && typeof impactTarget.x === 'number') {
            if (graphMode !== 'city3d' && graphMode !== 'graph3d') {
              fgRef.current.centerAt(impactTarget.x, impactTarget.y, 800);
              fgRef.current.zoom(2.0, 800);
            }
          }

          setImpactLoading(false);
          return;
        }
      }
    } catch (err) {
      console.warn("Backend impact analysis API failed, falling back to local analysis:", err);
    }

    // Local client-side fallback
    await new Promise(resolve => setTimeout(resolve, 300));
    
    const targetId = impactTarget.id;
    const adjBack = new Map<any, Set<{ source: any, type: string, line: number }>>();
    for (const link of filteredData.links) {
      const u = typeof link.source === 'object' ? link.source.id : link.source;
      const v = typeof link.target === 'object' ? link.target.id : link.target;
      if (!adjBack.has(v)) adjBack.set(v, new Set());
      adjBack.get(v)!.add({ source: u, type: link.type, line: link.line_number || 0 });
    }

    const affectedNodesMap = new Map<any, { depth: number, node: any }>();
    const propagationPaths: any[] = [];
    const explanations: any[] = [];

    const queue: { id: any, depth: number, pathNodes: any[], pathRels: any[] }[] = [{
      id: targetId,
      depth: 0,
      pathNodes: [impactTarget],
      pathRels: []
    }];

    const visited = new Set<any>();
    visited.add(targetId);

    while (queue.length > 0) {
      const { id, depth: currDepth, pathNodes, pathRels } = queue.shift()!;
      if (currDepth >= impactDepth) continue;

      const incoming = adjBack.get(id) || new Set();
      for (const edge of incoming) {
        if (!visited.has(edge.source)) {
          visited.add(edge.source);
          const sourceNode = filteredData.nodes.find((n: any) => n.id === edge.source);
          if (sourceNode) {
            const nextDepth = currDepth + 1;
            affectedNodesMap.set(edge.source, { depth: nextDepth, node: sourceNode });

            const newPathNodes = [sourceNode, ...pathNodes];
            const newPathRels = [{ type: edge.type, line_number: edge.line }, ...pathRels];

            queue.push({
              id: edge.source,
              depth: nextDepth,
              pathNodes: newPathNodes,
              pathRels: newPathRels
            });

            propagationPaths.push({
              nodes: newPathNodes,
              relationships: newPathRels
            });

            const lineStr = edge.line > 0 ? ` at line ${edge.line}` : "";
            let explanationText = "";
            let testSuggestion = "";

            if (edge.type === "CALLS") {
              explanationText = `'${sourceNode.name}' (${sourceNode.type}) calls '${id === targetId ? impactTarget.name : (filteredData.nodes.find((n: any) => n.id === id)?.name || id)}' (${sourceNode.type})${lineStr}.`;
              testSuggestion = `Recommended: Run unit and integration tests for function/class '${sourceNode.name}' to verify call contract validity.`;
            } else if (edge.type === "INHERITS" || edge.type === "IMPLEMENTS") {
              explanationText = `'${sourceNode.name}' (${sourceNode.type}) inherits from or implements '${id === targetId ? impactTarget.name : (filteredData.nodes.find((n: any) => n.id === id)?.name || id)}'.`;
              testSuggestion = `Recommended: Verify subclass implementation '${sourceNode.name}' builds and maintains polymorphism correctness.`;
            } else if (edge.type === "IMPORTS") {
              explanationText = `File '${sourceNode.name}' (${sourceNode.type}) imports module/symbol '${id === targetId ? impactTarget.name : (filteredData.nodes.find((n: any) => n.id === id)?.name || id)}'${lineStr}.`;
              testSuggestion = `Recommended: Perform namespace integration testing for '${sourceNode.name}'.`;
            } else {
              explanationText = `'${sourceNode.name}' depends on '${id === targetId ? impactTarget.name : (filteredData.nodes.find((n: any) => n.id === id)?.name || id)}' via ${edge.type} relationship.`;
              testSuggestion = `Recommended: Test dependent component '${sourceNode.name}'.`;
            }

            explanations.push({
              node_uid: sourceNode.id,
              node_name: sourceNode.name,
              node_type: sourceNode.type,
              target_uid: id,
              target_name: id === targetId ? impactTarget.name : (filteredData.nodes.find((n: any) => n.id === id)?.name || id),
              relationship_type: edge.type,
              text: explanationText,
              suggestion: testSuggestion
            });
          }
        }
      }
    }

    let maxDepth = 0;
    affectedNodesMap.forEach((val) => {
      if (val.depth > maxDepth) maxDepth = val.depth;
    });
    const depthMetric = Math.min(maxDepth * 1.6, 5.0);

    const affectedFiles = new Set<string>();
    affectedNodesMap.forEach((val) => {
      if (val.node.path) affectedFiles.add(val.node.path);
    });
    const moduleMetric = Math.min(affectedFiles.size * 0.75, 5.0);

    const inDegree = adjBack.get(targetId)?.size || 0;
    const criticalityMetric = Math.min(inDegree * 0.2, 5.0);
    const churnMetric = Math.min((impactTarget.commitCount || Math.floor(Math.random() * 20)) * 0.05, 5.0);

    const finalScore = Math.min(10.0, Math.max(1.0, depthMetric + moduleMetric + criticalityMetric + churnMetric));
    const roundedScore = Math.round(finalScore * 10) / 10;

    let riskLevel: "Low" | "Medium" | "High" = "Low";
    if (roundedScore >= 7.0) riskLevel = "High";
    else if (roundedScore >= 4.0) riskLevel = "Medium";

    setImpactResult({
      target: {
        name: impactTarget.name,
        type: impactTarget.type,
        path: impactTarget.path || ""
      },
      impact_score: roundedScore,
      risk_level: riskLevel,
      affected_nodes: Array.from(affectedNodesMap.values()).map(v => ({
        uid: v.node.id,
        name: v.node.name,
        type: v.node.type,
        path: v.node.path,
        depth: v.depth
      })),
      propagation_paths: propagationPaths,
      explanations: explanations,
      risk_breakdown: {
        depth_score: Math.round(depthMetric * 100) / 100,
        module_score: Math.round(moduleMetric * 100) / 100,
        criticality_score: Math.round(criticalityMetric * 100) / 100,
        churn_score: Math.round(churnMetric * 100) / 100
      }
    });

    const pathNodes = new Set<any>();
    pathNodes.add(targetId);
    affectedNodesMap.forEach((val, key) => {
      pathNodes.add(key);
    });

    const pathLinks = new Set<any>();
    for (const link of filteredData.links) {
      const u = typeof link.source === 'object' ? link.source.id : link.source;
      const v = typeof link.target === 'object' ? link.target.id : link.target;
      if (pathNodes.has(u) && pathNodes.has(v)) {
        pathLinks.add(link);
      }
    }

    setFocusSet({ nodes: pathNodes, links: pathLinks });

    if (fgRef.current && typeof impactTarget.x === 'number') {
      if (graphMode !== 'city3d' && graphMode !== 'graph3d') {
        fgRef.current.centerAt(impactTarget.x, impactTarget.y, 800);
        fgRef.current.zoom(2.0, 800);
      }
    }

    setImpactLoading(false);
  }, [impactTarget, impactDepth, filteredData, graphMode]);

  const highlightAIQueryResultNodes = useCallback((responseObj = aiResponse) => {
    if (!responseObj || !responseObj.nodes) return;

    const returnedNodeIds = new Set(responseObj.nodes.map((n: any) => n.id));
    const pathNodes = new Set<any>();
    const pathLinks = new Set<any>();

    // Add all nodes from filteredData that are in returnedNodeIds
    filteredData.nodes.forEach((node: any) => {
      if (returnedNodeIds.has(node.id)) {
        pathNodes.add(node.id);
      }
    });

    // Add all links from filteredData that connect two nodes in the focus set
    filteredData.links.forEach((link: any) => {
      const u = typeof link.source === 'object' ? link.source.id : link.source;
      const v = typeof link.target === 'object' ? link.target.id : link.target;
      if (returnedNodeIds.has(u) && returnedNodeIds.has(v)) {
        pathLinks.add(link);
      }
    });

    setFocusSet({ nodes: pathNodes, links: pathLinks });

    // Center and zoom on focused nodes
    if (pathNodes.size > 0 && fgRef.current) {
      let totalX = 0;
      let totalY = 0;
      let count = 0;
      filteredData.nodes.forEach((node: any) => {
        if (pathNodes.has(node.id) && Number.isFinite(node.x) && Number.isFinite(node.y)) {
          totalX += node.x;
          totalY += node.y;
          count++;
        }
      });
      if (count > 0) {
        const avgX = totalX / count;
        const avgY = totalY / count;
        fgRef.current.centerAt(avgX, avgY, 800);
        fgRef.current.zoom(2.0, 800);
      }
    }
  }, [aiResponse, filteredData]);

  const handleAIQuerySubmit = useCallback(async () => {
    if (!aiQuery.trim()) return;
    setAiLoading(true);
    setAiError(null);
    setAiResponse(null);

    try {
      const searchParams = new URLSearchParams(window.location.search);
      const backend = searchParams.get("backend");

      if (backend) {
        const backendUrl = backend || window.location.origin;
        const url = `${backendUrl.replace(/[\\/]+$/, "")}/api/ai_query`;
        
        const response = await fetch(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            query: aiQuery,
            repo_path: data.metadata?.path || null,
          }),
        });

        if (!response.ok) {
          const errData = await response.json().catch(() => ({}));
          throw new Error(errData.detail || `Server error (${response.status})`);
        }

        const resData = await response.json();
        if (resData.success) {
          setAiResponse(resData);
          highlightAIQueryResultNodes(resData);
        } else {
          setAiError(resData.error || "An error occurred during AI analysis.");
        }
      } else {
        const resData = await executeClientAIQuery(aiQuery, data.nodes, data.links, llmConfig);
        if (resData.success) {
          setAiResponse(resData);
          highlightAIQueryResultNodes(resData);
        } else {
          setAiError(resData.error || "An error occurred during AI analysis.");
        }
      }
    } catch (err: any) {
      console.error("AI Query Error:", err);
      setAiError(err.message);
      toast.error("AI Query Failed: " + err.message);
    } finally {
      setAiLoading(false);
    }
  }, [aiQuery, data, highlightAIQueryResultNodes, llmConfig]);

  const getLinkColor = useCallback((link: any) => {
    const isFocused = focusSet ? focusSet.links.has(link) : true;
    const baseColor = edgeColors[link.type] || '#ffffff';

    if (graphMode === 'galaxy') {
      return isFocused
        ? (baseColor.startsWith('#') ? getRGBA(baseColor, 0.25) : 'rgba(255,255,255,0.25)')
        : 'rgba(255, 255, 255, 0.03)';
    }
    if (graphMode === 'neon') {
      return isFocused ? baseColor : 'rgba(255, 255, 255, 0.01)';
    }
    if (!isFocused) return 'rgba(255, 255, 255, 0.02)';
    return baseColor;
  }, [focusSet, edgeColors, graphMode]);

  const effectiveSidebarW = (collapsed || dimensions.width < 768) ? 0 : sidebarWidth;
  const effectiveCodePanelW = (selectedFile === null || dimensions.width < 768) ? 0 : codePanelWidth;

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      className="fixed inset-0 z-50 overflow-hidden flex font-sans"
      style={{ backgroundColor: pal.bg }}
    >
      <h1 className="sr-only">Code Graph Visualization Explorer</h1>
      {/* ── SIDEBAR ── */}
      {!collapsed && dimensions.width < 768 && (
        <div
          className="fixed inset-0 bg-black/60 backdrop-blur-sm z-[85]"
          onClick={() => setCollapsed(true)}
        />
      )}
      <div
        className={`h-full flex-shrink-0 flex ${dimensions.width < 768 ? 'absolute left-0 top-0 z-[90]' : 'relative'}`}
        style={{ width: collapsed ? 0 : (dimensions.width < 768 ? Math.min(sidebarWidth, dimensions.width * 0.85) : sidebarWidth), transition: isResizing.current ? 'none' : 'width 0.2s ease' }}
      >
        <AnimatePresence>
          {!collapsed && (
            <motion.div
              key="sidebar"
              initial={{ opacity: 0, x: -20 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: -20 }}
              transition={{ duration: 0.18 }}
              className="flex flex-col h-full w-full z-[70] shadow-2xl overflow-hidden"
              style={{ backgroundColor: pal.panelBg, borderRight: `1px solid ${pal.border}` }}
            >
              {/* Header */}
              <div className="px-4 pt-4 pb-2 flex-shrink-0">
                <Button
                  onClick={() => window.location.href = "/"}
                  variant="ghost"
                  className={`w-full justify-start mb-4 rounded-xl transition-colors text-sm ${isDark ? 'text-gray-400 hover:text-white hover:bg-purple-500/10 border border-white/5' : 'text-gray-600 hover:text-black hover:bg-black/5 border border-black/10'}`}
                >
                  <X className="w-4 h-4 mr-2 text-red-400" />
                  Exit to Homepage
                </Button>

                <div className="flex items-center justify-between mb-3">
                  <h2 className="text-sm font-bold flex items-center gap-2 tracking-tight uppercase" style={{ color: pal.text }}>
                    {isAIMode ? (
                      <>
                        <MessageSquare className="w-4 h-4 text-purple-400 animate-pulse" />
                        AI Explorer
                      </>
                    ) : (
                      <>
                        <FileCode className="w-4 h-4 text-purple-400" />
                        Project Tree
                      </>
                    )}
                  </h2>
                  <div className="flex items-center gap-1">
                    <button
                      onClick={() => {
                        setIsAIMode(!isAIMode);
                        setIsPathMode(false);
                        setShowConfig(false);
                      }}
                      title="AI Knowledge Explorer"
                      className={`p-1.5 rounded-lg transition-colors ${isAIMode ? 'bg-purple-500/20 text-purple-400' : 'text-gray-500 hover:text-white hover:bg-purple-500/10'}`}
                    >
                      <MessageSquare className="w-4 h-4" />
                    </button>
                    <button
                      onClick={() => {
                        setIsPathMode(!isPathMode);
                        setIsImpactMode(false);
                        setShowConfig(false);
                        setIsAIMode(false);
                      }}
                      title="Path Finder"
                      className={`p-1.5 rounded-lg transition-colors ${isPathMode ? 'bg-purple-500/20 text-purple-400' : 'text-gray-500 hover:text-white hover:bg-purple-500/10'}`}
                    >
                      <Route className="w-4 h-4" />
                    </button>
                    <button
                      onClick={() => {
                        setIsImpactMode(!isImpactMode);
                        setIsPathMode(false);
                        setShowConfig(false);
                      }}
                      title="Semantic Impact Explorer"
                      className={`p-1.5 rounded-lg transition-colors ${isImpactMode ? 'bg-purple-500/20 text-purple-400' : 'text-gray-500 hover:text-white hover:bg-purple-500/10'}`}
                    >
                      <Zap className="w-4 h-4" />
                    </button>
                    <button
                      onClick={() => {
                        setShowConfig(!showConfig);
                        setIsPathMode(false);
                        setIsAIMode(false);
                        setIsImpactMode(false);
                      }}
                      title="Graph Settings"
                      className={`p-1.5 rounded-lg transition-colors ${showConfig ? 'bg-purple-500/20 text-purple-400' : 'text-gray-500 hover:text-white hover:bg-purple-500/10'}`}
                    >
                      <Settings2 className="w-4 h-4" />
                    </button>
                    <button
                      onClick={() => setCollapsed(true)}
                      title="Collapse sidebar"
                      className="p-1.5 rounded-lg text-gray-500 hover:text-white hover:bg-purple-500/10 transition-colors"
                    >
                      <PanelLeftClose className="w-4 h-4" />
                    </button>
                  </div>
                </div>

                {!isAIMode && (
                  <div className="relative mb-2">
                    <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-gray-500" />
                    <input
                      type="text"
                      placeholder="Filter files..."
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          addRecentSearch(searchQuery);
                        }
                      }}
                      className={`w-full rounded-lg py-1.5 pl-9 pr-3 text-[13px] focus:outline-none focus:ring-1 focus:ring-purple-500/50 transition-all ${isDark ? 'bg-white/5 border border-white/8 text-white placeholder:text-gray-600' : 'bg-black/5 border border-black/10 text-gray-900 placeholder:text-gray-400'}`}
                    />
                  </div>
                )}
                {!isAIMode && recentSearches.length > 0 && !isPathMode && !showConfig && (
                  <div className="flex flex-wrap gap-1.5 mb-3">
                    {recentSearches.map((q, idx) => (
                      <button
                        key={idx}
                        onClick={() => {
                          setSearchQuery(q);
                          addRecentSearch(q);
                        }}
                        className={`text-[10px] px-2 py-0.5 rounded-full border transition-colors ${isDark ? 'bg-white/5 border-white/10 text-gray-400 hover:text-white hover:bg-white/10' : 'bg-black/5 border-black/10 text-gray-600 hover:text-black hover:bg-black/10'}`}
                      >
                        {q}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Tree / Config / Path Mode */}
              <div className="flex-1 overflow-y-auto px-2 py-1 custom-scrollbar">
                {isImpactMode ? (
                  <motion.div initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} className="p-3 space-y-4">
                    <h3 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest mb-4 flex items-center gap-2">
                      <Zap className="w-3 h-3 text-purple-400" /> Semantic Impact Analyzer
                    </h3>
                    <p className="text-xs text-gray-400">Select a node in the graph (or search) to analyze the propagation impact of modifying it.</p>

                    <div className="space-y-3 mt-4">
                      <div className="flex flex-col gap-1">
                        <label className="text-[10px] text-gray-500 uppercase font-bold tracking-widest">Target Entity</label>
                        <div className={`text-sm px-3 py-2 rounded-lg border ${impactTarget ? (isDark ? 'bg-white/5 border-white/10 text-white' : 'bg-black/5 border-black/10 text-black') : 'bg-transparent border-dashed border-gray-600 text-gray-500'}`}>
                          {impactTarget ? `${impactTarget.name} (${impactTarget.type})` : "Click a node in the graph..."}
                        </div>
                      </div>

                      <div className="flex flex-col gap-1">
                        <label className="text-[10px] text-gray-400 uppercase font-bold tracking-widest block">Propagation Depth: {impactDepth}</label>
                        <input
                          type="range" min="1" max="10" step="1" value={impactDepth}
                          onChange={(e) => setImpactDepth(parseInt(e.target.value))}
                          className="w-full accent-purple-500 h-1 bg-white/10 rounded-lg appearance-none cursor-pointer"
                        />
                      </div>
                    </div>

                    <div className="flex gap-2 mt-4">
                      <Button
                        size="sm"
                        variant="secondary"
                        className="w-full text-xs"
                        onClick={() => {
                          setImpactTarget(null);
                          setImpactResult(null);
                          setFocusSet(null);
                        }}
                      >
                        Clear
                      </Button>
                      <Button
                        size="sm"
                        className="w-full text-xs bg-purple-500 hover:bg-purple-600 text-white"
                        disabled={!impactTarget || impactLoading}
                        onClick={runImpactAnalysis}
                      >
                        {impactLoading ? "Analyzing..." : "Analyze Impact"}
                      </Button>
                    </div>

                    {impactResult && (
                      <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} className="space-y-4 mt-6">
                        {/* Circular Score Gauge & Risk Badge */}
                        <div className="p-4 rounded-2xl bg-white/5 border border-white/10 flex flex-col items-center gap-3">
                          <div className="relative w-24 h-24 flex items-center justify-center">
                            <svg className="w-full h-full transform -rotate-90">
                              <circle cx="48" cy="48" r="38" stroke="rgba(255,255,255,0.05)" strokeWidth="6" fill="transparent" />
                              <circle 
                                cx="48" cy="48" r="38" 
                                stroke={impactResult.risk_level === 'High' ? '#ef4444' : impactResult.risk_level === 'Medium' ? '#f97316' : '#10b981'} 
                                strokeWidth="6" fill="transparent" 
                                strokeDasharray={2 * Math.PI * 38}
                                strokeDashoffset={2 * Math.PI * 38 * (1 - impactResult.impact_score / 10.0)}
                                className="transition-all duration-500 ease-out"
                              />
                            </svg>
                            <div className="absolute text-center">
                              <span className="text-2xl font-black">{impactResult.impact_score}</span>
                              <span className="text-[10px] text-gray-500 block font-bold">/ 10</span>
                            </div>
                          </div>

                          <span className={`px-3 py-1 rounded-full text-[10px] font-black uppercase tracking-wider ${
                            impactResult.risk_level === 'High' ? 'bg-red-500/20 text-red-400 border border-red-500/20' : 
                            impactResult.risk_level === 'Medium' ? 'bg-orange-500/20 text-orange-400 border border-orange-500/20' : 
                            'bg-emerald-500/20 text-emerald-400 border border-emerald-500/20'
                          }`}>
                            {impactResult.risk_level} Risk Level
                          </span>
                        </div>

                        {/* Breakdown Metrics */}
                        <div className="grid grid-cols-2 gap-2 text-center">
                          <div className="p-2.5 rounded-xl bg-white/5 border border-white/5">
                            <span className="text-[8px] text-gray-500 block font-bold uppercase tracking-wider">Affected Files</span>
                            <span className="text-sm font-black">{new Set(impactResult.affected_nodes.map(n => n.path)).size}</span>
                          </div>
                          <div className="p-2.5 rounded-xl bg-white/5 border border-white/5">
                            <span className="text-[8px] text-gray-500 block font-bold uppercase tracking-wider">Affected Nodes</span>
                            <span className="text-sm font-black">{impactResult.affected_nodes.length}</span>
                          </div>
                        </div>

                        {/* Potentially Affected Items */}
                        <div>
                          <h4 className="text-[10px] font-bold text-gray-400 uppercase tracking-widest mb-2">Blast Radius List</h4>
                          {impactResult.affected_nodes.length === 0 ? (
                            <p className="text-xs text-gray-500 italic">No downstream dependencies affected.</p>
                          ) : (
                            <div className="space-y-1.5 max-h-48 overflow-y-auto custom-scrollbar pr-1">
                              {impactResult.affected_nodes.map((n: any) => (
                                <div key={n.uid} className="p-2 rounded-lg bg-white/5 border border-white/5 flex items-center justify-between text-xs hover:bg-white/10 transition-colors">
                                  <div>
                                    <span className="font-bold text-white block">{n.name}</span>
                                    <span className="text-[9px] text-gray-500 font-mono block truncate max-w-[160px]">{n.path || "No file path"}</span>
                                  </div>
                                  <span className={`px-2 py-0.5 rounded text-[8px] font-bold uppercase ${n.depth === 1 ? 'bg-orange-500/20 text-orange-400' : 'bg-yellow-500/20 text-yellow-400'}`}>
                                    {n.depth === 1 ? 'Direct' : `Indirect d=${n.depth}`}
                                  </span>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>

                        {/* AI-Powered Explanations */}
                        <div>
                          <h4 className="text-[10px] font-bold text-gray-400 uppercase tracking-widest mb-2">Propagation Explanations</h4>
                          {impactResult.explanations.length === 0 ? (
                            <p className="text-xs text-gray-500 italic">No explanations available.</p>
                          ) : (
                            <div className="space-y-2 max-h-60 overflow-y-auto custom-scrollbar pr-1">
                              {impactResult.explanations.map((exp: any, idx: number) => (
                                <div key={idx} className="p-3 rounded-xl bg-white/5 border border-white/5 space-y-1 text-xs">
                                  <span className="font-bold text-purple-400 block">{exp.node_name} → {exp.target_name}</span>
                                  <p className="text-gray-300 leading-relaxed">{exp.text}</p>
                                  <p className="text-[10px] text-gray-500 italic leading-snug">{exp.suggestion}</p>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      </motion.div>
                    )}
                  </motion.div>
                ) : isAIMode ? (
                  <motion.div initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} className="p-3 space-y-4">
                    <div className="flex items-center justify-between mb-2">
                      <h3 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest flex items-center gap-2 m-0">
                        <MessageSquare className="w-3 h-3 text-purple-400 animate-pulse" /> AI Knowledge Explorer
                      </h3>
                      {!new URLSearchParams(window.location.search).get("backend") && (
                        <button 
                          onClick={() => setShowLlmSettings(!showLlmSettings)}
                          title="BYOK Settings"
                          className="text-gray-500 hover:text-white"
                        >
                          <Settings2 className="w-3 h-3" />
                        </button>
                      )}
                    </div>
                    
                    {!new URLSearchParams(window.location.search).get("backend") && (!isLLMConfigured(llmConfig) || showLlmSettings) ? (
                      <div className="p-3 bg-purple-500/10 border border-purple-500/20 rounded-lg space-y-3">
                        <div className="text-[11px] text-purple-200 leading-relaxed">
                          <strong>Bring your own key:</strong> Graph context is sent directly to the provider or endpoint you choose. Your settings and key are saved in this browser.
                        </div>
                        <select
                          aria-label="AI provider"
                          value={llmConfig.provider}
                          onChange={e => editLlmConfig({ provider: e.target.value as LLMConfig['provider'], apiKey: '' })}
                          className={`w-full p-2 text-xs rounded border ${isDark ? 'bg-black/50 border-white/10 text-white' : 'bg-white border-black/10 text-black'}`}
                        >
                          <option value="none">Select Provider</option>
                          {Object.entries(LLM_PROVIDERS).map(([id, { label }]) => (
                            <option key={id} value={id}>{label}</option>
                          ))}
                        </select>
                        {llmProvider?.customBaseUrl && (
                          <label className="block text-[11px] text-gray-400 space-y-1">
                            <span>Base URL{llmProvider.defaultBaseUrl ? ' (optional)' : ''}</span>
                            <input
                              type="url"
                              placeholder={llmProvider.defaultBaseUrl ?? llmProvider.baseUrlExample}
                              value={llmConfig.baseUrl || ''}
                              onChange={e => editLlmConfig({ ...llmConfig, baseUrl: e.target.value })}
                              className={`w-full p-2 text-xs rounded border ${isDark ? 'bg-black/50 border-white/10 text-white' : 'bg-white border-black/10 text-black'}`}
                            />
                            {llmConfig.baseUrl?.trim() && !resolveBaseUrl(llmConfig) && (
                              <span role="alert" className="block text-red-500">
                                Enter an HTTP or HTTPS URL without credentials, a query string or a fragment.
                              </span>
                            )}
                          </label>
                        )}
                        {llmProvider?.apiKey !== 'none' && (
                          <input
                            type="password"
                            aria-label="API key"
                            placeholder={llmProvider?.apiKey === 'optional' ? 'API Key (if the server needs one)' : 'API Key'}
                            value={llmConfig.apiKey}
                            onChange={e => editLlmConfig({ ...llmConfig, apiKey: e.target.value })}
                            className={`w-full p-2 text-xs rounded border ${isDark ? 'bg-black/50 border-white/10 text-white' : 'bg-white border-black/10 text-black'}`}
                          />
                        )}
                        {llmProvider?.modelLabel && (
                          <label className="block text-[11px] text-gray-400 space-y-1">
                            <span>{llmProvider.modelLabel}{llmProvider.defaultModel ? ' (optional)' : ''}</span>
                            <input
                              type="text"
                              placeholder={llmProvider.defaultModel ?? `e.g. ${llmProvider.modelExample}`}
                              value={llmConfig.model || ''}
                              onChange={e => editLlmConfig({ ...llmConfig, model: e.target.value })}
                              className={`w-full p-2 text-xs rounded border ${isDark ? 'bg-black/50 border-white/10 text-white' : 'bg-white border-black/10 text-black'}`}
                            />
                          </label>
                        )}
                        {llmConfig.provider === 'ollama' && (
                          <p className="text-[11px] text-gray-400 leading-relaxed">
                            Ollama must allow this site. Start it with{' '}
                            <code className="text-purple-200 break-all">{ollamaOriginsCommand()}</code>{' '}
                            or <a href="https://docs.ollama.com/faq" target="_blank" rel="noopener noreferrer" className="underline text-purple-300">set it for the desktop app</a>.
                          </p>
                        )}
                        <Button 
                          size="sm" 
                          className="w-full text-xs" 
                          disabled={!isLLMConfigured(llmConfig)}
                          onClick={() => {
                            saveLLMConfig(llmConfig);
                            setShowLlmSettings(false);
                            toast.success("LLM Config Saved");
                          }}
                        >
                          Save Config
                        </Button>
                      </div>
                    ) : (
                      <>
                        <p className="text-[11px] text-gray-400 leading-relaxed flex items-center justify-between">
                          <span>Ask natural language questions about your repository's code graph.</span>
                          {!new URLSearchParams(window.location.search).get("backend") && (
                            <span className="text-[9px] bg-purple-500/20 text-purple-300 px-1.5 py-0.5 rounded ml-2 whitespace-nowrap">Browser BYOK</span>
                          )}
                          {new URLSearchParams(window.location.search).get("backend") && (
                            <span className="text-[9px] bg-blue-500/20 text-blue-300 px-1.5 py-0.5 rounded ml-2 whitespace-nowrap">Neo4j Engine</span>
                          )}
                        </p>

                    <div className="space-y-2 mt-2">
                      <textarea
                        placeholder="e.g., Which modules depend on AuthenticationService?"
                        value={aiQuery}
                        onChange={(e) => setAiQuery(e.target.value)}
                        className={`w-full rounded-lg p-2.5 text-xs focus:outline-none focus:ring-1 focus:ring-purple-500/50 transition-all min-h-[80px] resize-none ${isDark ? 'bg-white/5 border border-white/10 text-white placeholder:text-gray-600' : 'bg-black/5 border border-black/10 text-gray-900 placeholder:text-gray-400'}`}
                      />
                      <Button
                        size="sm"
                        className="w-full text-xs bg-purple-500 hover:bg-purple-600 text-white flex items-center justify-center gap-2 py-2"
                        disabled={aiLoading || !aiQuery.trim()}
                        onClick={handleAIQuerySubmit}
                      >
                        {aiLoading ? (
                          <>
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            Analyzing Code Graph...
                          </>
                        ) : (
                          "Ask Assistant"
                        )}
                      </Button>
                    </div>

                    {/* Quick templates */}
                    <div className="space-y-1.5 pt-2">
                      <label className="text-[9px] text-gray-500 uppercase font-black tracking-wider block mb-1">Example Queries</label>
                      <div className="space-y-1">
                        {[
                          "Which modules depend on AuthenticationService?",
                          "Show all database-related components.",
                          "What files would be affected if I modify UserController?",
                          "Which classes have the highest dependency count?",
                          "Show shortest path between API Gateway and Database Layer.",
                          "Explain the repository architecture."
                        ].map((q, idx) => (
                          <button
                            key={idx}
                            onClick={() => setAiQuery(q)}
                            className={`w-full text-left text-[10.5px] p-2 rounded-lg transition-colors border text-gray-400 hover:text-white ${isDark ? 'bg-white/5 border-white/5 hover:border-purple-500/30 hover:bg-purple-500/10' : 'bg-black/5 border-black/10 hover:border-purple-500/30 hover:bg-purple-500/5'}`}
                          >
                            {q}
                          </button>
                        ))}
                      </div>
                    </div>

                    {aiError && (
                      <div className="[overflow-wrap:anywhere] p-3 bg-red-500/10 border border-red-500/20 text-red-400 text-xs rounded-lg mt-2 font-mono leading-normal">
                        {aiError}
                      </div>
                    )}

                    {aiResponse && (
                      <motion.div
                        initial={{ opacity: 0, y: 10 }}
                        animate={{ opacity: 1, y: 0 }}
                        className="space-y-4 pt-4 border-t border-white/10"
                      >
                        {aiResponse.translation_explanation && (
                          <div className="p-2.5 rounded-lg bg-purple-500/5 border border-purple-500/10 text-[11px] text-purple-300 font-mono">
                            <div className="font-bold text-[9px] uppercase tracking-wider text-purple-400 mb-1">Generated Cypher Query</div>
                            <pre className="overflow-x-auto whitespace-pre-wrap select-all p-2 bg-black/40 rounded border border-white/5 text-[9.5px] max-h-[120px] custom-scrollbar">
                              {aiResponse.cypher_query}
                            </pre>
                            <div className="mt-1.5 text-[9.5px] text-gray-500 leading-normal">{aiResponse.translation_explanation}</div>
                          </div>
                        )}

                        <div className="space-y-2">
                          <div className="font-bold text-[9px] uppercase tracking-wider text-gray-400 block mb-1">AI Explanation</div>
                          <div className="whitespace-pre-wrap leading-relaxed text-[11.5px] text-gray-300 select-text p-3 rounded-lg bg-white/5 border border-white/10 font-sans max-h-[300px] overflow-y-auto custom-scrollbar">
                            {aiResponse.explanation}
                          </div>
                        </div>

                        {aiResponse.nodes && aiResponse.nodes.length > 0 && (
                          <div className="flex gap-2">
                            <Button
                              size="sm"
                              variant="secondary"
                              className="w-full text-xs"
                              onClick={() => setFocusSet(null)}
                            >
                              Clear Highlights
                            </Button>
                            <Button
                              size="sm"
                              className="w-full text-xs bg-purple-500/20 hover:bg-purple-500/30 text-purple-300 border border-purple-500/30"
                              onClick={() => highlightAIQueryResultNodes(aiResponse)}
                            >
                              Refocus Nodes ({aiResponse.nodes.length})
                            </Button>
                          </div>
                        )}
                      </motion.div>
                    )}
                    </>
                    )}
                  </motion.div>
                ) : isPathMode ? (
                  <motion.div initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} className="p-3 space-y-4">
                    <h3 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest mb-4 flex items-center gap-2">
                      <Route className="w-3 h-3" /> Path Traversal
                    </h3>
                    <p className="text-xs text-gray-400">Select two nodes in the graph to find the shortest path between them.</p>

                    <div className="space-y-3 mt-4">
                      <div className="flex flex-col gap-1">
                        <label className="text-[10px] text-gray-500 uppercase font-bold tracking-widest">Source Node</label>
                        <div className={`text-sm px-3 py-2 rounded-lg border ${pathSource ? (isDark ? 'bg-white/5 border-white/10 text-white' : 'bg-black/5 border-black/10 text-black') : 'bg-transparent border-dashed border-gray-600 text-gray-500'}`}>
                          {pathSource ? pathSource.name : "Click a node in the graph..."}
                        </div>
                      </div>

                      <div className="flex flex-col gap-1">
                        <label className="text-[10px] text-gray-500 uppercase font-bold tracking-widest">Target Node</label>
                        <div className={`text-sm px-3 py-2 rounded-lg border ${pathTarget ? (isDark ? 'bg-white/5 border-white/10 text-white' : 'bg-black/5 border-black/10 text-black') : 'bg-transparent border-dashed border-gray-600 text-gray-500'}`}>
                          {pathTarget ? pathTarget.name : "Click a node in the graph..."}
                        </div>
                      </div>
                    </div>

                    {pathError && (
                      <div className="mt-4 p-2 bg-red-500/20 text-red-400 text-xs rounded-lg border border-red-500/20">
                        {pathError}
                      </div>
                    )}

                    <div className="flex gap-2 mt-4">
                      <Button
                        size="sm"
                        variant="secondary"
                        className="w-full text-xs"
                        onClick={() => {
                          setPathSource(null);
                          setPathTarget(null);
                          setPathError(null);
                          setFocusSet(null);
                        }}
                      >
                        Clear
                      </Button>
                      <Button
                        size="sm"
                        className="w-full text-xs bg-purple-500 hover:bg-purple-600 text-white"
                        disabled={!pathSource || !pathTarget}
                        onClick={calculatePath}
                      >
                        Find Path
                      </Button>
                    </div>
                  </motion.div>
                ) : showConfig ? (
                  <motion.div initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} className="p-3 space-y-6">
                    <div>
                      <h3 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest mb-4 flex items-center gap-2">
                        <Palette className="w-3 h-3" /> Visualization Config
                      </h3>

                      <div className="mb-6 px-1">
                        <label className="text-[10px] text-gray-400 uppercase font-bold tracking-widest block mb-2">Node Size: {nodeSize.toFixed(1)}x</label>
                        <input
                          type="range" min="0.5" max="8.0" step="0.1" value={nodeSize}
                          onChange={(e) => setNodeSize(parseFloat(e.target.value))}
                          className="w-full accent-purple-500 h-1 bg-white/10 rounded-lg appearance-none cursor-pointer"
                        />
                      </div>

                      <div className="mb-6 px-1">
                        <label className="text-[10px] text-gray-400 uppercase font-bold tracking-widest block mb-2">Edge Width: {lineWidth.toFixed(2)}px</label>
                        <input
                          type="range" min="0.05" max="3.0" step="0.05" value={lineWidth}
                          onChange={(e) => setLineWidth(parseFloat(e.target.value))}
                          className="w-full accent-purple-500 h-1 bg-white/10 rounded-lg appearance-none cursor-pointer"
                        />
                      </div>

                      <div className="space-y-3">
                        {Object.keys(DEFAULT_NODE_COLORS).map(type => (
                          <div key={type} className="flex items-center justify-between group">
                            <div className="flex items-center gap-3">
                              <button
                                onClick={() => toggleNodeType(type)}
                                className={`p-1 rounded transition-colors ${visibleNodeTypes.has(type) ? 'text-purple-400 bg-purple-500/10' : 'text-gray-600'}`}
                              >
                                {visibleNodeTypes.has(type) ? <Eye className="w-4 h-4" /> : <EyeOff className="w-4 h-4" />}
                              </button>
                              {graphMode === 'icon' && (
                                <span className="text-[16px]">{EMOJI_MAP[type] || '❓'}</span>
                              )}
                              <span className={`text-sm ${visibleNodeTypes.has(type) ? (isDark ? 'text-gray-200' : 'text-gray-700') : 'text-gray-600'}`}>{type}</span>
                            </div>
                            <input
                              type="color" value={nodeColors[type] || '#78909c'}
                              onChange={(e) => setNodeColors({ ...nodeColors, [type]: e.target.value })}
                              className="w-6 h-6 bg-transparent border-none cursor-pointer p-0 rounded overflow-hidden"
                            />
                          </div>
                        ))}
                      </div>
                    </div>

                    <div>
                      <h3 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest mb-4">Edge Type Colors</h3>
                      <div className="space-y-3">
                        {Object.keys(DEFAULT_EDGE_COLORS).map(type => (
                          <div key={type} className="flex items-center justify-between">
                            <span className="text-sm text-gray-400">{type}</span>
                            <input
                              type="color" value={edgeColors[type]}
                              onChange={(e) => setEdgeColors({ ...edgeColors, [type]: e.target.value })}
                              className="w-6 h-6 bg-transparent border-none cursor-pointer p-0"
                            />
                          </div>
                        ))}
                      </div>
                    </div>
                  </motion.div>
                ) : (
                  <div className="py-1">
                    {fileTree.map(node => (
                      <TreeItem
                        key={node.path}
                        node={node}
                        depth={0}
                        selectedFile={selectedFile}
                        onFileClick={onFileClick}
                        searchQuery={searchQuery}
                      />
                    ))}
                  </div>
                )}
              </div>

              {/* Footer stats */}
              <div className={`px-4 py-3 text-[10px] flex justify-between uppercase tracking-widest font-black flex-shrink-0 ${isDark ? 'border-t border-white/5 bg-black/40 text-gray-500' : 'border-t border-black/5 bg-gray-50 text-gray-500'}`}>
                <span>{filteredData.nodes.length} Visible</span>
                <span>{filteredData.links.length} Edges</span>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* ── Drag Handle ── */}
        {!collapsed && dimensions.width >= 768 && (
          <div
            onMouseDown={onDragStart}
            className="absolute right-0 top-0 h-full w-1 cursor-col-resize z-[80] group flex items-center justify-center"
            title="Drag to resize"
          >
            <div className="w-0.5 h-full bg-white/5 group-hover:bg-purple-500/50 transition-colors duration-150" />
          </div>
        )}
      </div>

      {/* ── Expand button when collapsed ── */}
      {collapsed && (
        <button
          onClick={() => setCollapsed(false)}
          title="Expand sidebar"
          className={`absolute left-0 top-1/2 -translate-y-1/2 z-[80] transition-all rounded-r-xl p-2 shadow-2xl ${isDark ? 'bg-[#0d0d0d] border border-white/10 hover:border-purple-500/40 hover:bg-purple-500/10 text-gray-400 hover:text-white' : 'bg-white border border-black/10 hover:border-purple-500/40 hover:bg-black/5 text-gray-500 hover:text-black'}`}
        >
          <PanelLeftOpen className="w-4 h-4" />
        </button>
      )}

      {/* ── VIEWPORT ── */}
      <div className={`flex-1 relative overflow-hidden ${isDark ? 'bg-[radial-gradient(circle_at_center,_#0a0a0a_0%,_#000_100%)]' : 'bg-[radial-gradient(circle_at_center,_#f0f0f2_0%,_#e8e8ec_100%)]'}`}>

        {/* Top Right Badges */}
        <div className="absolute top-6 right-6 z-[60] flex items-center gap-2">
          {/* Theme Toggle (Always Visible) */}
          <button
            onClick={() => setTheme(isDark ? 'light' : 'dark')}
            className={`flex items-center justify-center w-9 h-9 rounded-full border backdrop-blur-md shadow-2xl transition-all ${isDark ? 'bg-black/40 hover:bg-purple-500/20 border-white/10 text-yellow-300' : 'bg-white/80 hover:bg-white border-black/10 text-gray-700'}`}
            title={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
          >
            {isDark ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          </button>

          {/* Desktop Top Right Badges */}
          <div className="hidden md:flex items-center gap-3">
            {/* Export Menu Dropdown */}
            <div ref={exportMenuRef} className="relative">
              <button
                onClick={() => setShowExportMenu(v => !v)}
                className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full transition-all backdrop-blur-md shadow-2xl cursor-pointer ${isDark ? 'bg-black/40 hover:bg-purple-500/20 text-white border-white/10' : 'bg-white/80 hover:bg-white text-gray-800 border-black/10'}`}
                title="Export graph data and visualizations"
              >
                <Download className="w-3.5 h-3.5 text-purple-400" />
                Export
                <ChevronDown className={`w-3 h-3 text-gray-400 transition-transform ${showExportMenu ? 'rotate-180' : ''}`} />
              </button>
              <AnimatePresence>
                {showExportMenu && (
                  <motion.div
                    initial={{ opacity: 0, y: -8, scale: 0.96 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, y: -8, scale: 0.96 }}
                    transition={{ duration: 0.15 }}
                    className={`absolute right-0 top-full mt-2 backdrop-blur-xl border rounded-2xl shadow-2xl overflow-hidden min-w-[200px] py-1.5 z-[100] flex flex-col ${isDark ? 'bg-black/90 border-white/10' : 'bg-white/95 border-black/10'}`}
                  >
                    {/* Export HTML Button */}
                    <button
                      onClick={() => { handleHtmlExport(); setShowExportMenu(false); }}
                      className={`flex items-center gap-3 px-4 py-2.5 transition-all cursor-pointer text-left w-full ${isDark ? 'hover:bg-purple-500/10 text-white' : 'hover:bg-black/5 text-gray-800'}`}
                      title="Download interactive HTML graph"
                    >
                      <Download className="w-3.5 h-3.5 text-green-400 flex-shrink-0" />
                      <div className="flex flex-col">
                        <span className="text-[12px] font-bold">Interactive HTML</span>
                        <span className="text-[10px] text-gray-500 font-normal">Self-contained browser view</span>
                      </div>
                    </button>

                    {/* Export SVG Button */}
                    <button
                      onClick={() => { handleSvgExport(); setShowExportMenu(false); }}
                      disabled={!simulationReady}
                      className={`flex items-center gap-3 px-4 py-2.5 transition-all text-left w-full ${!simulationReady ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'} ${isDark ? 'hover:bg-purple-500/10 text-white' : 'hover:bg-black/5 text-gray-800'}`}
                      title={simulationReady ? "Download SVG snapshot" : "Waiting for simulation to stabilize..."}
                    >
                      <Download className="w-3.5 h-3.5 text-purple-400 flex-shrink-0" />
                      <div className="flex flex-col">
                        <span className="text-[12px] font-bold">Vector SVG</span>
                        <span className="text-[10px] text-gray-500 font-normal">High-res 2D snapshot</span>
                      </div>
                    </button>

                    {/* Export CGC Button */}
                    <button
                      onClick={() => { handleExport(); setShowExportMenu(false); }}
                      className={`flex items-center gap-3 px-4 py-2.5 transition-all cursor-pointer text-left w-full ${isDark ? 'hover:bg-purple-500/10 text-white' : 'hover:bg-black/5 text-gray-800'}`}
                      title="Download code graph as a .cgc file"
                    >
                      <Download className="w-3.5 h-3.5 text-purple-400 flex-shrink-0" />
                      <div className="flex flex-col">
                        <span className="text-[12px] font-bold">CGC Bundle</span>
                        <span className="text-[10px] text-gray-500 font-normal">Raw graph context bundle</span>
                      </div>
                    </button>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            {/* Publish Button */}
            <button
              onClick={() => {
                setPublishRepo(defaultRepoName);
                setPublishVersion(data.metadata?.version || "1.0.0");
                setShowPublishModal(true);
              }}
              className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full transition-all backdrop-blur-md shadow-2xl cursor-pointer ${isDark ? 'bg-black/40 hover:bg-purple-500/20 text-white border-white/10' : 'bg-white/80 hover:bg-white text-gray-800 border-black/10'}`}
              title="Publish this graph to the public registry"
            >
              <UploadCloud className="w-3.5 h-3.5 text-green-400" />
              Publish
            </button>

            {/* ChatGPT Tunnel Button */}
            <button
              onClick={handleConnectChatGPT}
              className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full transition-all backdrop-blur-md shadow-2xl cursor-pointer ${isDark ? 'bg-black/40 hover:bg-purple-500/20 text-white border-white/10' : 'bg-white/80 hover:bg-white text-gray-800 border-black/10'}`}
              title="Open the CGC ChatGPT GPT. Keep this cgc.codes tab focused (not behind ChatGPT) so the signaling tunnel stays online."
            >
              <div className="w-2 h-2 rounded-full bg-amber-500/80 shadow-[0_0_6px_#f59e0b]" title="Tunnel status is not shown here — keep this tab active while using ChatGPT" />
              <MessageSquare className="w-3.5 h-3.5 text-purple-400" />
              ChatGPT
            </button>

            {/* Mode Selector Dropdown */}
            <div ref={modeMenuRef} className="relative">
              <button
                onClick={() => setShowModeMenu(v => !v)}
                className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full transition-all backdrop-blur-md shadow-2xl cursor-pointer ${isDark ? 'bg-black/40 hover:bg-purple-500/20 text-white border-white/10' : 'bg-white/80 hover:bg-white text-gray-800 border-black/10'}`}
              >
                <Layers className="w-3.5 h-3.5 text-purple-400" />
                {VISUALIZATION_MODES.find(m => m.id === graphMode)?.name}
                <ChevronDown className={`w-3 h-3 text-gray-400 transition-transform ${showModeMenu ? 'rotate-180' : ''}`} />
              </button>
              <AnimatePresence>
                {showModeMenu && (
                  <motion.div
                    initial={{ opacity: 0, y: -8, scale: 0.96 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, y: -8, scale: 0.96 }}
                    transition={{ duration: 0.15 }}
                    className={`absolute right-0 top-full mt-2 backdrop-blur-xl border rounded-2xl shadow-2xl overflow-hidden min-w-[280px] py-1.5 z-[100] ${isDark ? 'bg-black/90 border-white/10' : 'bg-white/95 border-black/10'}`}
                  >
                    {VISUALIZATION_MODES.map(mode => (
                      <button
                        key={mode.id}
                        onClick={() => { setGraphMode(mode.id); setShowModeMenu(false); }}
                        className={`w-full flex items-center gap-3 px-4 py-2.5 transition-all cursor-pointer ${graphMode === mode.id
                          ? (isDark ? 'bg-white/10 text-white' : 'bg-black/10 text-black')
                          : (isDark ? 'text-gray-400 hover:text-white hover:bg-purple-500/10' : 'text-gray-500 hover:text-black hover:bg-black/5')
                          }`}
                      >
                        <div
                          className="w-3 h-3 rounded-full flex-shrink-0"
                          style={{ backgroundColor: mode.previewColor, boxShadow: `0 0 8px ${mode.previewColor}` }}
                        />
                        <div className="text-left flex-1 min-w-0">
                          <div className="text-[12px] font-bold tracking-wide">{mode.name}</div>
                          <div className="text-[10px] text-gray-500">{mode.description}</div>
                        </div>
                        {graphMode === mode.id && (
                          <Check className="w-3.5 h-3.5 text-purple-400 flex-shrink-0" />
                        )}
                      </button>
                    ))}
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            <a
              href="https://github.com/CodeGraphContext/CodeGraphContext"
              target="_blank"
              rel="noopener noreferrer"
              className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full transition-all backdrop-blur-md shadow-2xl ${isDark ? 'bg-black/40 hover:bg-purple-500/20 text-white border-white/10' : 'bg-white/80 hover:bg-white text-gray-800 border-black/10'}`}
            >
              <Star className="w-3.5 h-3.5 text-yellow-400 fill-yellow-400" />
              Star on GitHub
            </a>
            <div className={`text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full backdrop-blur-md shadow-2xl ${isDark ? 'bg-black/40 text-gray-400 border-white/10' : 'bg-white/80 text-gray-500 border-black/10'}`}>
              Made by <a href="https://github.com/shashankss1205" target="_blank" rel="noopener noreferrer" className="text-purple-400 hover:text-purple-300 transition-colors">shashankss1205</a>
            </div>
          </div>

          {/* Mobile Hamburger Menu Toggle */}
          <button
            onClick={() => setShowMobileMenu(prev => !prev)}
            className={`md:hidden flex items-center justify-center w-9 h-9 rounded-full border backdrop-blur-md shadow-2xl transition-all ${isDark ? 'bg-black/40 hover:bg-purple-500/20 border-white/10 text-white' : 'bg-white/80 hover:bg-white border-black/10 text-gray-700'}`}
            title="Toggle Menu"
          >
            {showMobileMenu ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
          </button>

          {/* Mobile Dropdown Panel */}
          <AnimatePresence>
            {showMobileMenu && (
              <motion.div
                initial={{ opacity: 0, y: -10, scale: 0.95 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: -10, scale: 0.95 }}
                transition={{ duration: 0.15 }}
                className={`absolute right-0 top-full mt-2 backdrop-blur-2xl border rounded-2xl shadow-2xl overflow-hidden min-w-[200px] p-3 z-[100] flex flex-col gap-2.5 ${isDark ? 'bg-black/90 border-white/10' : 'bg-white/95 border-black/10'}`}
              >
                {/* Mobile Export HTML */}
                <button
                  onClick={() => { handleHtmlExport(); setShowMobileMenu(false); }}
                  className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-xl transition-all cursor-pointer text-left w-full ${isDark ? 'hover:bg-purple-500/10 border-white/5 text-white' : 'hover:bg-black/5 border-black/5 text-gray-800'}`}
                >
                  <Download className="w-3.5 h-3.5 text-green-400" />
                  Export HTML
                </button>

                {/* Mobile Export SVG */}
                <button
                  onClick={() => { handleSvgExport(); setShowMobileMenu(false); }}
                  disabled={!simulationReady}
                  className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-xl transition-all text-left w-full ${!simulationReady ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'} ${isDark ? 'hover:bg-purple-500/10 border-white/5 text-white' : 'hover:bg-black/5 border-black/5 text-gray-800'}`}
                >
                  <Download className="w-3.5 h-3.5 text-purple-400" />
                  Export SVG
                </button>

                {/* Mobile Export */}
                <button
                  onClick={() => { handleExport(); setShowMobileMenu(false); }}
                  className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-xl transition-all cursor-pointer text-left w-full ${isDark ? 'hover:bg-purple-500/10 border-white/5 text-white' : 'hover:bg-black/5 border-black/5 text-gray-800'}`}
                >
                  <Download className="w-3.5 h-3.5 text-purple-400" />
                  Export CGC
                </button>

                {/* Mobile Publish */}
                <button
                  onClick={() => {
                    setPublishRepo(defaultRepoName);
                    setPublishVersion(data.metadata?.version || "1.0.0");
                    setShowPublishModal(true);
                    setShowMobileMenu(false);
                  }}
                  className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-xl transition-all cursor-pointer text-left w-full ${isDark ? 'hover:bg-purple-500/10 border-white/5 text-white' : 'hover:bg-black/5 border-black/5 text-gray-800'}`}
                >
                  <UploadCloud className="w-3.5 h-3.5 text-green-400" />
                  Publish Graph
                </button>

                {/* Mobile ChatGPT Tunnel */}
                <button
                  onClick={() => {
                    handleConnectChatGPT();
                    setShowMobileMenu(false);
                  }}
                  className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-xl transition-all text-left w-full ${isDark ? 'hover:bg-purple-500/10 border-white/5 text-white' : 'hover:bg-black/5 border-black/5 text-gray-800'}`}
                >
                  <div className="w-2 h-2 rounded-full bg-amber-500/80 shadow-[0_0_6px_#f59e0b]" />
                  <MessageSquare className="w-3.5 h-3.5 text-purple-400" />
                  ChatGPT Tunnel
                </button>

                {/* Mobile Mode Selector */}
                <div className="border-t border-white/5 my-0.5" />
                <div className="px-2 text-[8px] uppercase tracking-widest font-bold text-gray-500">Visualization Mode</div>
                {VISUALIZATION_MODES.map(mode => (
                  <button
                    key={mode.id}
                    onClick={() => { setGraphMode(mode.id); setShowMobileMenu(false); }}
                    className={`flex items-center gap-3 px-3 py-1.5 rounded-lg transition-all text-left cursor-pointer ${graphMode === mode.id
                      ? (isDark ? 'bg-white/10 text-white' : 'bg-black/10 text-black')
                      : (isDark ? 'text-gray-400 hover:text-white hover:bg-purple-500/10' : 'text-gray-500 hover:text-black hover:bg-black/5')
                      }`}
                  >
                    <div
                      className="w-2.5 h-2.5 rounded-full flex-shrink-0"
                      style={{ backgroundColor: mode.previewColor }}
                    />
                    <span className="text-[10px] font-bold uppercase tracking-wider">{mode.name}</span>
                  </button>
                ))}

                {/* Mobile Star */}
                <div className="border-t border-white/5 my-0.5" />
                <a
                  href="https://github.com/CodeGraphContext/CodeGraphContext"
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-xl transition-all ${isDark ? 'hover:bg-purple-500/10 border-white/5 text-white' : 'hover:bg-black/5 border-black/5 text-gray-850'}`}
                  onClick={() => setShowMobileMenu(false)}
                >
                  <Star className="w-3.5 h-3.5 text-yellow-400 fill-yellow-400" />
                  Star on GitHub
                </a>

                {/* Mobile Made By */}
                <div className="text-[9px] uppercase tracking-widest text-center mt-1 text-gray-500 py-1 border-t border-white/5">
                  Made by <a href="https://github.com/shashankss1205" target="_blank" rel="noopener noreferrer" className="text-purple-400 hover:text-purple-300 font-bold transition-colors">shashankss1205</a>
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </div>

        {/* Zoom Controls */}
        <div className="absolute top-6 left-6 z-[60] flex flex-col gap-4">
          <div className={`flex flex-col border backdrop-blur-xl rounded-2xl overflow-hidden shadow-2xl ${isDark ? 'bg-black/60 border-white/10' : 'bg-white/80 border-black/10'}`}>
            <button onClick={() => handleZoom(1.4)} className={`p-3 transition-colors ${isDark ? 'hover:bg-purple-500/20 text-gray-300 border-b border-white/5' : 'hover:bg-black/5 text-gray-600 border-b border-black/5'}`}><ZoomIn className="w-5 h-5" /></button>
            <button onClick={() => fgRef.current?.zoomToFit(600, 100)} className={`p-3 transition-colors ${isDark ? 'hover:bg-purple-500/20 text-gray-300 border-b border-white/5' : 'hover:bg-black/5 text-gray-600 border-b border-black/5'}`}><Maximize className="w-5 h-5" /></button>
            <button onClick={() => handleZoom(0.7)} className={`p-3 transition-colors ${isDark ? 'hover:bg-purple-500/20 text-gray-300' : 'hover:bg-black/5 text-gray-600'}`}><ZoomOut className="w-5 h-5" /></button>
          </div>

          <AnimatePresence>
            {selectedFile && (
              <motion.button
                initial={{ opacity: 0, scale: 0.9 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.9 }}
                onClick={() => onFileClick(null)}
                className="bg-red-500/20 hover:bg-red-500/40 text-red-400 border border-red-500/30 text-xs font-bold uppercase tracking-widest py-3 px-5 rounded-xl backdrop-blur-xl transition-all shadow-xl"
              >
                Clear Focus
              </motion.button>
            )}
          </AnimatePresence>
        </div>

        <div className="absolute top-20 left-1/2 -translate-x-1/2 z-[50] w-full flex justify-center px-4">
          <RepositorySummary graphData={data} isIndexed={true} />
        </div>

        {graphMode === 'city3d' ? (
          <>

            <ForceGraph3D
              ref={fgRef}
              graphData={city3dData}
              width={dimensions.width - effectiveSidebarW - effectiveCodePanelW}
              height={dimensions.height}
              backgroundColor={pal.canvasBg}
              nodeThreeObject={cityNodeThreeObject}
              nodeThreeObjectExtend={false}
              nodeLabel={(n: any) => `${n.type}: ${n.name}`}
              linkVisibility={false}
              onNodeClick={onGraphNodeClick}
              onBackgroundClick={() => onFileClick(null)}
              onNodeHover={setHoverNode}
              d3VelocityDecay={0.9}
              d3AlphaDecay={0.1}
              cooldownTicks={0}
              warmupTicks={0}
            />
            {/* Navigation controls overlay */}
            <div
              className="absolute bottom-6 right-6 z-[60] rounded-xl px-5 py-4 text-[11px] font-mono select-none pointer-events-none"
              style={{ backgroundColor: isDark ? 'rgba(0,0,0,0.75)' : 'rgba(255,255,255,0.85)', border: `1px solid ${pal.border}`, backdropFilter: 'blur(8px)' }}
            >
              <div className="text-[10px] font-black uppercase tracking-[0.15em] mb-3" style={{ color: pal.mutedText }}>Navigation Controls</div>
              {[
                ['Orbit / Look', 'L-Click Drag'],
                ['Zoom', 'Scroll'],
                ['Isolate Node', 'Click Building'],
                ['Reset View', 'Click Void'],
              ].map(([label, key]) => (
                <div key={label} className="flex items-center justify-between gap-6 py-[3px]">
                  <span style={{ color: pal.dimText }}>{label}</span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-bold" style={{ backgroundColor: isDark ? 'rgba(255,255,255,0.1)' : 'rgba(0,0,0,0.08)', color: pal.text }}>{key}</span>
                </div>
              ))}
            </div>
          </>
        ) : graphMode === 'graph3d' ? (
          <ForceGraph3D
            ref={fgRef}
            graphData={filteredData}
            width={dimensions.width - effectiveSidebarW - effectiveCodePanelW}
            height={dimensions.height}
            backgroundColor={pal.canvasBg}
            nodeThreeObject={graph3dNodeThreeObject}
            nodeLabel={(n: any) => {
              let label = `${n.type}: ${n.name}`;
              if (n.complexity) label += `\nComplexity: ${n.complexity}`;
              if (n.docstring) label += `\n\n${n.docstring.slice(0, 100)}${n.docstring.length > 100 ? '...' : ''}`;
              return label;
            }}
            linkColor={graph3dLinkColor}
            linkWidth={lineWidth * 0.5}
            linkOpacity={0.4}
            linkDirectionalParticles={filteredData.links.length > 500 ? 0 : 1}
            linkDirectionalParticleWidth={1.5}
            linkDirectionalParticleSpeed={0.004}
            onNodeClick={onGraphNodeClick}
            onBackgroundClick={() => onFileClick(null)}
            onNodeHover={setHoverNode}
            d3VelocityDecay={0.4}
            d3AlphaDecay={0.05}
            cooldownTicks={80}
          />
        ) : graphMode === 'mermaid' ? (
          <FlowchartSVG
            data={filteredData}
            width={dimensions.width - effectiveSidebarW - effectiveCodePanelW}
            height={dimensions.height}
            nodeColors={nodeColors}
            edgeColors={edgeColors}
            isDark={isDark}
          />
        ) : (
          <ForceGraph2D
            ref={fgRef}
            onEngineStop={() => setSimulationReady(true)}
            graphData={filteredData}
            width={dimensions.width - effectiveSidebarW - effectiveCodePanelW}
            height={dimensions.height}
            nodeLabel={(n: any) => {
              let label = `${n.type}: ${n.name}`;
              if (n.complexity) label += ` (Complexity: ${n.complexity})`;
              if (n.decorators?.length) label += `\n@${n.decorators.join('\n@')}`;
              if (n.docstring) label += `\n\n${n.docstring.slice(0, 150)}${n.docstring.length > 150 ? '...' : ''}`;
              return label;
            }}
            linkCurvature={graphMode === 'curvy' ? 0.25 : 0}
            linkColor={getLinkColor}
            linkWidth={
              graphMode === 'galaxy' ? 0.7
                : graphMode === 'neon' ? lineWidth * 1.2
                  : lineWidth
            }
            linkDirectionalParticles={
              graphMode === 'galaxy'
                ? 0
                : (l: any) => (focusSet ? (focusSet.links.has(l) ? 2 : 0) : (filteredData.links.length > 500 ? 0 : 1))
            }
            linkDirectionalParticleWidth={lineWidth * 1.5}
            linkDirectionalParticleSpeed={0.005}
            nodeCanvasObject={nodeCanvasObject}
            nodePointerAreaPaint={(node: any, color: string, ctx: any, globalScale: number) => {
              let hitSize = 0;
              if (graphMode === 'icon') {
                hitSize = Math.max(14 / globalScale, (node.val || 1) * 2);
              } else if (graphMode === 'classic' || graphMode === 'curvy') {
                const degree = degreeMap.get(node.id as any) || 0;
                hitSize = Math.max(3, Math.min(2 + Math.sqrt(degree) * 1.5, 15)) * nodeSize * graphAwareNodeScale * 1.5;
              } else {
                hitSize = (node.val || 1) * 0.8 * nodeSize * graphAwareNodeScale * 1.5;
              }

              ctx.fillStyle = color;
              ctx.beginPath();
              ctx.arc(node.x, node.y, hitSize, 0, 2 * Math.PI, false);
              ctx.fill();
            }}
            onNodeClick={onGraphNodeClick}
            onBackgroundClick={() => onFileClick(null)}
            onNodeHover={setHoverNode}
            d3VelocityDecay={0.4}
            d3AlphaDecay={0.05}
            cooldownTicks={50}
          />
        )}

        {/* Floating Controls Overlay (Bottom Right) */}
        {!showConfig && (
          <div
            className="absolute bottom-6 z-[60] flex flex-col gap-4 pointer-events-none items-end max-w-xs md:max-w-sm"
            style={{ right: (selectedFile && dimensions.width >= 768) ? codePanelWidth + 24 : 24 }}
          >
            {/* Legend Overlay */}
            <div
              className={`pointer-events-auto backdrop-blur-3xl border rounded-2xl shadow-2xl ${isDark ? 'bg-black/50 border-white/10' : 'bg-white/80 border-black/10'}`}
            >
              <div
                className={`flex items-center justify-between px-5 pt-4 ${legendCollapsed ? 'pb-4' : 'pb-2'} cursor-pointer transition-colors rounded-t-2xl ${isDark ? 'hover:bg-purple-500/10' : 'hover:bg-black/5'}`}
                onClick={() => setLegendCollapsed(v => !v)}
              >
                <p className="text-[10px] font-bold uppercase tracking-widest text-gray-500 flex items-center gap-2">
                  <span>Graph Legend</span>
                </p>
                <div className="flex items-center gap-2">
                  <span
                    className="text-purple-400/50 text-[10px] font-bold uppercase tracking-widest cursor-pointer"
                    onClick={(e) => {
                      e.stopPropagation();
                      setShowConfig(true);
                      setCollapsed(false);
                      setIsPathMode(false);
                    }}
                  >
                    Filters
                  </span>
                  <ChevronUp className={`w-3 h-3 text-gray-500 transition-transform ${legendCollapsed ? 'rotate-180' : ''}`} />
                </div>
              </div>
              {!legendCollapsed && (
                <div className="flex flex-wrap gap-x-5 gap-y-3 justify-end px-5 pb-4 max-w-lg">
                  {Object.keys(DEFAULT_NODE_COLORS).map(type => (
                    <div key={type} className="flex items-center gap-2">
                      {graphMode === 'icon' ? (
                        <span className="text-[12px]">{EMOJI_MAP[type] || '❓'}</span>
                      ) : (
                        <div className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: nodeColors[type], boxShadow: `0 0 8px ${nodeColors[type]}` }} />
                      )}
                      <span className={`text-[10px] font-bold uppercase tracking-widest ${visibleNodeTypes.has(type) ? (isDark ? 'text-gray-300' : 'text-gray-700') : 'text-gray-500 line-through'}`}>
                        {type}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* ── CODE VIEWER PANEL ── */}
      <AnimatePresence>
        {(selectedFile || selectedNode) && (
          <>
            {dimensions.width < 768 && (
              <div
                className="fixed inset-0 bg-black/60 backdrop-blur-sm z-[85]"
                onClick={() => onFileClick(null)}
              />
            )}
            <motion.div
              key="code-panel"
              initial={{ width: 0, opacity: 0 }}
              animate={{ width: dimensions.width < 768 ? Math.min(codePanelWidth, dimensions.width * 0.85) : codePanelWidth, opacity: 1 }}
              exit={{ width: 0, opacity: 0 }}
              transition={{ duration: 0.2 }}
              className={`h-full flex-shrink-0 flex z-[90] shadow-2xl overflow-hidden ${dimensions.width < 768 ? 'absolute right-0 top-0' : 'relative'}`}
              style={{ backgroundColor: pal.panelBg, borderLeft: `1px solid ${pal.border}` }}
            >
              {/* drag handle (left edge) */}
              {dimensions.width >= 768 && (
                <div
                  onMouseDown={onCodeDragStart}
                  className="absolute left-0 top-0 h-full w-1 cursor-col-resize z-[80] group flex items-center justify-center"
                >
                  <div className="w-0.5 h-full bg-white/5 group-hover:bg-purple-500/50 transition-colors duration-150" />
                </div>
              )}

              <div className="flex flex-col w-full overflow-hidden">
                {/* header */}
                <div className="flex items-center justify-between px-4 py-3 flex-shrink-0" style={{ borderBottom: `1px solid ${pal.border}` }}>
                  <div className="flex items-center gap-2 min-w-0">
                    <Code2 className="w-4 h-4 text-purple-400 flex-shrink-0" />
                    <span className="text-[13px] font-bold truncate" style={{ color: pal.text }}>
                      {selectedNode ? selectedNode.name : (selectedFile ? selectedFile.split('/').pop() : 'Details')}
                    </span>
                  </div>
                  <button
                    onClick={() => { onFileClick(null); setSelectedNode(null); }}
                    className={`p-1.5 rounded-lg transition-colors flex-shrink-0 ${isDark ? 'text-gray-500 hover:text-white hover:bg-purple-500/20' : 'text-gray-400 hover:text-black hover:bg-black/10'}`}
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                {/* path breadcrumb + tabs */}
                <div className="flex items-center gap-0 px-4 py-0 text-[10px] font-mono flex-shrink-0" style={{ borderBottom: `1px solid ${pal.border}` }}>
                  <span className="text-gray-500 truncate flex-1 py-1.5">{selectedFile || (selectedNode && selectedNode.type)}</span>
                  <div className="flex ml-2 flex-shrink-0">
                    <button
                      onClick={() => setCodePanelTab('code')}
                      className={`px-3 py-1.5 text-[10px] font-bold uppercase tracking-widest transition-colors ${codePanelTab === 'code' ? 'text-purple-400 border-b-2 border-purple-400' : (isDark ? 'text-gray-500 hover:text-gray-300' : 'text-gray-400 hover:text-gray-600')}`}
                    >
                      Code
                    </button>
                    <button
                      onClick={() => setCodePanelTab('entities')}
                      className={`px-3 py-1.5 text-[10px] font-bold uppercase tracking-widest transition-colors ${codePanelTab === 'entities' ? 'text-purple-400 border-b-2 border-purple-400' : (isDark ? 'text-gray-500 hover:text-gray-300' : 'text-gray-400 hover:text-gray-600')}`}
                    >
                      Entities
                    </button>
                    <button
                      onClick={() => setCodePanelTab('architecture')}
                      className={`px-3 py-1.5 text-[10px] font-bold uppercase tracking-widest transition-colors ${codePanelTab === 'architecture' ? 'text-purple-400 border-b-2 border-purple-400' : (isDark ? 'text-gray-500 hover:text-gray-300' : 'text-gray-400 hover:text-gray-600')}`}
                    >
                      Architecture
                    </button>
                  </div>
                </div>

                {/* body */}
                <div ref={codeBodyRef} className="flex-1 overflow-auto custom-scrollbar">
                  {codePanelTab === 'code' ? (
                    codeContent !== null ? (
                      <pre className={`p-4 text-[12px] leading-[1.65] font-mono whitespace-pre overflow-x-auto ${isDark ? 'text-gray-300' : 'text-gray-800'}`}>
                        {codeContent.split('\n').map((line, i) => {
                          const lineNum = i + 1;
                          const isHL = highlightLine === lineNum;
                          return (
                            <div
                              key={i}
                              data-line={lineNum}
                              className={`flex ${isHL ? (isDark ? 'bg-yellow-400/10' : 'bg-yellow-300/20') : (isDark ? 'hover:bg-white/[0.03]' : 'hover:bg-black/[0.03]')}`}
                            >
                              <span className={`inline-block w-10 text-right pr-4 select-none flex-shrink-0 ${isHL ? 'text-yellow-400 font-bold' : (isDark ? 'text-gray-600' : 'text-gray-400')}`}>{lineNum}</span>
                              <span>{line || ' '}</span>
                            </div>
                          );
                        })}
                      </pre>
                    ) : (
                      <div className="flex flex-col items-center justify-center h-40 text-gray-500 text-[12px]">
                        <p>{codeError || 'No source available'}</p>
                      </div>
                    )
                  ) : codePanelTab === 'architecture' ? (
                    <div className="p-4 space-y-4">
                      {!selectedNode ? (
                        <div className="flex items-center justify-center h-40 text-gray-500 text-xs">
                          Select a specific class, function, or module in the graph to view its architecture details.
                        </div>
                      ) : nodeSummary ? (
                        <>
                          <div className={`p-4 rounded-xl ${isDark ? 'bg-black/20 border border-white/5' : 'bg-gray-50 border border-black/5'}`}>
                            <h3 className="text-[10px] font-black uppercase tracking-widest mb-2 text-purple-400">Component Role</h3>
                            <p className={`text-sm leading-relaxed ${isDark ? 'text-gray-300' : 'text-gray-700'}`}>{nodeSummary.description}</p>
                          </div>

                          <div className={`p-4 rounded-xl ${isDark ? 'bg-black/20 border border-white/5' : 'bg-gray-50 border border-black/5'}`}>
                            <h3 className="text-[10px] font-black uppercase tracking-widest mb-2 text-blue-400">Architecture Position</h3>
                            <p className={`text-sm leading-relaxed ${isDark ? 'text-gray-300' : 'text-gray-700'}`}>{nodeSummary.architecturePosition}</p>
                          </div>

                          <div className={`p-4 rounded-xl ${isDark ? 'bg-black/20 border border-white/5' : 'bg-gray-50 border border-black/5'}`}>
                            <h3 className="text-[10px] font-black uppercase tracking-widest mb-2 text-amber-400">Dependency Impact</h3>
                            <p className={`text-sm leading-relaxed ${isDark ? 'text-gray-300' : 'text-gray-700'}`}>{nodeSummary.dependencyImpact}</p>
                            <div className={`flex gap-6 mt-3 pt-3 border-t ${isDark ? 'border-white/10' : 'border-black/5'}`}>
                              <div><span className="text-[10px] uppercase font-bold tracking-wider text-gray-500 block mb-1">Incoming</span><span className={`font-mono text-sm ${isDark ? 'text-white' : 'text-black'}`}>{nodeSummary.incomingCount}</span></div>
                              <div><span className="text-[10px] uppercase font-bold tracking-wider text-gray-500 block mb-1">Outgoing</span><span className={`font-mono text-sm ${isDark ? 'text-white' : 'text-black'}`}>{nodeSummary.outgoingCount}</span></div>
                            </div>
                          </div>
                        </>
                      ) : (
                        <div className="flex items-center justify-center h-40 text-gray-500 text-xs">
                          Loading architecture...
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="p-4">
                      <div className="space-y-1">
                        {fileEntities.map((n: any) => {
                          const lineNum = n.line_number ?? n.properties?.line_number;
                          return (
                            <>
                              <div
                                key={n.id}
                                onClick={() => { if (lineNum && codeContent) { setHighlightLine(Number(lineNum)); setCodePanelTab('code'); } }}
                                className={`flex items-center gap-2 py-1.5 px-2 rounded-lg ${isDark ? 'hover:bg-purple-500/10' : 'hover:bg-black/5'} ${lineNum && codeContent ? 'cursor-pointer' : ''}`}
                              >
                                {graphMode === 'icon' ? (
                                  <span className="text-[14px] flex-shrink-0">{EMOJI_MAP[n.type] || '❓'}</span>
                                ) : (
                                  <div className="w-2 h-2 rounded-full flex-shrink-0" style={{ backgroundColor: nodeColors[n.type] || '#78909c' }} />
                                )}
                                <span className="text-[12px] font-medium truncate" style={{ color: pal.textSecondary }}>{n.name}</span>
                                <div className="flex items-center gap-1.5 ml-auto flex-shrink-0">
                                  {n.complexity && (
                                    <span className={`text-[9px] font-bold px-1.5 py-0.5 rounded ${n.complexity > 10 ? 'bg-red-500/10 text-red-400' : 'bg-green-500/10 text-green-400'}`}>
                                      C:{n.complexity}
                                    </span>
                                  )}
                                  <span className="text-[9px] uppercase tracking-wider" style={{ color: pal.dimText }}>
                                    {n.type}{lineNum ? `:${lineNum}` : ''}
                                  </span>
                                </div>
                              </div>
                              {n.decorators?.length > 0 && (
                                <div className="flex flex-wrap gap-1 mt-1 px-2">
                                  {n.decorators.map((d: string, i: number) => (
                                    <span key={i} className="text-[8px] px-1 py-0.5 rounded bg-purple-500/10 text-purple-400 font-mono">@{d.replace(/^@/, '')}</span>
                                  ))}
                                </div>
                              )}
                              {n.docstring && (
                                <div className="mt-1 px-2 text-[9px] text-gray-500 line-clamp-2 italic">
                                  "{n.docstring}"
                                </div>
                              )}
                            </>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>

                {/* footer */}
                <div className={`px-4 py-2 text-[10px] text-gray-500 uppercase tracking-widest font-black flex-shrink-0 ${isDark ? 'border-t border-white/5 bg-black/40' : 'border-t border-black/5 bg-gray-50'}`}>
                  {fileEntities.length} entities
                </div>
              </div>
            </motion.div>
          </>
        )}
      </AnimatePresence>

      {/* ── PUBLISH MODAL ── */}
      <AnimatePresence>
        {showPublishModal && (
          <div className="fixed inset-0 z-[110] flex items-center justify-center p-4">
            {/* Backdrop */}
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              onClick={() => !isPublishing && setShowPublishModal(false)}
              className="absolute inset-0 bg-black/60 backdrop-blur-md"
            />

            {/* Dialog Panel */}
            <motion.div
              initial={{ opacity: 0, scale: 0.95, y: 10 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.95, y: 10 }}
              className={`relative w-full max-w-md p-6 rounded-3xl shadow-2xl border backdrop-blur-2xl overflow-hidden ${isDark
                  ? "bg-zinc-950/80 border-zinc-800 text-white"
                  : "bg-white/90 border-zinc-200 text-zinc-900"
                }`}
            >
              {/* Subtle top glow bar */}
              <div className="absolute top-0 left-0 right-0 h-1 bg-white" />

              <div className="flex justify-between items-start mb-6">
                <div>
                  <h3 className="text-lg font-bold tracking-tight">Publish Code Graph</h3>
                  <p className={`text-xs mt-1 ${isDark ? "text-zinc-400" : "text-zinc-500"}`}>
                    Register this bundle in the public search index.
                  </p>
                </div>
                <button
                  disabled={isPublishing}
                  onClick={() => setShowPublishModal(false)}
                  className={`p-1.5 rounded-full transition-colors ${isDark ? "hover:bg-purple-500/20 text-zinc-400 hover:text-white" : "hover:bg-zinc-100 text-zinc-500 hover:text-zinc-950"
                    }`}
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <form onSubmit={handlePublishSubmit} className="space-y-4">
                <div className="space-y-1.5">
                  <label className="text-[10px] uppercase font-bold tracking-wider text-zinc-400 block">
                    GitHub Repository
                  </label>
                  <input
                    type="text"
                    required
                    disabled={isPublishing}
                    value={publishRepo}
                    onChange={(e) => setPublishRepo(e.target.value)}
                    placeholder="e.g. owner/repository"
                    className={`w-full px-3 py-2 text-sm rounded-xl border focus:outline-none focus:ring-2 focus:ring-purple-500 transition-all ${isDark
                        ? "bg-zinc-900 border-zinc-800 text-white placeholder-zinc-600 focus:border-zinc-700"
                        : "bg-zinc-50 border-zinc-200 text-zinc-950 placeholder-zinc-400 focus:border-zinc-300"
                      }`}
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="text-[10px] uppercase font-bold tracking-wider text-zinc-400 block">
                    Version
                  </label>
                  <input
                    type="text"
                    required
                    disabled={isPublishing}
                    value={publishVersion}
                    onChange={(e) => setPublishVersion(e.target.value)}
                    placeholder="e.g. 1.0.0"
                    className={`w-full px-3 py-2 text-sm rounded-xl border focus:outline-none focus:ring-2 focus:ring-purple-500 transition-all ${isDark
                        ? "bg-zinc-900 border-zinc-800 text-white placeholder-zinc-600 focus:border-zinc-700"
                        : "bg-zinc-50 border-zinc-200 text-zinc-950 placeholder-zinc-400 focus:border-zinc-300"
                      }`}
                  />
                </div>

                <div className="pt-4 flex gap-3">
                  <Button
                    type="button"
                    disabled={isPublishing}
                    variant="outline"
                    onClick={() => setShowPublishModal(false)}
                    className="w-full rounded-xl"
                  >
                    Cancel
                  </Button>
                  <Button
                    type="submit"
                    disabled={isPublishing}
                    className="w-full rounded-xl bg-purple-600 text-white hover:bg-purple-500 shadow-[0_0_15px_rgba(168,85,247,0.4)]"
                  >
                    {isPublishing ? (
                      <span className="flex items-center justify-center gap-2">
                        <span className="w-3.5 h-3.5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                        Publishing...
                      </span>
                    ) : (
                      "Publish"
                    )}
                  </Button>
                </div>
              </form>
            </motion.div>
          </div>
        )}
      </AnimatePresence>

      {/* ── CHATGPT CONNECTION INSTRUCTION MODAL ── */}
      <AnimatePresence>
        {showChatGPTModal && (
          <div className="fixed inset-0 z-[110] flex items-center justify-center p-4">
            {/* Backdrop */}
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              onClick={() => setShowChatGPTModal(false)}
              className="absolute inset-0 bg-black/60 backdrop-blur-md"
            />

            {/* Dialog Panel */}
            <motion.div
              initial={{ opacity: 0, scale: 0.95, y: 10 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.95, y: 10 }}
              className={`relative w-full max-w-md p-6 rounded-3xl shadow-2xl border backdrop-blur-2xl overflow-hidden ${isDark
                  ? "bg-zinc-950/80 border-zinc-800 text-white"
                  : "bg-white/90 border-zinc-200 text-zinc-900"
                }`}
            >
              {/* Subtle top glow bar */}
              <div className="absolute top-0 left-0 right-0 h-1 bg-white" />

              <div className="flex justify-between items-start mb-6">
                <div>
                  <h3 className="text-lg font-bold tracking-tight flex items-center gap-2">
                    <MessageSquare className="w-5 h-5 text-purple-400" />
                    Connect to ChatGPT GPT
                  </h3>
                  <p className={`text-xs mt-1 ${isDark ? "text-zinc-400" : "text-zinc-500"}`}>
                    To link ChatGPT to this browser tunnel, you need to paste a setup prompt.
                  </p>
                </div>
                <button
                  onClick={() => setShowChatGPTModal(false)}
                  className={`p-1.5 rounded-full transition-colors ${isDark ? "hover:bg-purple-500/20 text-zinc-400 hover:text-white" : "hover:bg-zinc-100 text-zinc-500 hover:text-zinc-950"
                    }`}
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="space-y-4">
                <div className="space-y-1.5">
                  <label className="text-[10px] uppercase font-bold tracking-wider text-zinc-400 block">
                    Connection Prompt (Auto-copied on Launch)
                  </label>
                  <div className={`relative p-3 rounded-xl border font-mono text-xs flex justify-between items-center ${isDark ? "bg-zinc-900/60 border-zinc-800 text-zinc-300" : "bg-zinc-50 border-zinc-200 text-zinc-700"
                    }`}>
                    <span className="select-all break-all pr-8">{chatgptPreFillPrompt}</span>
                    <button
                      onClick={() => {
                        navigator.clipboard.writeText(chatgptPreFillPrompt);
                        toast.success("Prompt copied to clipboard!", { icon: "📋" });
                      }}
                      className={`absolute right-2 p-1.5 rounded-lg transition-colors ${isDark ? "hover:bg-purple-500/10 text-zinc-400 hover:text-white" : "hover:bg-zinc-200 text-zinc-600 hover:text-zinc-900"
                        }`}
                      title="Copy prompt to clipboard"
                    >
                      <Copy className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                <div className={`p-3 rounded-xl border text-xs leading-relaxed ${isDark ? "bg-amber-950/20 border-amber-900/40 text-amber-300" : "bg-amber-50 border-amber-200/60 text-amber-800"
                  }`}>
                  <p className="font-semibold mb-1">💡 Important Instruction:</p>
                  <p>When the ChatGPT window loads, click on the chat box, press <kbd className="px-1 py-0.5 rounded border border-current font-sans text-[10px]">Ctrl+V</kbd> (or <kbd className="px-1 py-0.5 rounded border border-current font-sans text-[10px]">Cmd+V</kbd>) to paste the copied prompt, and hit enter!</p>
                </div>

                <div className="pt-2 flex gap-3">
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => setShowChatGPTModal(false)}
                    className="w-full rounded-xl"
                  >
                    Cancel
                  </Button>
                  <Button
                    type="button"
                    onClick={handleCopyAndLaunchChatGPT}
                    className="w-full rounded-xl bg-purple-600 text-white hover:bg-purple-500 shadow-[0_0_15px_rgba(168,85,247,0.4)] flex items-center justify-center gap-2"
                  >
                    Copy & Open ChatGPT
                  </Button>
                </div>
              </div>
            </motion.div>
          </div>
        )}
      </AnimatePresence>

      {/* Already Pre-indexed Bundle Warning Dialog */}
      <AlertDialog open={showWarningAlert} onOpenChange={setShowWarningAlert}>
        <AlertDialogContent className="bg-zinc-950 border border-zinc-800 text-zinc-100 max-w-md rounded-3xl shadow-2xl p-6 relative overflow-hidden backdrop-blur-2xl">
          {/* Subtle top glow bar */}
          <div className="absolute top-0 left-0 right-0 h-1 bg-white" />

          <AlertDialogHeader>
            <AlertDialogTitle className="text-lg font-bold tracking-tight text-white flex items-center gap-2">
              <span className="text-amber-500">⚡</span> Pre-indexed Bundle Exists
            </AlertDialogTitle>
            <AlertDialogDescription className="text-zinc-400 text-sm mt-2 leading-relaxed">
              A pre-indexed bundle for <span className="font-semibold text-purple-400 font-mono">{publishRepo}</span> at this exact commit (<span className="font-mono bg-white/5 px-1 py-0.5 rounded text-xs text-amber-300">{data.metadata?.commit?.substring(0, 7) || "latest"}</span>) already exists in the manifest registry.
              <br /><br />
              Publishing again is redundant. Are you sure you want to force overwrite or republish?
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter className="mt-6 flex flex-col sm:flex-row gap-3">
            <AlertDialogCancel className="w-full sm:w-auto rounded-xl bg-zinc-900 border-zinc-800 text-zinc-300 hover:bg-zinc-800 hover:text-white transition-colors">
              Cancel
            </AlertDialogCancel>
            <AlertDialogAction
              onClick={async () => {
                setShowWarningAlert(false);
                await executePublishFlow();
              }}
              className="w-full sm:w-auto rounded-xl bg-purple-600 text-white hover:bg-purple-500 shadow-[0_0_15px_rgba(168,85,247,0.4)] font-semibold"
            >
              Force Publish
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </motion.div>
  );
}
