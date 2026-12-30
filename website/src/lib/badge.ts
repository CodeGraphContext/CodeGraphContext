export type BadgeStyle = "flat" | "flat-square" | "for-the-badge";
export type BadgeTheme = "purple" | "dark" | "light" | "cyan";
export type BadgeMetric = "auto" | "status" | "size" | "commit" | "explore";
export type BadgeProvider = "github" | "gitlab";

export interface BadgeOptions {
  owner: string;
  repo: string;
  provider?: BadgeProvider;
  branch?: string;
  style?: BadgeStyle;
  theme?: BadgeTheme;
  label?: string;
  metric?: BadgeMetric;
}

export interface BadgeRenderInput {
  label: string;
  message: string;
  style?: BadgeStyle;
  theme?: BadgeTheme;
  /** Optional override for the right segment fill color (e.g. error badges). */
  messageColor?: string;
  /** Optional accessible title; defaults to `${label}: ${message}`. */
  title?: string;
}

export interface BadgeSnippets {
  markdown: string;
  html: string;
  rst: string;
  asciidoc: string;
  url: string;
}

export const BADGE_STYLES: readonly BadgeStyle[] = ["flat-square", "flat", "for-the-badge"];
export const BADGE_THEMES: readonly BadgeTheme[] = ["purple", "dark", "cyan", "light"];
export const BADGE_METRICS: readonly BadgeMetric[] = ["auto", "status", "size", "commit", "explore"];

export const DEFAULT_BADGE_STYLE: BadgeStyle = "flat-square";
export const DEFAULT_BADGE_THEME: BadgeTheme = "purple";
export const DEFAULT_BADGE_METRIC: BadgeMetric = "auto";
export const DEFAULT_BADGE_LABEL = "Code Graph";
export const DEFAULT_BADGE_BASE_URL = "https://cgc.codes";

interface BadgeThemePalette {
  labelBg: string;
  labelText: string;
  labelShadow?: string;
  messageBg: string;
  messageText: string;
  messageShadow?: string;
  iconPrimary: string;
  iconSecondary: string;
  iconEdge: string;
  border?: string;
}

const THEME_PALETTES: Record<BadgeTheme, BadgeThemePalette> = {
  purple: {
    labelBg: "#1e1b2e",
    labelText: "#f5f3ff",
    labelShadow: "#0b0914",
    messageBg: "#7c3aed",
    messageText: "#ffffff",
    messageShadow: "#2e1065",
    iconPrimary: "#a78bfa",
    iconSecondary: "#22d3ee",
    iconEdge: "#c4b5fd",
  },
  dark: {
    labelBg: "#111827",
    labelText: "#f3f4f6",
    labelShadow: "#030712",
    messageBg: "#374151",
    messageText: "#f9fafb",
    messageShadow: "#111827",
    iconPrimary: "#a78bfa",
    iconSecondary: "#22d3ee",
    iconEdge: "#94a3b8",
  },
  light: {
    labelBg: "#f3f4f6",
    labelText: "#111827",
    messageBg: "#6d28d9",
    messageText: "#ffffff",
    messageShadow: "#2e1065",
    iconPrimary: "#6d28d9",
    iconSecondary: "#0e7490",
    iconEdge: "#7c3aed",
    border: "#d1d5db",
  },
  cyan: {
    labelBg: "#0f172a",
    labelText: "#ecfeff",
    labelShadow: "#020617",
    messageBg: "#0e7490",
    messageText: "#ffffff",
    messageShadow: "#083344",
    iconPrimary: "#22d3ee",
    iconSecondary: "#a78bfa",
    iconEdge: "#67e8f9",
  },
};

const CHAR_WIDTH_UNITS: Record<string, number> = {
  " ": 3.8,
  "!": 4.2,
  '"': 5.0,
  "#": 9.0,
  "$": 7.0,
  "%": 10.5,
  "&": 8.0,
  "'": 3.2,
  "(": 5.0,
  ")": 5.0,
  "*": 6.0,
  "+": 8.5,
  ",": 3.8,
  "-": 5.0,
  ".": 3.8,
  "/": 4.8,
  ":": 4.0,
  ";": 4.0,
  "<": 8.5,
  "=": 8.5,
  ">": 8.5,
  "?": 6.2,
  "@": 10.5,
  "[": 5.0,
  "\\": 4.8,
  "]": 5.0,
  "_": 6.5,
  "`": 4.5,
  "{": 5.5,
  "|": 4.5,
  "}": 5.5,
  "~": 8.5,
  "·": 4.0,
  "•": 4.8,
  "—": 10.0,
  "–": 7.5,
};

/** Escape text for safe interpolation into XML/SVG/HTML attributes and elements. */
export function escapeXml(value: string): string {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

/** Deterministic proportional text width estimate for Verdana/DejaVu Sans badges. */
export function measureTextWidth(text: string, fontSize: number, uppercase = false): number {
  const sample = uppercase ? text.toUpperCase() : text;
  if (!sample) return 0;

  let units = 0;
  for (const ch of sample) {
    if (CHAR_WIDTH_UNITS[ch] !== undefined) {
      units += CHAR_WIDTH_UNITS[ch];
    } else if (/[ilIj1ft]/.test(ch)) {
      units += ch === "t" ? 4.8 : ch === "f" ? 4.6 : ch === "1" ? 6.8 : 3.6;
    } else if (/[mwMW]/.test(ch)) {
      units += ch === "M" || ch === "W" ? 9.8 : 10.2;
    } else if (/[A-Z]/.test(ch)) {
      units += uppercase ? 8.1 : 7.8;
    } else if (/[0-9]/.test(ch)) {
      units += 7.0;
    } else if (/[a-z]/.test(ch)) {
      units += 6.5;
    } else {
      units += 7.2;
    }
  }

  const scaled = (units * fontSize) / 11;
  const letterSpacingExtra = uppercase ? Math.max(0, sample.length - 1) * 0.65 : 0;
  return Math.ceil(scaled + letterSpacingExtra);
}

export function normalizeBadgeStyle(value?: string): BadgeStyle {
  return BADGE_STYLES.includes(value as BadgeStyle)
    ? (value as BadgeStyle)
    : DEFAULT_BADGE_STYLE;
}

export function normalizeBadgeTheme(value?: string): BadgeTheme {
  return BADGE_THEMES.includes(value as BadgeTheme)
    ? (value as BadgeTheme)
    : DEFAULT_BADGE_THEME;
}

export function normalizeBadgeMetric(value?: string): BadgeMetric {
  return BADGE_METRICS.includes(value as BadgeMetric)
    ? (value as BadgeMetric)
    : DEFAULT_BADGE_METRIC;
}

function renderGraphIcon(x: number, y: number, size: number, palette: BadgeThemePalette): string {
  const scale = (size / 14).toFixed(4);
  return (
    `<g transform="translate(${x} ${y}) scale(${scale})" aria-hidden="true">` +
    `<line x1="3" y1="10.5" x2="7" y2="3" stroke="${palette.iconEdge}" stroke-width="1.5" stroke-linecap="round" opacity="0.85"/>` +
    `<line x1="7" y1="3" x2="11" y2="10.5" stroke="${palette.iconEdge}" stroke-width="1.5" stroke-linecap="round" opacity="0.85"/>` +
    `<line x1="3" y1="10.5" x2="11" y2="10.5" stroke="${palette.iconEdge}" stroke-width="1.35" stroke-linecap="round" opacity="0.65"/>` +
    `<circle cx="7" cy="3" r="2.1" fill="${palette.iconSecondary}"/>` +
    `<circle cx="3" cy="10.5" r="2" fill="${palette.iconPrimary}"/>` +
    `<circle cx="11" cy="10.5" r="2" fill="${palette.iconPrimary}"/>` +
    `</g>`
  );
}

/** Render a crisp shields.io-inspired SVG badge with the CodeGraphContext graph mark. */
export function renderBadgeSvg(input: BadgeRenderInput): string {
  const style = normalizeBadgeStyle(input.style);
  const theme = normalizeBadgeTheme(input.theme);
  const palette = THEME_PALETTES[theme];

  const isForTheBadge = style === "for-the-badge";
  const isFlat = style === "flat";
  const height = isForTheBadge ? 28 : 20;
  const radius = isFlat ? 3 : 0;
  const fontSize = isForTheBadge ? 10 : 11;

  const rawLabel = input.label;
  const rawMessage = input.message;
  const displayLabel = isForTheBadge ? rawLabel.toUpperCase() : rawLabel;
  const displayMessage = isForTheBadge ? rawMessage.toUpperCase() : rawMessage;
  const accessibleTitle = input.title ?? `${rawLabel}: ${rawMessage}`;

  const iconSize = isForTheBadge ? 14 : 13;
  const iconX = isForTheBadge ? 9 : 6;
  const iconY = (height - iconSize) / 2;
  const iconGap = isForTheBadge ? 6 : 5;
  const padX = isForTheBadge ? 10 : 7;

  const labelTextWidth = measureTextWidth(displayLabel, fontSize, isForTheBadge);
  const messageTextWidth = measureTextWidth(displayMessage, fontSize, isForTheBadge);

  const hasLabel = displayLabel.length > 0;
  const leftWidth = hasLabel
    ? iconX + iconSize + iconGap + labelTextWidth + padX
    : iconX + iconSize + iconX;
  const rightWidth = messageTextWidth + padX * 2;
  const totalWidth = leftWidth + rightWidth;

  const labelCenterX = hasLabel
    ? iconX + iconSize + iconGap + labelTextWidth / 2
    : leftWidth / 2;
  const messageCenterX = leftWidth + rightWidth / 2;
  const textY = isForTheBadge ? 17.5 : 14;
  const messageFill = input.messageColor || palette.messageBg;

  const escapedTitle = escapeXml(accessibleTitle);
  const escapedLabel = escapeXml(displayLabel);
  const escapedMessage = escapeXml(displayMessage);

  const fontWeight = isForTheBadge ? "700" : "500";
  const messageFontWeight = isForTheBadge ? "700" : "600";
  const letterSpacingAttr = isForTheBadge ? ' letter-spacing="0.6"' : "";

  const gradientDef = isFlat
    ? `<linearGradient id="s" x2="0" y2="100%">` +
      `<stop offset="0" stop-color="#bbb" stop-opacity=".12"/>` +
      `<stop offset="1" stop-opacity=".12"/>` +
      `</linearGradient>`
    : "";

  const clipDef =
    radius > 0
      ? `<clipPath id="r"><rect width="${totalWidth}" height="${height}" rx="${radius}" fill="#fff"/></clipPath>`
      : "";

  const defs = gradientDef || clipDef ? `<defs>${gradientDef}${clipDef}</defs>` : "";
  const clipAttr = radius > 0 ? ' clip-path="url(#r)"' : "";
  const borderOverlay = palette.border
    ? `<rect x="0.5" y="0.5" width="${totalWidth - 1}" height="${height - 1}" rx="${Math.max(0, radius - 0.5)}" fill="none" stroke="${palette.border}" stroke-width="1"/>`
    : "";

  const labelShadowEl =
    hasLabel && palette.labelShadow && !isForTheBadge
      ? `<text x="${labelCenterX}" y="${textY + 1}" fill="${palette.labelShadow}" fill-opacity=".35">${escapedLabel}</text>`
      : "";
  const messageShadowEl =
    palette.messageShadow && !isForTheBadge
      ? `<text x="${messageCenterX}" y="${textY + 1}" fill="${palette.messageShadow}" fill-opacity=".35">${escapedMessage}</text>`
      : "";

  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${totalWidth}" height="${height}" role="img" aria-label="${escapedTitle}">`,
    `<title>${escapedTitle}</title>`,
    defs,
    `<g${clipAttr}>`,
    `<rect width="${leftWidth}" height="${height}" fill="${palette.labelBg}"/>`,
    `<rect x="${leftWidth}" width="${rightWidth}" height="${height}" fill="${escapeXml(messageFill)}"/>`,
    isFlat ? `<rect width="${totalWidth}" height="${height}" fill="url(#s)"/>` : "",
    borderOverlay,
    `</g>`,
    renderGraphIcon(iconX, iconY, iconSize, palette),
    `<g text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" text-rendering="geometricPrecision" font-size="${fontSize}"${letterSpacingAttr}>`,
    labelShadowEl,
    hasLabel
      ? `<text x="${labelCenterX}" y="${textY}" fill="${palette.labelText}" font-weight="${fontWeight}">${escapedLabel}</text>`
      : "",
    messageShadowEl,
    `<text x="${messageCenterX}" y="${textY}" fill="${palette.messageText}" font-weight="${messageFontWeight}">${escapedMessage}</text>`,
    `</g>`,
    `</svg>`,
  ].join("");
}

function normalizeBaseUrl(baseUrl: string): string {
  return baseUrl.trim().replace(/\/+$/, "") || DEFAULT_BADGE_BASE_URL;
}

function encodePathSegments(path: string): string {
  return path
    .split("/")
    .filter(Boolean)
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

/** Build the canonical dynamic SVG badge URL with only non-default query parameters. */
export function buildBadgeUrl(
  options: BadgeOptions,
  baseUrl: string = DEFAULT_BADGE_BASE_URL
): string {
  const base = normalizeBaseUrl(baseUrl);
  const owner = options.owner.trim();
  const repo = options.repo.trim().replace(/\.svg$/i, "");
  const provider = options.provider || "github";
  const branch = options.branch?.trim();
  const style = options.style ?? DEFAULT_BADGE_STYLE;
  const theme = options.theme ?? DEFAULT_BADGE_THEME;
  const metric = options.metric ?? DEFAULT_BADGE_METRIC;
  const label = options.label?.trim();

  const params = new URLSearchParams();
  let path: string;

  if (provider === "gitlab" && owner.includes("/")) {
    path = `${base}/api/badge`;
    params.set("owner", owner);
    params.set("repo", repo);
    params.set("provider", "gitlab");
  } else {
    path = `${base}/badge/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}.svg`;
    if (provider === "gitlab") {
      params.set("provider", "gitlab");
    }
  }

  if (branch) params.set("branch", branch);
  if (style !== DEFAULT_BADGE_STYLE) params.set("style", style);
  if (theme !== DEFAULT_BADGE_THEME) params.set("theme", theme);
  if (label && label !== DEFAULT_BADGE_LABEL) params.set("label", label);
  if (metric !== DEFAULT_BADGE_METRIC) params.set("metric", metric);

  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

/** Build the interactive explorer URL that clicking the README badge opens. */
export function buildBadgeTargetUrl(
  options: BadgeOptions,
  baseUrl: string = DEFAULT_BADGE_BASE_URL
): string {
  const base = normalizeBaseUrl(baseUrl);
  const owner = options.owner.trim();
  const repo = options.repo.trim().replace(/\.svg$/i, "");
  const provider = options.provider || "github";

  if (provider === "gitlab") {
    return `${base}/gitlab/${encodePathSegments(owner)}/${encodeURIComponent(repo)}`;
  }
  return `${base}/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`;
}

/** Generate copy-paste README snippets for a configured badge. */
export function buildBadgeSnippets(
  options: BadgeOptions,
  baseUrl: string = DEFAULT_BADGE_BASE_URL
): BadgeSnippets {
  const url = buildBadgeUrl(options, baseUrl);
  const targetUrl = buildBadgeTargetUrl(options, baseUrl);
  const label = options.label?.trim() || DEFAULT_BADGE_LABEL;
  const fullRepo = `${options.owner.trim()}/${options.repo.trim().replace(/\.svg$/i, "")}`;
  const alt = `${label} — ${fullRepo}`;

  return {
    markdown: `[![${alt}](${url})](${targetUrl})`,
    html: `<a href="${escapeXml(targetUrl)}"><img src="${escapeXml(url)}" alt="${escapeXml(alt)}" /></a>`,
    rst: `.. image:: ${url}\n   :target: ${targetUrl}\n   :alt: ${alt}`,
    asciidoc: `image:${url}[${alt},link=${targetUrl}]`,
    url,
  };
}
