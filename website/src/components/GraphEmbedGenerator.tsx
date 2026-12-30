import React, { useMemo, useState } from "react";
import {
  Box,
  Check,
  Code2,
  Copy,
  ExternalLink,
  GitBranch,
  Info,
  Layers,
  Moon,
  Play,
  RefreshCw,
  Sun,
  X,
} from "lucide-react";
import { toast } from "sonner";
import GlassCard from "@/components/GlassCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { parseRepoInput } from "@/lib/repo-provider";
import {
  EMBED_PRESETS,
  buildEmbedPath,
  buildEmbedSnippets,
  type EmbedLayout,
  type EmbedPresetId,
  type EmbedTheme,
} from "@/lib/embed";

export interface GraphEmbedGeneratorProps {
  repoInput: string;
  onRepoInputChange?: (val: string) => void;
  defaultBranch?: string;
}

const FALLBACK_REPO = {
  provider: "github" as const,
  owner: "CodeGraphContext",
  repo: "CodeGraphContext",
  fullPath: "CodeGraphContext/CodeGraphContext",
  host: "github.com",
};

type SnippetTabId = "iframe" | "mdx" | "htmlCard" | "markdown" | "url";

const SNIPPET_TABS: { id: SnippetTabId; label: string }[] = [
  { id: "iframe", label: "iframe (HTML)" },
  { id: "mdx", label: "MDX / Docs" },
  { id: "htmlCard", label: "HTML Card" },
  { id: "markdown", label: "README (GitHub)" },
  { id: "url", label: "Direct URL" },
];

const WireframePreview: React.FC<{
  repoName: string;
  theme: EmbedTheme;
  layout: EmbedLayout;
  widthLabel: string;
  heightLabel: string;
  showHeader: boolean;
  onLoad: () => void;
}> = ({ repoName, theme, layout, widthLabel, heightLabel, showHeader, onLoad }) => {
  const isLight = theme === "light";

  return (
    <div
      className={`relative w-full h-full flex flex-col overflow-hidden rounded-xl border transition-colors ${
        isLight
          ? "bg-slate-50 border-slate-300/70 text-slate-900"
          : "bg-[#06060a] border-white/10 text-white"
      }`}
    >
      {/* Mock header */}
      {showHeader && (
        <div
          className={`flex items-center justify-between px-3 py-2 border-b text-[11px] font-mono ${
            isLight
              ? "bg-white/80 border-slate-200 text-slate-700"
              : "bg-white/[0.04] border-white/10 text-slate-300"
          }`}
        >
          <div className="flex items-center gap-2 min-w-0">
            <span className="w-2 h-2 rounded-full bg-purple-500 shrink-0" />
            <span className="truncate font-semibold">{repoName}</span>
            <span className="opacity-50 hidden sm:inline">· mock preview</span>
          </div>
          <div className="flex items-center gap-1.5 opacity-60 shrink-0">
            <span className="px-1.5 py-0.5 rounded bg-purple-500/15 text-purple-400 uppercase text-[10px]">
              {layout}
            </span>
            <span className="text-[10px]">
              {widthLabel} × {heightLabel}
            </span>
          </div>
        </div>
      )}

      {/* Wireframe graph SVG */}
      <div className="relative flex-1 flex items-center justify-center">
        <svg
          viewBox="0 0 640 300"
          className="absolute inset-0 w-full h-full opacity-55"
          aria-hidden="true"
        >
          <g
            stroke={isLight ? "rgba(100,116,139,0.35)" : "rgba(148,163,184,0.28)"}
            strokeWidth="1.2"
          >
            <line x1="320" y1="145" x2="185" y2="85" />
            <line x1="320" y1="145" x2="455" y2="90" />
            <line x1="320" y1="145" x2="215" y2="215" />
            <line x1="320" y1="145" x2="430" y2="210" />
            <line x1="185" y1="85" x2="105" y2="145" />
            <line x1="185" y1="85" x2="235" y2="45" />
            <line x1="455" y1="90" x2="535" y2="145" />
            <line x1="455" y1="90" x2="405" y2="42" />
            <line x1="215" y1="215" x2="135" y2="235" />
            <line x1="430" y1="210" x2="515" y2="230" />
            <line x1="215" y1="215" x2="430" y2="210" />
            <line x1="185" y1="85" x2="455" y2="90" strokeDasharray="4 4" />
          </g>
          <g>
            <circle cx="320" cy="145" r="14" fill="#a855f7" opacity="0.9" />
            <circle cx="185" cy="85" r="9" fill="#38bdf8" opacity="0.85" />
            <circle cx="455" cy="90" r="10" fill="#4ade80" opacity="0.85" />
            <circle cx="215" cy="215" r="8" fill="#facc15" opacity="0.85" />
            <circle cx="430" cy="210" r="9" fill="#2dd4bf" opacity="0.85" />
            <circle cx="105" cy="145" r="5" fill="#fb923c" opacity="0.75" />
            <circle cx="235" cy="45" r="5" fill="#818cf8" opacity="0.75" />
            <circle cx="535" cy="145" r="6" fill="#f87171" opacity="0.75" />
            <circle cx="405" cy="42" r="5" fill="#f472b6" opacity="0.75" />
            <circle cx="135" cy="235" r="4.5" fill="#38bdf8" opacity="0.65" />
            <circle cx="515" cy="230" r="5" fill="#a78bfa" opacity="0.65" />
          </g>
        </svg>

        {/* Center CTA overlay */}
        <div
          className={`relative z-10 flex flex-col items-center gap-3 px-6 py-5 rounded-2xl border backdrop-blur-md max-w-sm text-center mx-4 ${
            isLight
              ? "bg-white/85 border-slate-200 shadow-sm"
              : "bg-black/75 border-white/10"
          }`}
        >
          <div className="space-y-1">
            <p className="text-sm font-semibold">Interactive Embed Preview</p>
            <p
              className={`text-xs leading-relaxed ${
                isLight ? "text-slate-600" : "text-slate-400"
              }`}
            >
              On-demand loading keeps GitHub API requests low. Click below to mount
              the live <code className="font-mono text-[11px]">&lt;iframe&gt;</code>{" "}
              for <strong>{repoName}</strong>.
            </p>
          </div>
          <Button
            type="button"
            onClick={onLoad}
            className="bg-purple-600 hover:bg-purple-500 text-white rounded-full px-5 gap-2"
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            Load live preview
          </Button>
        </div>
      </div>

      {/* Subtle watermark */}
      <div
        className={`absolute bottom-2.5 right-3 text-[10px] font-medium opacity-60 ${
          isLight ? "text-slate-600" : "text-slate-400"
        }`}
      >
        Powered by CodeGraphContext
      </div>
    </div>
  );
};

export const GraphEmbedGenerator: React.FC<GraphEmbedGeneratorProps> = ({
  repoInput,
  onRepoInputChange,
  defaultBranch = "",
}) => {
  const [internalRepoInput, setInternalRepoInput] = useState(repoInput);
  const currentRepoInput = onRepoInputChange ? repoInput : internalRepoInput;

  const handleRepoInput = (val: string) => {
    if (onRepoInputChange) {
      onRepoInputChange(val);
    } else {
      setInternalRepoInput(val);
    }
  };

  const parsedRepo = useMemo(() => parseRepoInput(currentRepoInput), [currentRepoInput]);
  const activeRepo = parsedRepo ?? FALLBACK_REPO;
  const hasInvalidInput = currentRepoInput.trim().length > 0 && !parsedRepo;

  const [theme, setTheme] = useState<EmbedTheme>("dark");
  const [layout, setLayout] = useState<EmbedLayout>("2d");
  const [presetId, setPresetId] = useState<EmbedPresetId | "custom">("standard");
  const [customWidth, setCustomWidth] = useState("800");
  const [customHeight, setCustomHeight] = useState("500");
  const [showHeader, setShowHeader] = useState(true);
  const [showLabels, setShowLabels] = useState(false);
  const [branch, setBranch] = useState(defaultBranch);
  const [activeTab, setActiveTab] = useState<SnippetTabId>("iframe");
  const [copiedTab, setCopiedTab] = useState<SnippetTabId | null>(null);

  const [livePreviewSrc, setLivePreviewSrc] = useState<string | null>(null);
  const [previewNonce, setPreviewNonce] = useState(0);

  const selectedPreset = useMemo(
    () => (presetId === "custom" ? null : EMBED_PRESETS.find((p) => p.id === presetId) ?? null),
    [presetId]
  );

  const effectiveWidth = selectedPreset ? selectedPreset.width : customWidth || "800";
  const effectiveHeight = selectedPreset ? selectedPreset.height : customHeight || "500";

  const embedOptions = useMemo(
    () => ({
      owner: activeRepo.owner,
      repo: activeRepo.repo,
      provider: activeRepo.provider,
      theme,
      layout,
      branch: branch.trim() || undefined,
      hideHeader: !showHeader,
      showLabels,
      width: effectiveWidth,
      height: effectiveHeight,
    }),
    [
      activeRepo.owner,
      activeRepo.repo,
      activeRepo.provider,
      theme,
      layout,
      branch,
      showHeader,
      showLabels,
      effectiveWidth,
      effectiveHeight,
    ]
  );

  const localEmbedPath = useMemo(() => buildEmbedPath(embedOptions), [embedOptions]);
  const snippets = useMemo(() => buildEmbedSnippets(embedOptions), [embedOptions]);

  const previewIsStale = livePreviewSrc !== null && livePreviewSrc !== localEmbedPath;
  const previewFrameHeight = useMemo(() => {
    const num = Number.parseInt(effectiveHeight, 10);
    if (!Number.isFinite(num)) return 460;
    return Math.max(300, Math.min(560, num));
  }, [effectiveHeight]);

  const handleLoadPreview = () => {
    setLivePreviewSrc(localEmbedPath);
    setPreviewNonce((n) => n + 1);
  };

  const handleCopy = async (tab: SnippetTabId) => {
    const text = snippets[tab];
    try {
      await navigator.clipboard.writeText(text);
      setCopiedTab(tab);
      toast.success("Snippet copied to clipboard");
      setTimeout(() => {
        setCopiedTab((curr) => (curr === tab ? null : curr));
      }, 1800);
    } catch {
      toast.error("Could not copy to clipboard");
    }
  };

  return (
    <div className="w-full space-y-6">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        {/* Controls Column */}
        <GlassCard hoverable={false} className="lg:col-span-4 p-5 sm:p-6 space-y-5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="w-8 h-8 rounded-xl bg-purple-500/15 border border-purple-500/30 flex items-center justify-center text-purple-400">
                <Code2 className="w-4 h-4" />
              </div>
              <div>
                <h3 className="text-sm font-semibold text-white">Embed Options</h3>
                <p className="text-[11px] text-slate-400 font-mono truncate max-w-[200px]">
                  {activeRepo.provider}/{activeRepo.fullPath}
                </p>
              </div>
            </div>
          </div>

          {/* Repo input (works standalone or synced with parent) */}
          <div className="space-y-1.5">
            <Label htmlFor="embed-repo-input" className="text-xs text-slate-300">
              Repository
            </Label>
            <Input
              id="embed-repo-input"
              value={currentRepoInput}
              onChange={(e) => handleRepoInput(e.target.value)}
              placeholder="owner/repo or GitHub/GitLab URL"
              className="bg-white/[0.04] border-white/10 text-white placeholder:text-slate-500 font-mono text-xs"
            />
            {hasInvalidInput && (
              <p className="text-[11px] text-amber-400">
                Enter <code className="font-mono">owner/repo</code> or a GitHub/GitLab URL.
              </p>
            )}
          </div>

          {/* Theme */}
          <div className="space-y-2">
            <Label className="text-xs text-slate-300">Theme</Label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setTheme("dark")}
                className={`flex items-center justify-center gap-1.5 py-2 px-3 rounded-xl border text-xs font-medium transition-all ${
                  theme === "dark"
                    ? "bg-purple-500/20 border-purple-500/50 text-white"
                    : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white hover:border-white/20"
                }`}
              >
                <Moon className="w-3.5 h-3.5" />
                Dark
              </button>
              <button
                type="button"
                onClick={() => setTheme("light")}
                className={`flex items-center justify-center gap-1.5 py-2 px-3 rounded-xl border text-xs font-medium transition-all ${
                  theme === "light"
                    ? "bg-cyan-500/20 border-cyan-400/50 text-white"
                    : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white hover:border-white/20"
                }`}
              >
                <Sun className="w-3.5 h-3.5" />
                Light
              </button>
            </div>
          </div>

          {/* Layout */}
          <div className="space-y-2">
            <Label className="text-xs text-slate-300">Layout</Label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setLayout("2d")}
                className={`flex items-center justify-center gap-1.5 py-2 px-3 rounded-xl border text-xs font-medium transition-all ${
                  layout === "2d"
                    ? "bg-purple-500/20 border-purple-500/50 text-white"
                    : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white hover:border-white/20"
                }`}
              >
                <Layers className="w-3.5 h-3.5" />
                2D Graph
              </button>
              <button
                type="button"
                onClick={() => setLayout("3d")}
                className={`flex items-center justify-center gap-1.5 py-2 px-3 rounded-xl border text-xs font-medium transition-all ${
                  layout === "3d"
                    ? "bg-cyan-500/20 border-cyan-400/50 text-white"
                    : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white hover:border-white/20"
                }`}
              >
                <Box className="w-3.5 h-3.5" />
                3D Graph
              </button>
            </div>
          </div>

          {/* Size Presets */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label className="text-xs text-slate-300">Size Preset</Label>
              <button
                type="button"
                onClick={() => {
                  setCustomWidth(effectiveWidth);
                  setCustomHeight(effectiveHeight);
                  setPresetId("custom");
                }}
                className={`text-[11px] font-mono transition-colors ${
                  presetId === "custom"
                    ? "text-cyan-400"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Custom
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              {EMBED_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => setPresetId(preset.id)}
                  className={`flex flex-col items-start py-2 px-3 rounded-xl border text-left transition-all ${
                    presetId === preset.id
                      ? "bg-purple-500/20 border-purple-500/50 text-white"
                      : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white hover:border-white/20"
                  }`}
                >
                  <span className="text-xs font-medium">{preset.label}</span>
                  <span className="text-[10px] font-mono opacity-70">
                    {preset.description}
                  </span>
                </button>
              ))}
            </div>

            {presetId === "custom" && (
              <div className="grid grid-cols-2 gap-2 pt-1">
                <div className="space-y-1">
                  <Label htmlFor="embed-custom-width" className="text-[10px] text-slate-400">
                    Width (px or %)
                  </Label>
                  <Input
                    id="embed-custom-width"
                    value={customWidth}
                    onChange={(e) => setCustomWidth(e.target.value)}
                    placeholder="800 or 100%"
                    className="h-8 bg-white/[0.04] border-white/10 text-xs font-mono"
                  />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="embed-custom-height" className="text-[10px] text-slate-400">
                    Height (px)
                  </Label>
                  <Input
                    id="embed-custom-height"
                    value={customHeight}
                    onChange={(e) => setCustomHeight(e.target.value)}
                    placeholder="500"
                    className="h-8 bg-white/[0.04] border-white/10 text-xs font-mono"
                  />
                </div>
              </div>
            )}
          </div>

          {/* Branch */}
          <div className="space-y-1.5">
            <Label htmlFor="embed-branch-input" className="text-xs text-slate-300 flex items-center gap-1.5">
              <GitBranch className="w-3.5 h-3.5 text-slate-400" />
              Branch (optional)
            </Label>
            <Input
              id="embed-branch-input"
              value={branch}
              onChange={(e) => setBranch(e.target.value)}
              placeholder="Default branch"
              className="bg-white/[0.04] border-white/10 text-white placeholder:text-slate-500 font-mono text-xs"
            />
          </div>

          {/* Display Toggles */}
          <div className="space-y-3 pt-1 border-t border-white/10">
            <div className="flex items-center justify-between">
              <div>
                <Label htmlFor="embed-show-header" className="text-xs text-slate-200 cursor-pointer">
                  Show header bar
                </Label>
                <p className="text-[10px] text-slate-500">
                  Repo name, search filter &amp; 2D/3D toggle
                </p>
              </div>
              <Switch
                id="embed-show-header"
                checked={showHeader}
                onCheckedChange={setShowHeader}
              />
            </div>

            <div className="flex items-center justify-between">
              <div>
                <Label htmlFor="embed-show-labels" className="text-xs text-slate-200 cursor-pointer">
                  Show node labels
                </Label>
                <p className="text-[10px] text-slate-500">
                  Display symbol names at wider zoom levels
                </p>
              </div>
              <Switch
                id="embed-show-labels"
                checked={showLabels}
                onCheckedChange={setShowLabels}
              />
            </div>
          </div>
        </GlassCard>

        {/* Preview + Snippets Column */}
        <div className="lg:col-span-8 space-y-6">
          {/* Interactive Preview Panel */}
          <GlassCard hoverable={false} className="p-4 sm:p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <span className="text-xs font-semibold text-white">Live Preview</span>
                <code className="text-[11px] font-mono text-slate-400 bg-white/[0.04] border border-white/10 px-2 py-0.5 rounded-md truncate max-w-[260px] sm:max-w-md">
                  {localEmbedPath}
                </code>
              </div>

              <div className="flex items-center gap-1.5">
                {livePreviewSrc && (
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={handleLoadPreview}
                      className={`h-7 text-[11px] gap-1.5 rounded-lg border-white/15 bg-white/[0.04] hover:bg-white/10 ${
                        previewIsStale ? "border-cyan-400/60 text-cyan-300" : "text-slate-200"
                      }`}
                    >
                      <RefreshCw className="w-3 h-3" />
                      {previewIsStale ? "Apply changes" : "Reload"}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => setLivePreviewSrc(null)}
                      aria-label="Close live preview"
                      className="h-7 px-2 rounded-lg border-white/15 bg-white/[0.04] hover:bg-white/10 text-slate-300"
                    >
                      <X className="w-3 h-3" />
                    </Button>
                  </>
                )}
                <a
                  href={localEmbedPath}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 h-7 px-2.5 rounded-lg border border-white/15 bg-white/[0.04] hover:bg-white/10 text-[11px] font-medium text-slate-200 transition-colors"
                >
                  Open
                  <ExternalLink className="w-3 h-3" />
                </a>
              </div>
            </div>

            <div style={{ height: `${previewFrameHeight}px` }} className="w-full relative">
              {livePreviewSrc ? (
                <iframe
                  key={`${livePreviewSrc}:${previewNonce}`}
                  src={livePreviewSrc}
                  title={`${activeRepo.fullPath} embed preview`}
                  allow="fullscreen"
                  className="w-full h-full rounded-xl border border-white/10 bg-[#06060a]"
                />
              ) : (
                <WireframePreview
                  repoName={activeRepo.fullPath}
                  theme={theme}
                  layout={layout}
                  widthLabel={effectiveWidth}
                  heightLabel={effectiveHeight}
                  showHeader={showHeader}
                  onLoad={handleLoadPreview}
                />
              )}
            </div>
          </GlassCard>

          {/* Copyable Snippets */}
          <GlassCard hoverable={false} className="p-4 sm:p-5 space-y-4">
            <Tabs
              value={activeTab}
              onValueChange={(v) => setActiveTab(v as SnippetTabId)}
              className="w-full"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <TabsList className="bg-white/[0.04] border border-white/10 h-auto flex-wrap p-1 rounded-xl">
                  {SNIPPET_TABS.map((tab) => (
                    <TabsTrigger
                      key={tab.id}
                      value={tab.id}
                      className="text-xs px-3 py-1.5 rounded-lg data-[state=active]:bg-purple-500/25 data-[state=active]:text-white text-slate-400"
                    >
                      {tab.label}
                    </TabsTrigger>
                  ))}
                </TabsList>

                <Button
                  type="button"
                  size="sm"
                  onClick={() => handleCopy(activeTab)}
                  className="bg-white text-black hover:bg-slate-200 rounded-lg h-8 px-3 text-xs font-semibold gap-1.5"
                >
                  {copiedTab === activeTab ? (
                    <>
                      <Check className="w-3.5 h-3.5 text-emerald-600" />
                      Copied
                    </>
                  ) : (
                    <>
                      <Copy className="w-3.5 h-3.5" />
                      Copy snippet
                    </>
                  )}
                </Button>
              </div>

              {SNIPPET_TABS.map((tab) => (
                <TabsContent key={tab.id} value={tab.id} className="mt-3">
                  <pre className="w-full overflow-x-auto rounded-xl bg-black/80 border border-white/10 p-4 text-[12px] leading-relaxed font-mono text-cyan-200/95">
                    <code>{snippets[tab.id]}</code>
                  </pre>
                </TabsContent>
              ))}
            </Tabs>

            {/* GitHub README compatibility callout */}
            <div className="flex items-start gap-2.5 rounded-xl bg-purple-500/[0.08] border border-purple-500/25 p-3.5 text-xs text-slate-300">
              <Info className="w-4 h-4 text-purple-400 shrink-0 mt-0.5" />
              <p className="leading-relaxed">
                <strong className="text-white">Note on GitHub READMEs:</strong> GitHub
                sanitizes and strips <code className="font-mono text-purple-300">&lt;iframe&gt;</code>{" "}
                tags in repository READMEs. Put the dynamic <strong>SVG badge</strong> in
                your GitHub README (linking straight to the full explorer), and use the{" "}
                <code className="font-mono text-cyan-300">iframe</code> or{" "}
                <code className="font-mono text-cyan-300">MDX</code> embed on your docs
                site, GitHub Pages, Mintlify, Docusaurus, or blog.
              </p>
            </div>
          </GlassCard>
        </div>
      </div>
    </div>
  );
};

export default GraphEmbedGenerator;
