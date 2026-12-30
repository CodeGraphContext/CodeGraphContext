import { useMemo, useState } from "react";
import { Check, Copy, ExternalLink, Moon, Sparkles, Sun } from "lucide-react";
import { toast } from "sonner";
import GlassCard from "@/components/GlassCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { parseRepoInput } from "@/lib/repo-provider";
import {
  BADGE_METRICS,
  BADGE_STYLES,
  BADGE_THEMES,
  DEFAULT_BADGE_BASE_URL,
  DEFAULT_BADGE_LABEL,
  DEFAULT_BADGE_METRIC,
  DEFAULT_BADGE_STYLE,
  DEFAULT_BADGE_THEME,
  buildBadgeSnippets,
  renderBadgeSvg,
  type BadgeMetric,
  type BadgeStyle,
  type BadgeTheme,
} from "@/lib/badge";

export interface BadgeGeneratorProps {
  repoInput: string;
  onRepoInputChange?: (value: string) => void;
  defaultBranch?: string;
}

const STYLE_LABELS: Record<BadgeStyle, string> = {
  "flat-square": "Flat Square",
  flat: "Flat",
  "for-the-badge": "For the Badge",
};

const THEME_LABELS: Record<BadgeTheme, string> = {
  purple: "Purple (Brand)",
  dark: "Dark",
  cyan: "Cyan",
  light: "Light",
};

const METRIC_LABELS: Record<BadgeMetric, string> = {
  auto: "Auto (Indexed / Explore)",
  status: "Indexed Status",
  size: "Bundle Size",
  commit: "Commit SHA",
  explore: "Explore Graph",
};

function getPreviewMessage(metric: BadgeMetric, previewState: "indexed" | "explore"): string {
  if (previewState === "explore" || metric === "explore") {
    return "explore graph";
  }
  switch (metric) {
    case "size":
      return "25MB";
    case "commit":
      return "a1b2c3d";
    case "status":
    case "auto":
    default:
      return "indexed · a1b2c3d";
  }
}

export const BadgeGenerator = ({
  repoInput,
  onRepoInputChange,
  defaultBranch = "",
}: BadgeGeneratorProps) => {
  const [localRepoInput, setLocalRepoInput] = useState(repoInput);
  const [style, setStyle] = useState<BadgeStyle>(DEFAULT_BADGE_STYLE);
  const [theme, setTheme] = useState<BadgeTheme>(DEFAULT_BADGE_THEME);
  const [metric, setMetric] = useState<BadgeMetric>(DEFAULT_BADGE_METRIC);
  const [label, setLabel] = useState<string>(DEFAULT_BADGE_LABEL);
  const [branch, setBranch] = useState<string>(defaultBranch);
  const [previewState, setPreviewState] = useState<"indexed" | "explore">("indexed");
  const [previewSurface, setPreviewSurface] = useState<"dark" | "light">("dark");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const effectiveRepoInput = onRepoInputChange ? repoInput : localRepoInput;
  const handleRepoChange = (value: string) => {
    if (onRepoInputChange) {
      onRepoInputChange(value);
    } else {
      setLocalRepoInput(value);
    }
  };

  const parsedRepo = useMemo(() => parseRepoInput(effectiveRepoInput), [effectiveRepoInput]);
  const isUsingFallbackRepo = !parsedRepo;
  const activeRepo = parsedRepo ?? {
    provider: "github" as const,
    owner: "CodeGraphContext",
    repo: "CodeGraphContext",
    fullPath: "CodeGraphContext/CodeGraphContext",
    host: "github.com",
  };

  const effectiveLabel = label.trim() || DEFAULT_BADGE_LABEL;

  const badgeOptions = useMemo(
    () => ({
      owner: activeRepo.owner,
      repo: activeRepo.repo,
      provider: activeRepo.provider,
      branch: branch.trim() || undefined,
      style,
      theme,
      label: effectiveLabel,
      metric,
    }),
    [activeRepo.owner, activeRepo.repo, activeRepo.provider, branch, style, theme, effectiveLabel, metric]
  );

  const snippets = useMemo(
    () => buildBadgeSnippets(badgeOptions, DEFAULT_BADGE_BASE_URL),
    [badgeOptions]
  );

  const previewSvg = useMemo(
    () =>
      renderBadgeSvg({
        label: effectiveLabel,
        message: getPreviewMessage(metric, previewState),
        style,
        theme,
      }),
    [effectiveLabel, metric, previewState, style, theme]
  );

  const previewDataUri = useMemo(
    () => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(previewSvg)}`,
    [previewSvg]
  );

  const handleCopy = async (key: string, text: string, title: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      toast.success(`${title} copied to clipboard`);
      window.setTimeout(() => {
        setCopiedKey((current) => (current === key ? null : current));
      }, 1800);
    } catch {
      toast.error("Failed to copy snippet");
    }
  };

  const snippetTabs: Array<{ key: keyof typeof snippets; label: string }> = [
    { key: "markdown", label: "Markdown" },
    { key: "html", label: "HTML" },
    { key: "rst", label: "reST" },
    { key: "asciidoc", label: "AsciiDoc" },
    { key: "url", label: "Direct URL" },
  ];

  return (
    <GlassCard className="p-6 md:p-8" hoverable={false}>
      <div className="flex flex-col gap-2 mb-6">
        <div className="flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-purple-300">
          <Sparkles className="h-3.5 w-3.5" />
          Dynamic SVG Badge
        </div>
        <h2 className="text-2xl font-bold text-white">README Badge Generator</h2>
        <p className="text-sm text-zinc-400">
          Live SVG badges served from the edge with registry status lookup and automatic fallback.
        </p>
      </div>

      {/* Live Preview */}
      <div
        className={`relative flex flex-col items-center justify-center rounded-2xl border p-8 mb-6 transition-colors ${
          previewSurface === "light"
            ? "bg-white border-zinc-200 text-zinc-900"
            : "bg-zinc-950/90 border-white/10 text-zinc-100"
        }`}
      >
        <div className="absolute top-3 right-3 flex items-center gap-1.5">
          <div className="flex rounded-lg border border-white/10 bg-black/50 p-0.5 backdrop-blur">
            <button
              type="button"
              onClick={() => setPreviewState("indexed")}
              className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                previewState === "indexed"
                  ? "bg-purple-600 text-white"
                  : "text-zinc-300 hover:text-white"
              }`}
            >
              Indexed
            </button>
            <button
              type="button"
              onClick={() => setPreviewState("explore")}
              className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                previewState === "explore"
                  ? "bg-cyan-600 text-white"
                  : "text-zinc-300 hover:text-white"
              }`}
            >
              Explore
            </button>
          </div>
          <button
            type="button"
            onClick={() => setPreviewSurface((s) => (s === "dark" ? "light" : "dark"))}
            aria-label={`Switch preview background to ${previewSurface === "dark" ? "light" : "dark"}`}
            className="rounded-lg border border-white/10 bg-black/50 p-1.5 text-zinc-200 hover:text-white backdrop-blur transition-colors"
          >
            {previewSurface === "dark" ? (
              <Sun className="h-3.5 w-3.5" />
            ) : (
              <Moon className="h-3.5 w-3.5" />
            )}
          </button>
        </div>

        <div className="py-4">
          <img
            src={previewDataUri}
            alt={`${effectiveLabel} badge preview for ${activeRepo.fullPath}`}
            className="h-auto max-w-full"
          />
        </div>

        <div className="mt-2 flex flex-wrap items-center justify-center gap-3 text-xs">
          <span className={previewSurface === "light" ? "text-zinc-600" : "text-zinc-400"}>
            Previewing{" "}
            <span className={previewSurface === "light" ? "font-mono text-zinc-900" : "font-mono text-purple-300"}>
              {activeRepo.fullPath}
            </span>
            {isUsingFallbackRepo ? " (example)" : ""}
          </span>
          <a
            href={snippets.url}
            target="_blank"
            rel="noopener noreferrer"
            className={`inline-flex items-center gap-1 font-medium transition-colors ${
              previewSurface === "light"
                ? "text-purple-700 hover:text-purple-900"
                : "text-cyan-400 hover:text-cyan-300"
            }`}
          >
            Test live URL
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </div>

      {/* Controls */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 mb-6">
        <div className="space-y-2 md:col-span-2 lg:col-span-3">
          <Label htmlFor="badge-repo-input" className="text-zinc-300">
            Repository (GitHub / GitLab URL or owner/repo)
          </Label>
          <Input
            id="badge-repo-input"
            value={effectiveRepoInput}
            onChange={(e) => handleRepoChange(e.target.value)}
            placeholder="CodeGraphContext/CodeGraphContext or https://gitlab.com/group/project"
            className="bg-zinc-950 border-white/10 text-white placeholder:text-zinc-500 focus-visible:ring-purple-500"
          />
          {effectiveRepoInput.trim() && !parsedRepo && (
            <p className="text-xs text-amber-400">
              Enter a valid repository like <span className="font-mono">owner/repo</span>, a GitHub URL, or a GitLab URL.
            </p>
          )}
        </div>

        <div className="space-y-2">
          <Label htmlFor="badge-style-select" className="text-zinc-300">
            Style
          </Label>
          <Select value={style} onValueChange={(v) => setStyle(v as BadgeStyle)}>
            <SelectTrigger
              id="badge-style-select"
              className="bg-zinc-950 border-white/10 text-white focus:ring-purple-500"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent className="bg-zinc-950 border-white/10 text-white">
              {BADGE_STYLES.map((item) => (
                <SelectItem key={item} value={item}>
                  {STYLE_LABELS[item]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div className="space-y-2">
          <Label htmlFor="badge-theme-select" className="text-zinc-300">
            Theme
          </Label>
          <Select value={theme} onValueChange={(v) => setTheme(v as BadgeTheme)}>
            <SelectTrigger
              id="badge-theme-select"
              className="bg-zinc-950 border-white/10 text-white focus:ring-purple-500"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent className="bg-zinc-950 border-white/10 text-white">
              {BADGE_THEMES.map((item) => (
                <SelectItem key={item} value={item}>
                  {THEME_LABELS[item]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div className="space-y-2">
          <Label htmlFor="badge-metric-select" className="text-zinc-300">
            Metric
          </Label>
          <Select value={metric} onValueChange={(v) => setMetric(v as BadgeMetric)}>
            <SelectTrigger
              id="badge-metric-select"
              className="bg-zinc-950 border-white/10 text-white focus:ring-purple-500"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent className="bg-zinc-950 border-white/10 text-white">
              {BADGE_METRICS.map((item) => (
                <SelectItem key={item} value={item}>
                  {METRIC_LABELS[item]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div className="space-y-2">
          <Label htmlFor="badge-label-input" className="text-zinc-300">
            Custom Label
          </Label>
          <Input
            id="badge-label-input"
            value={label}
            maxLength={60}
            onChange={(e) => setLabel(e.target.value)}
            placeholder={DEFAULT_BADGE_LABEL}
            className="bg-zinc-950 border-white/10 text-white placeholder:text-zinc-500 focus-visible:ring-purple-500"
          />
        </div>

        <div className="space-y-2 md:col-span-1 lg:col-span-2">
          <Label htmlFor="badge-branch-input" className="text-zinc-300">
            Branch <span className="text-zinc-500">(optional)</span>
          </Label>
          <Input
            id="badge-branch-input"
            value={branch}
            maxLength={120}
            onChange={(e) => setBranch(e.target.value)}
            placeholder="main (defaults to latest indexed bundle)"
            className="bg-zinc-950 border-white/10 text-white placeholder:text-zinc-500 focus-visible:ring-purple-500"
          />
        </div>
      </div>

      {/* Snippets */}
      <Tabs defaultValue="markdown" className="w-full">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <TabsList className="bg-zinc-950 border border-white/10 h-auto flex-wrap">
            {snippetTabs.map((tab) => (
              <TabsTrigger
                key={tab.key}
                value={tab.key}
                className="text-xs data-[state=active]:bg-purple-600 data-[state=active]:text-white"
              >
                {tab.label}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>

        {snippetTabs.map((tab) => {
          const content = snippets[tab.key];
          const isCopied = copiedKey === tab.key;
          return (
            <TabsContent key={tab.key} value={tab.key} className="mt-0">
              <div className="relative rounded-xl border border-white/10 bg-zinc-950 p-4 pr-24">
                <pre className="overflow-x-auto text-xs md:text-sm font-mono text-cyan-200 whitespace-pre-wrap break-all">
                  <code>{content}</code>
                </pre>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  onClick={() => handleCopy(tab.key, content, tab.label)}
                  className="absolute top-3 right-3 h-8 gap-1.5 bg-white/10 hover:bg-white/20 text-white border border-white/10"
                >
                  {isCopied ? (
                    <>
                      <Check className="h-3.5 w-3.5 text-emerald-400" />
                      Copied
                    </>
                  ) : (
                    <>
                      <Copy className="h-3.5 w-3.5" />
                      Copy
                    </>
                  )}
                </Button>
              </div>
            </TabsContent>
          );
        })}
      </Tabs>
    </GlassCard>
  );
};

export default BadgeGenerator;
