export type EmbedTheme = "dark" | "light";
export type EmbedLayout = "2d" | "3d";
export type EmbedPresetId = "compact" | "standard" | "wide" | "tall";
export type EmbedProvider = "github" | "gitlab";

export interface EmbedPreset {
  id: EmbedPresetId;
  label: string;
  description: string;
  width: string;
  height: string;
  numericWidth: number | null;
  numericHeight: number;
}

export interface EmbedOptions {
  owner: string;
  repo: string;
  provider?: EmbedProvider;
  theme?: EmbedTheme;
  layout?: EmbedLayout;
  branch?: string;
  bundleUrl?: string;
  hideHeader?: boolean;
  showLabels?: boolean;
  maxNodes?: number;
  width?: string;
  height?: string;
}

export interface ParsedEmbedParams {
  theme: EmbedTheme;
  layout: EmbedLayout;
  branch?: string;
  bundleUrl?: string;
  hideHeader: boolean;
  showLabels: boolean;
  maxNodes: number;
}

export interface EmbedSnippets {
  url: string;
  iframe: string;
  markdown: string;
  mdx: string;
  htmlCard: string;
}

export const DEFAULT_EMBED_BASE_URL = "https://cgc.codes";
export const DEFAULT_EMBED_THEME: EmbedTheme = "dark";
export const DEFAULT_EMBED_LAYOUT: EmbedLayout = "2d";
export const DEFAULT_EMBED_MAX_NODES = 600;
export const MIN_EMBED_MAX_NODES = 50;
export const MAX_EMBED_MAX_NODES = 5000;
export const DEFAULT_EMBED_WIDTH = "800";
export const DEFAULT_EMBED_HEIGHT = "500";

export const EMBED_PRESETS: readonly EmbedPreset[] = [
  {
    id: "compact",
    label: "Compact",
    description: "640 × 400 px",
    width: "640",
    height: "400",
    numericWidth: 640,
    numericHeight: 400,
  },
  {
    id: "standard",
    label: "Standard",
    description: "800 × 500 px",
    width: "800",
    height: "500",
    numericWidth: 800,
    numericHeight: 500,
  },
  {
    id: "wide",
    label: "Wide",
    description: "100% × 540 px",
    width: "100%",
    height: "540",
    numericWidth: null,
    numericHeight: 540,
  },
  {
    id: "tall",
    label: "Tall",
    description: "100% × 680 px",
    width: "100%",
    height: "680",
    numericWidth: null,
    numericHeight: 680,
  },
] as const;

export function getEmbedPreset(id: EmbedPresetId): EmbedPreset {
  return EMBED_PRESETS.find((preset) => preset.id === id) ?? EMBED_PRESETS[1];
}

function stripTrailingSlash(url: string): string {
  return url.replace(/\/+$/, "");
}

function encodePathSegments(path: string): string {
  return path
    .split("/")
    .filter(Boolean)
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

/**
 * Validate a URL string so only safe http(s) or single-slash/dot relative URLs
 * are allowed. Rejects `javascript:`, `data:`, `vbscript:`, protocol-relative
 * `//...`, control characters, and malformed strings.
 */
export function validateSafeUrl(raw: string | null | undefined): string | undefined {
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return undefined;

  // Reject ASCII control characters anywhere in the value (prevents scheme smuggling)
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001F\u007F]/.test(trimmed)) return undefined;

  // Reject protocol-relative URLs like //evil.com/x.json
  if (trimmed.startsWith("//")) return undefined;

  // Allow safe relative paths
  if (trimmed.startsWith("/") || trimmed.startsWith("./") || trimmed.startsWith("../")) {
    return trimmed;
  }

  // Only allow explicit http: or https: absolute URLs
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.toString();
    }
    return undefined;
  } catch {
    return undefined;
  }
}

export function escapeHtmlAttr(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function normalizeCssDimension(raw: string | undefined, fallback: string): string {
  const value = (raw ?? "").trim();
  if (!value) return fallback;
  if (/^\d+$/.test(value)) return `${value}px`;
  if (/^\d+(?:\.\d+)?(px|%|vh|vw|rem|em)$/i.test(value)) return value;
  return fallback;
}

function normalizeHtmlDimensionAttr(raw: string | undefined, fallback: string): string {
  const value = (raw ?? "").trim();
  if (!value) return fallback;
  if (/^\d+$/.test(value)) return value;
  if (/^\d+%$/.test(value)) return value;
  if (/^(\d+)px$/i.test(value)) return value.replace(/px$/i, "");
  return fallback;
}

function parseBooleanParam(value: string | null | undefined, fallback: boolean): boolean {
  if (value == null) return fallback;
  const normalized = value.trim().toLowerCase();
  if (normalized === "1" || normalized === "true" || normalized === "yes") return true;
  if (normalized === "0" || normalized === "false" || normalized === "no") return false;
  return fallback;
}

function clampMaxNodes(raw: number | string | null | undefined): number {
  if (raw == null || raw === "") return DEFAULT_EMBED_MAX_NODES;
  const parsed = typeof raw === "number" ? raw : Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed)) return DEFAULT_EMBED_MAX_NODES;
  return Math.max(MIN_EMBED_MAX_NODES, Math.min(MAX_EMBED_MAX_NODES, Math.round(parsed)));
}

function toSearchParams(
  input: URLSearchParams | string | Record<string, string | null | undefined>
): URLSearchParams {
  if (input instanceof URLSearchParams) return input;
  if (typeof input === "string") return new URLSearchParams(input);
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(input)) {
    if (value != null) params.set(key, value);
  }
  return params;
}

/**
 * Safely parse embed query string parameters into typed, validated options.
 */
export function parseEmbedParams(
  searchParams: URLSearchParams | string | Record<string, string | null | undefined>
): ParsedEmbedParams {
  const params = toSearchParams(searchParams);

  const rawTheme = params.get("theme")?.trim().toLowerCase();
  const theme: EmbedTheme = rawTheme === "light" ? "light" : DEFAULT_EMBED_THEME;

  const rawLayout = params.get("layout")?.trim().toLowerCase();
  const layout: EmbedLayout = rawLayout === "3d" ? "3d" : DEFAULT_EMBED_LAYOUT;

  const rawBranch = params.get("branch")?.trim();
  const branch = rawBranch ? rawBranch.slice(0, 128) : undefined;

  const bundleUrl = validateSafeUrl(params.get("bundle_url"));

  const hideHeader = parseBooleanParam(params.get("hideHeader"), false);
  const showLabels = parseBooleanParam(params.get("showLabels"), false);
  const maxNodes = clampMaxNodes(params.get("maxNodes"));

  return {
    theme,
    layout,
    ...(branch ? { branch } : {}),
    ...(bundleUrl ? { bundleUrl } : {}),
    hideHeader,
    showLabels,
    maxNodes,
  };
}

function buildEmbedQueryString(options: EmbedOptions): string {
  const params = new URLSearchParams();

  if (options.theme && options.theme !== DEFAULT_EMBED_THEME) {
    params.set("theme", options.theme);
  }
  if (options.layout && options.layout !== DEFAULT_EMBED_LAYOUT) {
    params.set("layout", options.layout);
  }
  const branch = options.branch?.trim();
  if (branch) {
    params.set("branch", branch);
  }
  const safeBundleUrl = validateSafeUrl(options.bundleUrl);
  if (safeBundleUrl) {
    params.set("bundle_url", safeBundleUrl);
  }
  if (options.hideHeader) {
    params.set("hideHeader", "1");
  }
  if (options.showLabels) {
    params.set("showLabels", "1");
  }
  if (options.maxNodes !== undefined) {
    const clamped = clampMaxNodes(options.maxNodes);
    if (clamped !== DEFAULT_EMBED_MAX_NODES) {
      params.set("maxNodes", String(clamped));
    }
  }

  const query = params.toString();
  return query ? `?${query}` : "";
}

function getRepoRouteSegment(options: EmbedOptions): string {
  const provider: EmbedProvider = options.provider === "gitlab" ? "gitlab" : "github";
  const ownerPath = encodePathSegments(options.owner);
  const repoName = encodeURIComponent(options.repo.trim());
  const fullPath = ownerPath ? `${ownerPath}/${repoName}` : repoName;
  return provider === "gitlab" ? `/gitlab/${fullPath}` : `/${fullPath}`;
}

/**
 * Build a relative `/embed/...` path containing only non-default query params.
 */
export function buildEmbedPath(options: EmbedOptions): string {
  return `/embed${getRepoRouteSegment(options)}${buildEmbedQueryString(options)}`;
}

/**
 * Build the absolute embed URL (default base: `https://cgc.codes`).
 */
export function buildEmbedUrl(
  options: EmbedOptions,
  baseUrl: string = DEFAULT_EMBED_BASE_URL
): string {
  return `${stripTrailingSlash(baseUrl)}${buildEmbedPath(options)}`;
}

/**
 * Build the full interactive explorer URL for the repository.
 */
export function buildFullExploreUrl(
  options: EmbedOptions,
  baseUrl: string = DEFAULT_EMBED_BASE_URL
): string {
  const query = new URLSearchParams();
  const safeBundleUrl = validateSafeUrl(options.bundleUrl);
  if (safeBundleUrl) {
    query.set("bundle_url", safeBundleUrl);
  }
  const qs = query.toString();
  return `${stripTrailingSlash(baseUrl)}${getRepoRouteSegment(options)}${qs ? `?${qs}` : ""}`;
}

/**
 * Generate copy-pasteable embed snippets for HTML iframes, MDX/docs frameworks,
 * standalone HTML cards, GitHub READMEs (fallback note), and direct URLs.
 */
export function buildEmbedSnippets(
  options: EmbedOptions,
  baseUrl: string = DEFAULT_EMBED_BASE_URL
): EmbedSnippets {
  const cleanBase = stripTrailingSlash(baseUrl);
  const url = buildEmbedUrl(options, cleanBase);
  const exploreUrl = buildFullExploreUrl(options, cleanBase);
  const displayName = `${options.owner.replace(/^\/+|\/+$/g, "")}/${options.repo.trim()}`;
  const theme: EmbedTheme = options.theme === "light" ? "light" : "dark";
  const widthAttr = normalizeHtmlDimensionAttr(options.width, DEFAULT_EMBED_WIDTH);
  const heightAttr = normalizeHtmlDimensionAttr(options.height, DEFAULT_EMBED_HEIGHT);
  const widthCss = normalizeCssDimension(options.width, `${DEFAULT_EMBED_WIDTH}px`);
  const heightCss = normalizeCssDimension(options.height, `${DEFAULT_EMBED_HEIGHT}px`);
  const safeTitle = escapeHtmlAttr(`${displayName} — Interactive Code Graph`);
  const safeUrl = escapeHtmlAttr(url);
  const safeExploreUrl = escapeHtmlAttr(exploreUrl);
  const safeDisplayName = escapeHtmlAttr(displayName);

  const borderColor = theme === "light" ? "rgba(15, 23, 42, 0.12)" : "rgba(255, 255, 255, 0.12)";
  const bgColor = theme === "light" ? "#f8fafc" : "#06060a";
  const mutedColor = theme === "light" ? "#475569" : "#94a3b8";
  const linkColor = theme === "light" ? "#6d28d9" : "#a78bfa";

  const iframe = [
    `<iframe`,
    `  src="${safeUrl}"`,
    `  title="${safeTitle}"`,
    `  width="${escapeHtmlAttr(widthAttr)}"`,
    `  height="${escapeHtmlAttr(heightAttr)}"`,
    `  loading="lazy"`,
    `  allow="fullscreen"`,
    `  style="border: 1px solid ${borderColor}; border-radius: 12px; background: ${bgColor}; max-width: 100%; overflow: hidden;"`,
    `></iframe>`,
  ].join("\n");

  const isNestedOwner = options.owner.includes("/");
  const isGitlab = options.provider === "gitlab";
  const badgeQuery = new URLSearchParams();
  if (isGitlab) badgeQuery.set("provider", "gitlab");
  if (options.branch?.trim()) badgeQuery.set("branch", options.branch.trim());
  const badgeUrl =
    isGitlab && isNestedOwner
      ? `${cleanBase}/api/badge?owner=${encodeURIComponent(options.owner)}&repo=${encodeURIComponent(options.repo.trim())}${badgeQuery.toString() ? `&${badgeQuery.toString()}` : ""}`
      : `${cleanBase}/badge/${encodePathSegments(options.owner)}/${encodeURIComponent(options.repo.trim())}.svg${badgeQuery.toString() ? `?${badgeQuery.toString()}` : ""}`;
  const markdown = [
    `<!-- GitHub strips <iframe> tags in READMEs. Use this linked badge or preview CTA instead,`,
    `     and embed the interactive iframe on your docs site, GitHub Pages, or blog. -->`,
    `[![Explore ${displayName} Code Graph](${badgeUrl})](${exploreUrl})`,
    ``,
    `[Open interactive code graph for ${displayName}](${exploreUrl}) · [Direct embed view](${url})`,
  ].join("\n");

  const mdx = [
    `<div style={{ width: "${widthCss}", maxWidth: "100%", margin: "1.5rem 0" }}>`,
    `  <iframe`,
    `    src="${safeUrl}"`,
    `    title="${safeTitle}"`,
    `    loading="lazy"`,
    `    allow="fullscreen"`,
    `    allowFullScreen`,
    `    style={{`,
    `      width: "100%",`,
    `      height: "${heightCss}",`,
    `      border: "1px solid ${borderColor}",`,
    `      borderRadius: "12px",`,
    `      background: "${bgColor}",`,
    `      display: "block",`,
    `    }}`,
    `  />`,
    `</div>`,
  ].join("\n");

  const htmlCard = [
    `<figure style="margin: 0; max-width: ${widthCss}; width: 100%; font-family: ui-sans-serif, system-ui, sans-serif;">`,
    `  <iframe`,
    `    src="${safeUrl}"`,
    `    title="${safeTitle}"`,
    `    width="100%"`,
    `    height="${escapeHtmlAttr(heightAttr)}"`,
    `    loading="lazy"`,
    `    allow="fullscreen"`,
    `    style="display: block; width: 100%; height: ${heightCss}; border: 1px solid ${borderColor}; border-radius: 12px; background: ${bgColor}; overflow: hidden;"`,
    `  ></iframe>`,
    `  <figcaption style="display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 8px 4px 0; font-size: 12px; color: ${mutedColor};">`,
    `    <span>Interactive code graph for <strong>${safeDisplayName}</strong></span>`,
    `    <a href="${safeExploreUrl}" target="_blank" rel="noopener noreferrer" style="color: ${linkColor}; text-decoration: none; font-weight: 600;">Explore full graph &rarr;</a>`,
    `  </figcaption>`,
    `</figure>`,
  ].join("\n");

  return {
    url,
    iframe,
    markdown,
    mdx,
    htmlCard,
  };
}
