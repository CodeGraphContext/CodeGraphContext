import ForceGraph2D from "react-force-graph-2d";
import ForceGraph3D from "react-force-graph-3d";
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
  Download, UploadCloud, Menu, MessageSquare, Copy,
  Flame, AlertTriangle, Ghost, Sparkles, GitPullRequest, ShieldAlert, Target, Lightbulb
} from "lucide-react";
import { diagramName } from "../lib/pr-traces";
import { fetchPRSource } from "../lib/pr-github";
import { computePRInsights } from "../lib/pr-insights";
import { motion, AnimatePresence } from "framer-motion";
import { useTheme } from "next-themes";
import FlowchartSVG from "./FlowchartSVG";
import { packageCgcBundle, downloadBlob, publishCgcBundle } from "../lib/cgc-exporter";
import { toast } from "sonner";
import { getOrCreateSessionId } from "../lib/utils";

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
// ForceGraph parses string tooltips as HTML, including user-controlled filenames.
function nodeTooltip(node: { type: string; name: string }) {
  const label = document.createElement("span");
  label.textContent = `${node.type}: ${node.name}`;
  return label.innerHTML;
}

const callColors = { Changed: '#ffbf75', Unchanged: '#94bcff', Test: '#56e4bc' };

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

export default function PRReviewer({ data: rawData, onClose }: { data: any, onClose: () => void }) {
  const { theme, setTheme } = useTheme();
  const isDark = theme !== 'light';
  const pal = isDark ? PALETTE.dark : PALETTE.light;

  const data = useMemo(() => ({
    ...rawData,
    nodes: (rawData?.nodes || []).map((node: any) => ({
      ...node,
      name: getNodeDisplayName(node),
    })),
    // The force simulation replaces endpoint IDs with node references.
    links: (rawData?.links || []).map(link => ({ ...link })),
    metadata: { ...rawData.metadata, branch: rawData.metadata.sourceBranch },
    files: rawData?.files || [],
  }), [rawData]);

  const fgRef = useRef<any>();
  const callGraph = !!data.metadata.callGraph;
  const returnText = callGraph ? "Back to blast radius" : "Back to change map";
  const fitPending = useRef(true);
  const placedLabels = useRef<{ x: number; y: number; halfWidth: number }[]>([]);
  const [dimensions, setDimensions] = useState({ width: window.innerWidth, height: window.innerHeight });
  const [hoverNode, setHoverNode] = useState<any>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [selectedNode, setSelectedNode] = useState<any>(null);
  const [focusSet, setFocusSet] = useState<{ nodes: Set<any>, links: Set<any> } | null>(null);

  // PR Reviewer states
  const [sidebarTab, setSidebarTab] = useState<'pr' | 'tree' | 'path' | 'config'>('pr');
  const isPathMode = sidebarTab === 'path';
  const showConfig = sidebarTab === 'config';

  const [prComments, setPrComments] = useState<Record<string, { author: string; time: string; text: string }[]>>({});
  const [newCommentText, setNewCommentText] = useState("");

  const notesFor = (nodeId: string, notes = prComments) => Array.isArray(notes[nodeId]) ? notes[nodeId] : [];
  const handleAddComment = (nodeId: string) => {
    if (!newCommentText.trim()) return;
    const comment = {
      author: "you",
      time: "just now",
      text: newCommentText.trim()
    };
    setPrComments(prev => ({
      ...prev,
      [nodeId]: [...notesFor(nodeId, prev), comment]
    }));
    setNewCommentText("");
    toast.success("Review note saved locally");
  };

  // Publish and Export parameters
  const { owner, repo } = useParams();
  const defaultRepoName = data.metadata?.repo || (owner && repo ? `${owner}/${repo}` : "");
  const [showPublishModal, setShowPublishModal] = useState(false);
  const [showChatGPTModal, setShowChatGPTModal] = useState(false);
  const [publishRepo, setPublishRepo] = useState("");
  const [publishVersion, setPublishVersion] = useState("1.0.0");
  const [isPublishing, setIsPublishing] = useState(false);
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

  const handlePublishSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!publishRepo || !publishRepo.includes("/")) {
      toast.error("Invalid repository name. Expected 'owner/repo' format.");
      return;
    }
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

  // Path traversal states - pathSource, pathTarget, pathError are stateful
  const [pathSource, setPathSource] = useState<any>(null);
  const [pathTarget, setPathTarget] = useState<any>(null);
  const [pathError, setPathError] = useState<string | null>(null);

  // Code viewer state
  const [codeContent, setCodeContent] = useState<string | null>(null);
  const [codeError, setCodeError] = useState<string | null>(null);
  const [codePanelWidth, setCodePanelWidth] = useState(420);
  const [codePanelTab, setCodePanelTab] = useState<'code' | 'entities' | 'review'>('review');
  const [highlightLine, setHighlightLine] = useState<number | null>(null);
  const isCodeResizing = useRef(false);
  const codeResizeStartX = useRef(0);
  const codeResizeStartW = useRef(420);
  const codeBodyRef = useRef<HTMLDivElement>(null);

  // Legend collapsible state
  const [legendCollapsed, setLegendCollapsed] = useState(() => window.innerWidth < 1024);

  const prInsights = useMemo(() => data.metadata.callGraph || data.nodes.every(n => n.type === "File")
    ? null : computePRInsights(data), [data]);

  // LEGEND & CONFIG STATE
  const [nodeColors, setNodeColors] = useState(DEFAULT_NODE_COLORS);
  const [edgeColors, setEdgeColors] = useState(DEFAULT_EDGE_COLORS);
  const [visibleNodeTypes, setVisibleNodeTypes] = useState<Set<string>>(() => {
    const all = new Set(Object.keys(DEFAULT_NODE_COLORS));
    all.delete('Variable');
    all.delete('Parameter');
    return all;
  });
  const [lineWidth, setLineWidth] = useState(callGraph ? 1.25 : 0.24);
  const [nodeSize, setNodeSize] = useState(3.0);
  const [graphMode, setGraphMode] = useState<VisualizationMode>('classic');
  const [showModeMenu, setShowModeMenu] = useState(false);
  const modeMenuRef = useRef<HTMLDivElement>(null);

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
    const fg = fgRef.current;
    if (fg) {
      const chargeForce = fg.d3Force('charge');
      if (chargeForce) {
        chargeForce.strength(-350);
      }
      const linkForce = fg.d3Force('link');
      if (linkForce) {
        linkForce.distance(120);
      }
      fg.d3ReheatSimulation();
    }
  }, [filteredData]);

  const nodeCanvasObject = useCallback((node: any, ctx: any, globalScale: number) => {
    if (!visibleNodeTypes.has(node.type)) return;
    if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return;

    const isHovered = hoverNode && node.id === hoverNode.id;
    const isFocused = focusSet ? focusSet.nodes.has(node.id) : true;
    
    // Determine base color based on PR properties
    let baseColor = nodeColors[node.type] || nodeColors.Other;
    if (callGraph) {
      baseColor = node.isTest ? callColors.Test : node.prZone === 'direct' ? callColors.Changed : callColors.Unchanged;
    } else if (node.isOrphan) {
      baseColor = '#6b7280'; // grey/muted
    } else if (node.prZone === 'direct') {
      baseColor = node.status === 'added' ? '#22c55e' : '#ef4444'; // green or red/orange
    } else if (node.prZone === 'primary') {
      baseColor = '#f97316'; // orange
    } else if (node.prZone === 'secondary') {
      baseColor = '#eab308'; // yellow
    } else {
      // Unchanged node colors: desaturate/slate
      baseColor = isDark ? '#334155' : '#cbd5e1';
    }

    // Determine radius (scale with complexity delta if present)
    let radius = node.val * 0.8 * nodeSize * graphAwareNodeScale;
    if (node.complexityDelta) {
      radius = radius * (1 + Math.log1p(node.complexityDelta) / 2);
    }
    const opacity = isFocused ? (isHovered ? 1 : 0.9) : 0.05;
    const isMassive = filteredData.nodes.length > 3000;

    if (!Number.isFinite(radius)) return;

    if (isMassive && !isFocused && !isHovered) {
      ctx.fillStyle = getRGBA(baseColor, opacity);
      ctx.fillRect(node.x - radius, node.y - radius, radius * 2, radius * 2);
      return;
    }

    // High File Churn Glow Effect
    if (node.fileChurn && node.fileChurn > 50 && isFocused) {
      ctx.save();
      ctx.shadowColor = baseColor;
      ctx.shadowBlur = 15;
      ctx.beginPath();
      ctx.arc(node.x, node.y, radius * 1.2, 0, 2 * Math.PI, false);
      ctx.fillStyle = getRGBA(baseColor, 0.25);
      ctx.fill();
      ctx.restore();
    }

    if (node.isOrphan) {
      // Draw a desaturated circle as background
      ctx.beginPath();
      ctx.arc(node.x, node.y, radius, 0, 2 * Math.PI, false);
      ctx.fillStyle = isDark ? '#1e293b' : '#e2e8f0';
      ctx.strokeStyle = '#64748b';
      ctx.lineWidth = 1;
      ctx.fill();
      ctx.stroke();

      // Draw ghost emoji
      ctx.save();
      const emojiSize = radius * 1.3;
      ctx.font = `${emojiSize}px serif`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('👻', node.x, node.y);
      ctx.restore();
    } else {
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
          if (isHovered || (selectedFile && node.file === selectedFile && node.type === 'File')) {
            ctx.beginPath();
            ctx.arc(node.x, node.y, radius * (isHovered ? 2.5 : 2.0), 0, 2 * Math.PI, false);
            ctx.fillStyle = getRGBA(baseColor, isHovered ? (isFocused ? 0.3 : 0.1) : 0.1);
            ctx.fill();
          }
          ctx.beginPath();
          ctx.arc(node.x, node.y, radius, 0, 2 * Math.PI, false);
          ctx.fillStyle = isFocused ? baseColor : getRGBA(baseColor, opacity);
          ctx.fill();
          break;
        }
      }
    }

    // Dashed border for altered API Signatures
    if (node.signatureChanged && isFocused) {
      ctx.save();
      ctx.strokeStyle = baseColor;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.arc(node.x, node.y, radius + 3, 0, 2 * Math.PI, false);
      ctx.stroke();
      ctx.restore();
    }

    // In the overview, prioritize edits and hubs. Keep names legible in screen pixels.
    if (callGraph && isFocused && graphMode === 'classic') {
      const prominent = node.prZone === 'direct' || (degreeMap.get(node.id) || 0) >= 4;
      if (!isHovered && globalScale < 1.3 && (!prominent || placedLabels.current.length >= 10)) return;
      const rawName = diagramName(node.name);
      const text = rawName.length > 24 ? rawName.slice(0, 21) + '…' : rawName;
      const x = node.x * globalScale, y = (node.y + radius) * globalScale + 13;
      ctx.save();
      ctx.scale(1 / globalScale, 1 / globalScale);
      ctx.font = '600 11px monospace';
      const halfWidth = ctx.measureText(text).width / 2 + 5;
      const overlaps = placedLabels.current.some(p => Math.abs(p.y-y) < 21 && Math.abs(p.x-x) < halfWidth + p.halfWidth);
      if (isHovered || (!overlaps && placedLabels.current.length < 80)) {
        placedLabels.current.push({ x, y, halfWidth });
        ctx.fillStyle = isDark ? '#0b1220ee' : '#ffffffee';
        ctx.fillRect(x-halfWidth, y-9, halfWidth*2, 18);
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillStyle = isDark ? baseColor : '#0f172a';
        ctx.fillText(text, x, y);
      }
      ctx.restore();
      return;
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
  }, [callGraph, filteredData.nodes.length, focusSet, graphAwareNodeScale, hoverNode, nodeColors, nodeSize, selectedFile, visibleNodeTypes, graphMode, degreeMap, pal, isDark]);

  const cityNodeThreeObject = useCallback((node: any) => {
    if (!visibleNodeTypes.has(node.type)) return new THREE.Object3D();
    // Directories and Repository are represented by platforms, not buildings
    if (node.type === 'Directory' || node.type === 'Repository') return new THREE.Object3D();

    const color = nodeColors[node.type] || nodeColors.Other;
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
  }, [nodeColors, nodeSize, degreeMap, visibleNodeTypes]);

  const graph3dNodeThreeObject = useCallback((node: any) => {
    if (!visibleNodeTypes.has(node.type)) return new THREE.Object3D();

    const color = nodeColors[node.type] || nodeColors.Other;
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
  }, [nodeColors, nodeSize, degreeMap, visibleNodeTypes]);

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

  useEffect(() => {
    const content = data.fileContents?.[selectedFile];
    setCodeContent(typeof content === "string" ? content : null);
    setCodeError(null);
    if (!selectedFile || codePanelTab !== "code" || typeof content === "string" || data.metadata.source !== "github") return;
    const controller = new AbortController();
    setCodeError("Loading source…");
    fetchPRSource(data, selectedFile, controller.signal).then(text => {
      if (!controller.signal.aborted) setCodeContent(text);
    }).catch(error => {
      if (!controller.signal.aborted) setCodeError(error.message || "Source unavailable");
    });
    return () => controller.abort();
  }, [data, selectedFile, codePanelTab]);

  const buildNodeFocus = useCallback((nodeId: any) => {
    const nodesInFocus = new Set<any>();
    const linksInFocus = new Set<any>();
    nodesInFocus.add(nodeId);

    data.links.forEach((l: any) => {
      const sId = typeof l.source === "object" ? l.source.id : l.source;
      const tId = typeof l.target === "object" ? l.target.id : l.target;
      if (sId === nodeId || tId === nodeId) {
        nodesInFocus.add(sId);
        nodesInFocus.add(tId);
        linksInFocus.add(l);
      }
    });

    return { nodes: nodesInFocus, links: linksInFocus };
  }, [data.links]);

  const openNodeInPanel = useCallback((node: any) => {
    if (!node?.file) return;
    setSelectedNode(node);
    setSelectedFile(node.file);
    setCodePanelTab(callGraph && !node.gitDiff ? "code" : "review");
    setHighlightLine(node.line_number ? Number(node.line_number) : null);
  }, [callGraph]);

  const handleHighlightNode = useCallback((nodeId: string) => {
    const node = data.nodes.find((n: any) => n.id === nodeId);
    if (!node) return;
    openNodeInPanel(node);
    setFocusSet(buildNodeFocus(nodeId));
    if (fgRef.current?.centerAt && typeof node.x === "number" && typeof node.y === "number") {
      fgRef.current.centerAt(node.x, node.y, 800);
      fgRef.current.zoom(2.5, 800);
    }
  }, [data.nodes, buildNodeFocus, openNodeInPanel]);

  const handleHighlightPath = useCallback((sourceId: string, targetId: string) => {
    const sourceNode = data.nodes.find((n: any) => n.id === sourceId);
    if (sourceNode) {
      openNodeInPanel(sourceNode);
    }

    const adj = new Map<any, Set<any>>();
    const edgeMap = new Map<string, any>();
    for (const link of data.links) {
      const u = typeof link.source === "object" ? link.source.id : link.source;
      const v = typeof link.target === "object" ? link.target.id : link.target;
      if (!adj.has(u)) adj.set(u, new Set());
      if (!adj.has(v)) adj.set(v, new Set());
      adj.get(u)!.add(v);
      adj.get(v)!.add(u);
      edgeMap.set(`${u}-${v}`, link);
      edgeMap.set(`${v}-${u}`, link);
    }

    const queue: any[] = [sourceId];
    const visited = new Set<any>([sourceId]);
    const parent = new Map<any, any>();
    let found = false;

    while (queue.length > 0) {
      const curr = queue.shift()!;
      if (curr === targetId) {
        found = true;
        break;
      }
      for (const nxt of adj.get(curr) || []) {
        if (!visited.has(nxt)) {
          visited.add(nxt);
          parent.set(nxt, curr);
          queue.push(nxt);
        }
      }
    }

    if (!found) {
      setFocusSet(buildNodeFocus(sourceId));
      return;
    }

    const pathNodes = new Set<any>();
    const pathLinks = new Set<any>();
    let curr = targetId;
    pathNodes.add(curr);
    while (curr !== sourceId) {
      const p = parent.get(curr);
      pathNodes.add(p);
      const link = edgeMap.get(`${p}-${curr}`);
      if (link) pathLinks.add(link);
      curr = p;
    }
    setFocusSet({ nodes: pathNodes, links: pathLinks });
  }, [data.links, data.nodes, buildNodeFocus, openNodeInPanel]);

  const onFileClick = (path: string | null, targetLine?: number) => {
    if (!path) {
      setSelectedFile(null);
      setSelectedNode(null);
      setFocusSet(null);
      setCodeContent(null);
      setCodeError(null);
      setHighlightLine(null);
      return;
    }

    setHighlightLine(targetLine || null);

    if (path !== selectedFile) {
      setSelectedFile(path);
      const first = data.nodes.find(n => n.file === path && n.gitDiff);
      setSelectedNode(first ?? data.nodes.find(n => n.file === path) ?? null);
      setCodePanelTab(first || (data.metadata.source === "github" && !data.metadata.callGraph) ? "review" : "code");
    } else if (targetLine) {
      setCodePanelTab('code');
      setTimeout(() => {
        const el = codeBodyRef.current?.querySelector(`[data-line="${targetLine}"]`);
        el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }, 100);
    }

    const fileNode = data.nodes.find((n: any) => n.file === path && n.type === 'File');
    if (fileNode) {
      if (fgRef.current?.centerAt) {
        fgRef.current.centerAt(fileNode.x, fileNode.y, 800);
        fgRef.current.zoom(2.5, 800);
      }

      setFocusSet(buildNodeFocus(fileNode.id));
    } else {
      const fileNodes = data.nodes.filter((n: any) => n.file === path);
      if (fileNodes.length > 0) {
        const focusNodes = new Set<any>();
        const focusLinks = new Set<any>();
        for (const fn of fileNodes) {
          focusNodes.add(fn.id);
          data.links.forEach((l: any) => {
            const sId = typeof l.source === "object" ? l.source.id : l.source;
            const tId = typeof l.target === "object" ? l.target.id : l.target;
            if (sId === fn.id || tId === fn.id) {
              focusNodes.add(sId);
              focusNodes.add(tId);
              focusLinks.add(l);
            }
          });
        }
        setFocusSet({ nodes: focusNodes, links: focusLinks });
      }
    }
  };

  const onGraphNodeClick = (node: any) => {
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
    setCodePanelTab("review");
    const filePath = node.file || node.properties?.path || node.properties?.file;
    if (!filePath) return;
    const lineNum = node.line_number ?? node.properties?.line_number;
    onFileClick(filePath, lineNum ? Number(lineNum) : undefined);
    setSelectedNode(node);
    if (callGraph && !node.gitDiff) setCodePanelTab("code");
    setFocusSet(buildNodeFocus(node.id));
  };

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
    const pathNodes = new Set<any>();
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

  const getLinkColor = useCallback((link: any) => {
    const isFocused = focusSet ? focusSet.links.has(link) : true;

    if (link.isViolation) {
      return '#d946ef'; // Flashing purple for architectural layer violations
    }

    if (callGraph && graphMode === 'classic') {
      if (!isFocused) return 'rgba(128,148,174,0.1)';
      return isDark ? (link.inferred ? '#536985' : '#8ca8cd') : '#577394';
    }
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
  }, [callGraph, focusSet, edgeColors, graphMode, isDark]);

  const effectiveSidebarW = (collapsed || dimensions.width < 768) ? 0 : sidebarWidth;
  const effectiveCodePanelW = (selectedFile === null || dimensions.width < 768) ? 0 : codePanelWidth;
  const canvasWidth = Math.max(1, dimensions.width - effectiveSidebarW - effectiveCodePanelW);
  const compactTools = canvasWidth < 940;
  const fitGraph = useCallback(() => {
    const fg = fgRef.current;
    if (!fg?.zoomToFit) return;
    if (!callGraph || !fg.centerAt) {
      fg.zoomToFit(600, 100);
      return;
    }
    fg.zoomToFit(0, Math.min(94, canvasWidth * .18, dimensions.height * .18));
    // Small graphs can have only two nodes. Keep their labels at a useful scale.
    if (fg.zoom() > 1.45) fg.zoom(1.45);
  }, [callGraph, canvasWidth, dimensions.height]);
  useEffect(() => { fitPending.current = true; }, [filteredData, graphMode]);
  const fitOnSettle = useCallback(() => {
    if (!callGraph || !fitPending.current || selectedFile) return;
    fitPending.current = false;
    fitGraph();
  }, [callGraph, fitGraph, selectedFile]);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      className="fixed inset-0 z-50 overflow-hidden flex font-sans"
      style={{ backgroundColor: pal.bg }}
    >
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
                  onClick={onClose}
                  variant="ghost"
                  className={`w-full justify-start mb-4 rounded-xl transition-colors text-sm ${isDark ? 'text-gray-400 hover:text-white hover:bg-purple-500/10 border border-white/5' : 'text-gray-600 hover:text-black hover:bg-black/5 border border-black/10'}`}
                >
                  <ArrowLeft className="w-4 h-4 mr-2 text-violet-400" />
                  {returnText}
                </Button>

                <div className="flex items-center justify-between mb-3">
                  <h2 className="text-sm font-bold flex items-center gap-2 tracking-tight uppercase" style={{ color: pal.text }}>
                    <GitPullRequest className="w-4 h-4 text-purple-400" />
                    PR REVIEWER
                  </h2>
                  <button
                    onClick={() => setCollapsed(true)}
                    title="Collapse sidebar"
                    className="p-1.5 rounded-lg text-gray-500 hover:text-white hover:bg-purple-500/10 transition-colors"
                  >
                    <PanelLeftClose className="w-4 h-4" />
                  </button>
                </div>

                {/* Sidebar Tab Switcher */}
                <div className="grid grid-cols-4 bg-white/5 p-1 rounded-xl mb-3 border border-white/5 gap-1 select-none flex-shrink-0">
                  <button
                    onClick={() => setSidebarTab('pr')}
                    className={`py-1.5 px-0.5 text-[9px] font-bold rounded-lg transition-all ${sidebarTab === 'pr' ? 'bg-purple-500 text-white shadow' : 'text-gray-400 hover:text-white hover:bg-purple-500/10'}`}
                    title="PR Review Summary"
                  >
                    PR Review
                  </button>
                  <button
                    onClick={() => setSidebarTab('tree')}
                    className={`py-1.5 px-0.5 text-[9px] font-bold rounded-lg transition-all ${sidebarTab === 'tree' ? 'bg-purple-500 text-white shadow' : 'text-gray-400 hover:text-white hover:bg-purple-500/10'}`}
                    title="File Explorer Tree"
                  >
                    Files
                  </button>
                  <button
                    onClick={() => setSidebarTab('path')}
                    className={`py-1.5 px-0.5 text-[9px] font-bold rounded-lg transition-all ${sidebarTab === 'path' ? 'bg-purple-500 text-white shadow' : 'text-gray-400 hover:text-white hover:bg-purple-500/10'}`}
                    title="Path Finder Traversal"
                  >
                    Paths
                  </button>
                  <button
                    onClick={() => setSidebarTab('config')}
                    className={`py-1.5 px-0.5 text-[9px] font-bold rounded-lg transition-all ${sidebarTab === 'config' ? 'bg-purple-500 text-white shadow' : 'text-gray-400 hover:text-white hover:bg-purple-500/10'}`}
                    title="Settings & Filter Config"
                  >
                    Config
                  </button>
                </div>

                {sidebarTab === 'tree' && (
                  <div className="relative mb-2">
                    <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-gray-500" />
                    <input
                      type="text"
                      placeholder="Filter files..."
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      className={`w-full rounded-lg py-1.5 pl-9 pr-3 text-[13px] focus:outline-none focus:ring-1 focus:ring-purple-500/50 transition-all ${isDark ? 'bg-white/5 border border-white/8 text-white placeholder:text-gray-600' : 'bg-black/5 border border-black/10 text-gray-900 placeholder:text-gray-400'}`}
                    />
                  </div>
                )}
              </div>

              {/* Sidebar Content Body */}
              <div className="flex-1 overflow-y-auto px-2 py-1 custom-scrollbar">
                {sidebarTab === 'pr' && (
                  <motion.div initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} className="p-3 space-y-4">
                    {/* PR Info */}
                    <div className="p-3.5 bg-gradient-to-b from-white/5 to-white/[0.02] border border-white/10 rounded-2xl">
                      <div className="flex items-center gap-2 mb-1.5">
                        <GitPullRequest className="w-4 h-4 text-purple-400" />
                        <span className="text-[11px] font-bold text-purple-400 uppercase tracking-wider">Pull Request Review</span>
                      </div>
                      <h3 className="text-sm font-bold leading-snug mb-2 text-white">
                        {data.metadata?.prTitle || "PR Title"}
                      </h3>
                      <div className="flex flex-wrap items-center gap-2 text-[10px] text-gray-400 font-mono">
                        <span className="bg-white/5 px-2 py-0.5 rounded border border-white/5">#{data.metadata?.prNumber || 0}</span>
                        <span>by @{data.metadata?.author || "author"}</span>
                        <span>&bull;</span>
                        <span className="text-purple-300">{data.metadata?.sourceBranch}</span>
                        <span>➔</span>
                        <span>{data.metadata?.targetBranch}</span>
                      </div>
                    </div>

                    {!prInsights ? (
                      <div className="space-y-3 text-xs">
                        <h3 className="font-semibold">{data.metadata.callGraph ? "PR call graph" : "File connections"}</h3>
                        <p className="leading-relaxed text-slate-400">
                          {data.metadata.callGraph ? <>
                            {data.nodes.length} functions · {data.links.length} calls in the PR head impact graph.
                            {" "}{data.links.filter(l => l.inferred).length} links are inferred. Select a function to inspect it.
                          </> : <>
                          {data.files.length} files · {data.links.length} import links in the {data.metadata.source === "github" ? "available diff" : "saved snapshot"}.
                          Select a file to inspect its patch. Imports alone cannot establish caller impact.
                          </>}
                        </p>
                        {data.nodes.slice(0, 12).map(node => (
                          <button key={node.id} onClick={() => handleHighlightNode(node.id)}
                            title={node.file} className="block w-full truncate rounded-md border border-white/10 p-2 text-left font-mono hover:bg-violet-400/10">
                            {node.name}
                          </button>
                        ))}
                        {data.nodes.length > 12 && <button onClick={() => setSidebarTab("tree")} className="text-violet-300">Browse all files</button>}
                      </div>
                    ) : <>
                    {/* Review Insights — decision-oriented summary */}
                    <div className="p-3 rounded-xl border border-purple-500/20 bg-purple-500/5">
                      <div className="flex items-center gap-2 mb-2">
                        <Lightbulb className="w-4 h-4 text-purple-400" />
                        <span className="text-[11px] font-bold text-purple-300 uppercase tracking-wider">Review Insights</span>
                        <span className={`ml-auto text-[9px] font-bold uppercase px-2 py-0.5 rounded-full ${
                          prInsights.riskLevel === "high"
                            ? "bg-red-500/20 text-red-300"
                            : prInsights.riskLevel === "medium"
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-green-500/20 text-green-300"
                        }`}>
                          {prInsights.riskLevel} risk
                        </span>
                      </div>
                      <p className="text-[11px] text-gray-300 leading-relaxed mb-2">{prInsights.reviewVerdict}</p>
                      <p className="text-[10px] text-gray-400 mb-3">{prInsights.summary}</p>

                      {prInsights.noiseRatio >= 30 && (
                        <p className="text-[10px] text-amber-300/90 mb-2">
                          ⚠️ {prInsights.noiseRatio}% of direct-change nodes are indexing noise — use key symbols below, not raw counts.
                        </p>
                      )}

                      {prInsights.keySymbols.length > 0 && (
                        <div className="mb-3">
                          <h5 className="text-[9px] font-bold text-gray-500 uppercase tracking-widest mb-1.5 flex items-center gap-1">
                            <Target className="w-3 h-3" /> Key Symbols ({prInsights.keySymbols.length})
                          </h5>
                          <div className="space-y-1 max-h-28 overflow-y-auto custom-scrollbar">
                            {prInsights.keySymbols.slice(0, 6).map((sym) => (
                              <button
                                key={sym.id}
                                type="button"
                                onClick={() => handleHighlightNode(sym.id)}
                                className="w-full text-left px-2 py-1.5 rounded-lg bg-white/5 border border-white/5 hover:bg-purple-500/20 transition-colors"
                              >
                                <code className="text-[10px] text-white block truncate">{sym.name}</code>
                                <span className="text-[9px] text-gray-500 truncate block">{sym.reason}</span>
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      {prInsights.meaningfulCallPaths.length > 0 && (
                        <div className="mb-3">
                          <h5 className="text-[9px] font-bold text-gray-500 uppercase tracking-widest mb-1.5">Meaningful Call Paths</h5>
                          <div className="space-y-1">
                            {prInsights.meaningfulCallPaths.slice(0, 4).map((path) => (
                              <button
                                key={`${path.source}-${path.target}`}
                                type="button"
                                onClick={() => handleHighlightPath(path.source, path.target)}
                                className="w-full text-left px-2 py-1 rounded-lg bg-purple-500/10 border border-purple-500/20 hover:bg-purple-500/20 transition-colors text-[10px] text-purple-200 font-mono truncate"
                              >
                                {path.label}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      <ul className="space-y-1">
                        {prInsights.recommendations.slice(0, 3).map((rec, i) => (
                          <li key={i} className="text-[10px] text-gray-400 leading-snug flex gap-1.5">
                            <span className="text-purple-400 shrink-0">•</span>
                            <span>{rec}</span>
                          </li>
                        ))}
                      </ul>
                    </div>

                    {/* Blast Radius Analytics */}
                    <div>
                      <h4 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest mb-2">Blast Radius Metrics</h4>
                      <div className="grid grid-cols-2 gap-2 text-[11px]">
                        <div className="p-2.5 bg-white/5 border border-white/5 rounded-xl text-center">
                          <span className="block text-lg font-bold text-red-400">
                            {data.metadata?.directChanges || 0}
                          </span>
                          <span className="text-[9px] text-gray-400 uppercase">Direct Changes</span>
                        </div>
                        <div className="p-2.5 bg-white/5 border border-white/5 rounded-xl text-center">
                          <span className="block text-lg font-bold text-orange-400">
                            {data.metadata?.impactedCount || 0}
                          </span>
                          <span className="text-[9px] text-gray-400 uppercase">Impact Zone</span>
                        </div>
                      </div>
                      <p className="text-[10px] text-gray-400 leading-normal mt-2">
                        💡 <strong>Impact Analysis:</strong> {prInsights.signalNodeCount} signal symbol(s) across {prInsights.changedFileCount} file(s), with {prInsights.primaryImpactCount} upstream caller(s) in the impact zone.
                      </p>
                    </div>

                    {/* Warnings & Alerts */}
                    <div className="space-y-2">
                      <h4 className="text-[10px] font-bold text-gray-500 uppercase tracking-widest">High-Risk Flags</h4>
                      
                      {/* Violation warning card */}
                      {data.links.some((l: any) => l.isViolation) && (
                        <div className="p-3 bg-red-500/10 border border-red-500/20 rounded-xl flex flex-col gap-2">
                          <div className="flex items-start gap-2">
                            <AlertTriangle className="w-4 h-4 text-red-400 shrink-0 mt-0.5" />
                            <div className="text-[11px] leading-relaxed">
                              <span className="font-bold text-white block">Dependency Drift Violation</span>
                              {data.links.find((l: any) => l.isViolation)?.violationMessage || "Architectural layer violation detected."}
                            </div>
                          </div>
                          <div className="flex gap-2 mt-1">
                            <Button
                              size="sm"
                              className="w-full text-[10px] h-7 py-0 rounded bg-white/5 border border-white/10 text-white hover:bg-purple-500/20"
                              onClick={() => {
                                const l = data.links.find((l: any) => l.isViolation);
                                if (l) handleHighlightPath(l.source, l.target);
                              }}
                            >
                              Highlight Path
                            </Button>
                            <Button
                              size="sm"
                              className="w-full text-[10px] h-7 py-0 rounded bg-white/5 border border-white/10 text-white hover:bg-purple-500/20"
                              onClick={() => {
                                const l = data.links.find((l: any) => l.isViolation);
                                if (l) handleHighlightNode(l.source);
                              }}
                            >
                              View Code
                            </Button>
                          </div>
                        </div>
                      )}

                      {/* Orphan/Dead warning card — only when meaningful orphans exist */}
                      {prInsights.meaningfulOrphanCount > 0 && (
                        <div className="p-3 bg-zinc-900 border border-zinc-800 rounded-xl flex flex-col gap-2">
                          <div className="flex items-start gap-2">
                            <Ghost className="w-4 h-4 text-gray-400 shrink-0 mt-0.5 animate-pulse" />
                            <div className="text-[11px] leading-relaxed">
                              <span className="font-bold text-white block">Potential Dead Code ({prInsights.meaningfulOrphanCount})</span>
                              {prInsights.meaningfulOrphanCount} symbol(s) may have lost all callers after this change — worth verifying before merge.
                            </div>
                          </div>
                          <Button
                            size="sm"
                            className="w-full text-[10px] h-7 py-0 rounded bg-purple-600 hover:bg-purple-700 text-white"
                            onClick={() => {
                              const n = data.nodes.find((n: any) => n.isOrphan && !n.name.startsWith("test_") && n.type !== "Variable");
                              if (n) handleHighlightNode(n.id);
                            }}
                          >
                            Highlight Orphan Node
                          </Button>
                        </div>
                      )}

                      {prInsights.falsePositiveOrphanCount > 0 && prInsights.meaningfulOrphanCount === 0 && (
                        <div className="p-3 bg-zinc-900/50 border border-zinc-800/80 rounded-xl text-[10px] text-gray-500 leading-relaxed">
                          👻 {data.metadata?.orphansCount || prInsights.falsePositiveOrphanCount} orphan flag(s) detected, but they appear to be indexing artifacts (unchanged tests/variables), not dead code.
                        </div>
                      )}

                      {/* High Complexity Warning Card */}
                      {data.nodes.some((n: any) => n.complexityDelta && n.complexityDelta >= 10) && (
                        <div className="p-3 bg-orange-500/10 border border-orange-500/20 rounded-xl flex flex-col gap-2">
                          <div className="flex items-start gap-2">
                            <Flame className="w-4 h-4 text-orange-400 shrink-0 mt-0.5" />
                            <div className="text-[11px] leading-relaxed">
                              <span className="font-bold text-white block">High Complexity Delta Risk</span>
                              Symbol <code>{data.nodes.find((n: any) => n.complexityDelta && n.complexityDelta >= 10)?.name}</code> grew by +{data.nodes.find((n: any) => n.complexityDelta && n.complexityDelta >= 10)?.complexityDelta} in complexity inside a high-churn file.
                            </div>
                          </div>
                          <Button
                            size="sm"
                            className="w-full text-[10px] h-7 py-0 rounded bg-purple-600 hover:bg-purple-700 text-white"
                            onClick={() => {
                              const n = data.nodes.find((n: any) => n.complexityDelta && n.complexityDelta >= 10);
                              if (n) handleHighlightNode(n.id);
                            }}
                          >
                            Review Diff & Risks
                          </Button>
                        </div>
                      )}

                      {/* API Changes Card */}
                      {data.nodes.some((n: any) => n.signatureChanged) && (
                        <div className="p-3 bg-amber-500/10 border border-amber-500/20 rounded-xl flex flex-col gap-2">
                          <div className="flex items-start gap-2">
                            <Sparkles className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                            <div className="text-[11px] leading-relaxed">
                              <span className="font-bold text-white block">API Signature Changed</span>
                              <code>{data.nodes.find((n: any) => n.signatureChanged)?.name}</code>'s public parameter signature was altered.
                            </div>
                          </div>
                          <Button
                            size="sm"
                            className="w-full text-[10px] h-7 py-0 rounded bg-purple-600 hover:bg-purple-700 text-white"
                            onClick={() => {
                              const n = data.nodes.find((n: any) => n.signatureChanged);
                              if (n) handleHighlightNode(n.id);
                            }}
                          >
                            Verify Signature & Callers
                          </Button>
                        </div>
                      )}
                    </div>
                    </>}
                  </motion.div>
                )}

                {isPathMode && (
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
                )}

                {sidebarTab === 'config' && (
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
                )}

                {sidebarTab === 'tree' && (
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
          <div className={compactTools ? "hidden" : "flex items-center gap-3"}>
            {/* Export Button */}
            <button
              onClick={handleExport}
              className={`flex items-center gap-2 text-[11px] uppercase tracking-widest font-bold px-4 py-2 border rounded-full transition-all backdrop-blur-md shadow-2xl cursor-pointer ${isDark ? 'bg-black/40 hover:bg-purple-500/20 text-white border-white/10' : 'bg-white/80 hover:bg-white text-gray-800 border-black/10'}`}
              title="Download code graph as a .cgc file"
            >
              <Download className="w-3.5 h-3.5 text-purple-400" />
              Export
            </button>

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
            className={`${compactTools ? "flex" : "hidden"} items-center justify-center w-9 h-9 rounded-full border backdrop-blur-md shadow-2xl transition-all ${isDark ? 'bg-black/40 hover:bg-purple-500/20 border-white/10 text-white' : 'bg-white/80 hover:bg-white border-black/10 text-gray-700'}`}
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
          {collapsed && <button type="button" title={returnText} aria-label={returnText} onClick={onClose}
            className="w-fit rounded-full border border-white/15 bg-black/70 p-3 text-white hover:bg-violet-800">
            <ArrowLeft size={20} />
          </button>}
          <div className={`flex flex-col border backdrop-blur-xl rounded-2xl overflow-hidden shadow-2xl ${isDark ? 'bg-black/60 border-white/10' : 'bg-white/80 border-black/10'}`}>
            <button aria-label="Zoom in" onClick={() => handleZoom(1.4)} className={`p-3 transition-colors ${isDark ? 'hover:bg-purple-500/20 text-gray-300 border-b border-white/5' : 'hover:bg-black/5 text-gray-600 border-b border-black/5'}`}><ZoomIn className="w-5 h-5" /></button>
            <button aria-label="Fit graph" onClick={fitGraph} className={`p-3 transition-colors ${isDark ? 'hover:bg-purple-500/20 text-gray-300 border-b border-white/5' : 'hover:bg-black/5 text-gray-600 border-b border-black/5'}`}><Maximize className="w-5 h-5" /></button>
            <button aria-label="Zoom out" onClick={() => handleZoom(0.7)} className={`p-3 transition-colors ${isDark ? 'hover:bg-purple-500/20 text-gray-300' : 'hover:bg-black/5 text-gray-600'}`}><ZoomOut className="w-5 h-5" /></button>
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

        {graphMode === 'city3d' ? (
          <>
            <ForceGraph3D
              ref={fgRef}
              graphData={city3dData}
              width={canvasWidth}
              height={dimensions.height}
              backgroundColor={pal.canvasBg}
              nodeThreeObject={cityNodeThreeObject}
              nodeThreeObjectExtend={false}
              nodeLabel={nodeTooltip}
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
            width={canvasWidth}
            height={dimensions.height}
            backgroundColor={pal.canvasBg}
            nodeThreeObject={graph3dNodeThreeObject}
            nodeLabel={nodeTooltip}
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
            width={canvasWidth}
            height={dimensions.height}
            nodeColors={nodeColors}
            edgeColors={edgeColors}
            isDark={isDark}
          />
        ) : (
          <ForceGraph2D
            ref={fgRef}
            graphData={filteredData}
            width={canvasWidth}
            height={dimensions.height}
            nodeLabel={nodeTooltip}
            linkCurvature={graphMode === 'curvy' ? 0.25 : 0}
            linkColor={getLinkColor}
            linkLineDash={callGraph ? (link) => link.inferred ? [7, 5] : null : undefined}
            linkDirectionalArrowLength={callGraph ? 9 : 0}
            linkDirectionalArrowRelPos={0.73}
            onRenderFramePre={callGraph ? () => { placedLabels.current.length = 0; } : undefined}
            onEngineStop={fitOnSettle}
            warmupTicks={callGraph && filteredData.nodes.length < 1000 ? 28 : 0}
            linkWidth={
              graphMode === 'galaxy' ? 0.7
                : graphMode === 'neon' ? lineWidth * 1.2
                  : lineWidth
            }
            linkDirectionalParticles={
              (l: any) => {
                if (callGraph) return 0;
                if (l.isViolation) return 4;
                if (graphMode === 'galaxy') return 0;
                return focusSet ? (focusSet.links.has(l) ? 2 : 0) : (filteredData.links.length > 500 ? 0 : 1);
              }
            }
            linkDirectionalParticleWidth={(l: any) => {
              if (l.isViolation) return 4;
              return lineWidth * 1.5;
            }}
            linkDirectionalParticleSpeed={(l: any) => {
              if (l.isViolation) return 0.015;
              return 0.005;
            }}
            nodeCanvasObject={nodeCanvasObject}
            nodePointerAreaPaint={(node: any, color: string, ctx: any, globalScale: number) => {
              const radius = (node.val || 1) * 0.8 * nodeSize * graphAwareNodeScale;
              const hitSize = graphMode === 'icon'
                ? Math.max(14 / globalScale, (node.val || 1) * 2)
                : radius * 1.5;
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
        {callGraph && !showConfig && graphMode === 'classic' && !selectedFile && (
          <div className="pointer-events-none absolute inset-x-3 bottom-5 flex flex-wrap items-center justify-center gap-x-4 gap-y-1 text-xs">
            {Object.entries(callColors).map(([name, color]) =>
              <span key={name} className="flex items-center gap-1.5" style={{ color: pal.text }}>
                <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: color }} />{name}
              </span>)}
            <span className="flex items-center gap-1.5" style={{ color: pal.text }}>
              <span className="w-5 border-t-2 border-dashed border-slate-500" />Inferred call
            </span>
          </div>
        )}
        {!showConfig && !(callGraph && graphMode === 'classic') && (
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
                      setSidebarTab("config");
                      setCollapsed(false);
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
        {selectedFile && (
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
                      {selectedFile.split('/').pop()}
                    </span>
                  </div>
                  <button
                    onClick={() => onFileClick(null)}
                    className={`p-1.5 rounded-lg transition-colors flex-shrink-0 ${isDark ? 'text-gray-500 hover:text-white hover:bg-purple-500/20' : 'text-gray-400 hover:text-black hover:bg-black/10'}`}
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                {/* path breadcrumb + tabs */}
                <div className="flex items-center gap-0 px-4 py-0 text-[10px] font-mono flex-shrink-0" style={{ borderBottom: `1px solid ${pal.border}` }}>
                  <span className="text-gray-500 truncate flex-1 py-1.5">{selectedFile}</span>
                  <div className="flex ml-2 flex-shrink-0">
                    <button
                      onClick={() => setCodePanelTab('review')}
                      className={`px-3 py-1.5 text-[10px] font-bold uppercase tracking-widest transition-colors ${codePanelTab === 'review' ? 'text-purple-400 border-b-2 border-purple-400' : (isDark ? 'text-gray-500 hover:text-gray-300' : 'text-gray-400 hover:text-gray-600')}`}
                    >
                      PR Review
                    </button>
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
                  </div>
                </div>

                {/* body */}
                <div ref={codeBodyRef} className="flex-1 overflow-auto custom-scrollbar">
                  {codePanelTab === 'review' ? (
                    <div className="p-4 space-y-4">
                      {/* API Signature changes */}
                      {selectedNode && selectedNode.signatureChanged && (
                        <div className="p-3 bg-amber-500/10 border border-amber-500/20 rounded-xl">
                          <h4 className="text-xs font-bold text-amber-400 uppercase mb-2 flex items-center gap-1.5">
                            <ShieldAlert className="w-3.5 h-3.5" /> API Signature Changed
                          </h4>
                          <div className="space-y-2 text-xs font-mono">
                            <div>
                              <span className="text-gray-500 block">Previous:</span>
                              <span className="text-red-400 break-all">{selectedNode.prevSignature}</span>
                            </div>
                            <div>
                              <span className="text-gray-500 block">New:</span>
                              <span className="text-green-400 break-all">{selectedNode.newSignature}</span>
                            </div>
                            <div className="text-[10px] text-amber-300/80 mt-1">
                              ⚠️ Warning: {selectedNode.affectedCallers} callers in the repo may be affected.
                            </div>
                          </div>
                        </div>
                      )}

                      {/* Complexity Alert */}
                      {selectedNode && selectedNode.complexityDelta && (
                        <div className="p-3 bg-red-500/10 border border-red-500/20 rounded-xl">
                          <h4 className="text-xs font-bold text-red-400 uppercase mb-2 flex items-center gap-1.5">
                            <Flame className="w-3.5 h-3.5" /> High Risk Symbol
                          </h4>
                          <p className="text-xs text-gray-300">
                            This symbol cyclomatic complexity grew by <span className="text-red-400 font-bold">+{selectedNode.complexityDelta}</span>.
                          </p>
                          {selectedNode.fileChurn && (
                            <p className="text-[11px] text-gray-400 mt-1">
                              File churn rating: <span className="text-red-400 font-bold">{selectedNode.fileChurn}%</span> (grows and changes very frequently in git).
                            </p>
                          )}
                        </div>
                      )}

                      {/* Git Diff */}
                      <div>
                        <h4 className="text-xs font-bold uppercase tracking-wider text-gray-400 mb-2">Git Diff</h4>
                        {selectedNode && selectedNode.gitDiff ? (
                          <pre className="p-3 bg-zinc-950 rounded-xl border border-zinc-800 text-[11px] font-mono leading-[1.6] overflow-x-auto">
                            {selectedNode.gitDiff.split('\n').map((line: string, idx: number) => {
                              const isAdded = line.startsWith('+');
                              const isRemoved = line.startsWith('-');
                              const lineClass = isAdded
                                ? 'bg-green-500/10 text-green-400 border-l-2 border-green-500 pl-1.5'
                                : isRemoved
                                ? 'bg-red-500/10 text-red-400 border-l-2 border-red-500 pl-1.5'
                                : 'text-gray-400 pl-2';
                              return (
                                <div key={idx} className={lineClass}>
                                  {line}
                                </div>
                              );
                            })}
                          </pre>
                        ) : (
                          <div className="text-center py-6 bg-white/5 border border-dashed border-white/10 rounded-xl text-gray-500 text-xs">
                            No patch available for this selection.
                          </div>
                        )}
                      </div>

                      {/* Local notes */}
                      {selectedNode && (
                        <div className="border-t border-white/10 pt-4">
                          <h4 className="text-xs font-bold uppercase tracking-wider text-gray-400 mb-2 flex items-center gap-1.5">
                            <MessageSquare className="w-3.5 h-3.5 text-purple-400" />
                            Local notes
                          </h4>
                          
                          <div className="space-y-2 mb-3">
                            {notesFor(selectedNode.id).length > 0 ? (
                              notesFor(selectedNode.id).map((c, i) => (
                                <div key={i} className="bg-white/5 border border-white/10 rounded-xl p-3">
                                  <div className="flex justify-between text-[10px] text-gray-400 mb-1">
                                    <span className="font-bold text-white font-mono">@{c.author}</span>
                                    <span>{c.time}</span>
                                  </div>
                                  <p className="text-xs text-gray-300">{c.text}</p>
                                </div>
                              ))
                            ) : (
                              <p className="text-[11px] text-gray-500 italic">Notes stay here until you exit the graph.</p>
                            )}
                          </div>

                          <div className="flex gap-2">
                            <input
                              type="text"
                              placeholder="Add a private note…"
                              value={newCommentText}
                              onChange={(e) => setNewCommentText(e.target.value)}
                              className="flex-1 bg-black/45 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white placeholder-gray-500 focus:outline-none focus:ring-1 focus:ring-purple-500/50"
                              onKeyDown={(e) => {
                                if (e.key === 'Enter') {
                                  handleAddComment(selectedNode.id);
                                }
                              }}
                            />
                            <Button
                              size="sm"
                              className="bg-purple-600 hover:bg-purple-700 text-white text-xs px-3 rounded-lg"
                              onClick={() => handleAddComment(selectedNode.id)}
                            >
                              Add note
                            </Button>
                          </div>
                        </div>
                      )}
                    </div>
                  ) : codePanelTab === 'code' ? (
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
                  ) : (
                    <div className="p-4">
                      <div className="space-y-1">
                        {fileEntities.map((n: any) => {
                          const lineNum = n.line_number ?? n.properties?.line_number;
                          return (
                            <div key={n.id}>
                              <div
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
                            </div>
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
              className={`relative w-full max-w-md p-6 rounded-3xl shadow-2xl border backdrop-blur-2xl overflow-hidden ${
                isDark 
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
                  className={`p-1.5 rounded-full transition-colors ${
                    isDark ? "hover:bg-purple-500/20 text-zinc-400 hover:text-white" : "hover:bg-zinc-100 text-zinc-500 hover:text-zinc-950"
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
                    className={`w-full px-3 py-2 text-sm rounded-xl border focus:outline-none focus:ring-2 focus:ring-purple-500 transition-all ${
                      isDark 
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
                    className={`w-full px-3 py-2 text-sm rounded-xl border focus:outline-none focus:ring-2 focus:ring-purple-500 transition-all ${
                      isDark 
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
              className={`relative w-full max-w-md p-6 rounded-3xl shadow-2xl border backdrop-blur-2xl overflow-hidden ${
                isDark 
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
                  className={`p-1.5 rounded-full transition-colors ${
                    isDark ? "hover:bg-purple-500/20 text-zinc-400 hover:text-white" : "hover:bg-zinc-100 text-zinc-500 hover:text-zinc-950"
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
                  <div className={`relative p-3 rounded-xl border font-mono text-xs flex justify-between items-center ${
                    isDark ? "bg-zinc-900/60 border-zinc-800 text-zinc-300" : "bg-zinc-50 border-zinc-200 text-zinc-700"
                  }`}>
                    <span className="select-all break-all pr-8">{chatgptPreFillPrompt}</span>
                    <button
                      onClick={() => {
                        navigator.clipboard.writeText(chatgptPreFillPrompt);
                        toast.success("Prompt copied to clipboard!", { icon: "📋" });
                      }}
                      className={`absolute right-2 p-1.5 rounded-lg transition-colors ${
                        isDark ? "hover:bg-purple-500/10 text-zinc-400 hover:text-white" : "hover:bg-zinc-200 text-zinc-600 hover:text-zinc-900"
                      }`}
                      title="Copy prompt to clipboard"
                    >
                      <Copy className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                <div className={`p-3 rounded-xl border text-xs leading-relaxed ${
                  isDark ? "bg-amber-950/20 border-amber-900/40 text-amber-300" : "bg-amber-50 border-amber-200/60 text-amber-800"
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
    </motion.div>
  );
}
