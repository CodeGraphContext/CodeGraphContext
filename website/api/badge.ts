// api/badge.ts
// Vercel serverless endpoint serving dynamic SVG README badges for CodeGraphContext.
// Self-contained (no imports from ../src) so Vercel bundling never trips over tsconfig paths.

type BadgeStyle = 'flat' | 'flat-square' | 'for-the-badge';
type BadgeTheme = 'purple' | 'dark' | 'light' | 'cyan';
type BadgeMetric = 'auto' | 'status' | 'size' | 'commit' | 'explore';

interface ManifestBundle {
  repo?: string;
  branch?: string;
  commit?: string;
  size?: string;
  generated_at?: string;
}

interface ManifestCache {
  bundles: ManifestBundle[];
  fetchedAt: number;
}

interface ThemePalette {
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

const VALID_STYLES: readonly BadgeStyle[] = ['flat', 'flat-square', 'for-the-badge'];
const VALID_THEMES: readonly BadgeTheme[] = ['purple', 'dark', 'light', 'cyan'];
const VALID_METRICS: readonly BadgeMetric[] = ['auto', 'status', 'size', 'commit', 'explore'];

const DEFAULT_STYLE: BadgeStyle = 'flat-square';
const DEFAULT_THEME: BadgeTheme = 'purple';
const DEFAULT_METRIC: BadgeMetric = 'auto';
const DEFAULT_LABEL = 'Code Graph';
const ERROR_COLOR = '#b91c1c';

const MANIFEST_CACHE_TTL_MS = 5 * 60 * 1000;
const MANIFEST_TIMEOUT_MS = 2500;
const SAFE_SEGMENT_RE = /^[a-zA-Z0-9._-]+$/;
const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]/g;

let manifestCache: ManifestCache | null = null;

const THEME_PALETTES: Record<BadgeTheme, ThemePalette> = {
  purple: {
    labelBg: '#1e1b2e',
    labelText: '#f5f3ff',
    labelShadow: '#0b0914',
    messageBg: '#7c3aed',
    messageText: '#ffffff',
    messageShadow: '#2e1065',
    iconPrimary: '#a78bfa',
    iconSecondary: '#22d3ee',
    iconEdge: '#c4b5fd',
  },
  dark: {
    labelBg: '#111827',
    labelText: '#f3f4f6',
    labelShadow: '#030712',
    messageBg: '#374151',
    messageText: '#f9fafb',
    messageShadow: '#111827',
    iconPrimary: '#a78bfa',
    iconSecondary: '#22d3ee',
    iconEdge: '#94a3b8',
  },
  light: {
    labelBg: '#f3f4f6',
    labelText: '#111827',
    messageBg: '#6d28d9',
    messageText: '#ffffff',
    messageShadow: '#2e1065',
    iconPrimary: '#6d28d9',
    iconSecondary: '#0e7490',
    iconEdge: '#7c3aed',
    border: '#d1d5db',
  },
  cyan: {
    labelBg: '#0f172a',
    labelText: '#ecfeff',
    labelShadow: '#020617',
    messageBg: '#0e7490',
    messageText: '#ffffff',
    messageShadow: '#083344',
    iconPrimary: '#22d3ee',
    iconSecondary: '#a78bfa',
    iconEdge: '#67e8f9',
  },
};

const CHAR_WIDTH_UNITS: Record<string, number> = {
  ' ': 3.8,
  '!': 4.2,
  '"': 5.0,
  '#': 9.0,
  '$': 7.0,
  '%': 10.5,
  '&': 8.0,
  "'": 3.2,
  '(': 5.0,
  ')': 5.0,
  '*': 6.0,
  '+': 8.5,
  ',': 3.8,
  '-': 5.0,
  '.': 3.8,
  '/': 4.8,
  ':': 4.0,
  ';': 4.0,
  '<': 8.5,
  '=': 8.5,
  '>': 8.5,
  '?': 6.2,
  '@': 10.5,
  '[': 5.0,
  '\\': 4.8,
  ']': 5.0,
  '_': 6.5,
  '`': 4.5,
  '{': 5.5,
  '|': 4.5,
  '}': 5.5,
  '~': 8.5,
  '·': 4.0,
  '•': 4.8,
  '—': 10.0,
  '–': 7.5,
};

function escapeXml(value: string): string {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function measureTextWidth(text: string, fontSize: number, uppercase = false): number {
  const sample = uppercase ? text.toUpperCase() : text;
  if (!sample) return 0;

  let units = 0;
  for (const ch of sample) {
    if (CHAR_WIDTH_UNITS[ch] !== undefined) {
      units += CHAR_WIDTH_UNITS[ch];
    } else if (/[ilIj1ft]/.test(ch)) {
      units += ch === 't' ? 4.8 : ch === 'f' ? 4.6 : ch === '1' ? 6.8 : 3.6;
    } else if (/[mwMW]/.test(ch)) {
      units += ch === 'M' || ch === 'W' ? 9.8 : 10.2;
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

function renderGraphIcon(x: number, y: number, size: number, palette: ThemePalette): string {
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

function renderBadgeSvg(options: {
  label: string;
  message: string;
  style: BadgeStyle;
  theme: BadgeTheme;
  messageColor?: string;
}): string {
  const palette = THEME_PALETTES[options.theme];
  const isForTheBadge = options.style === 'for-the-badge';
  const isFlat = options.style === 'flat';
  const height = isForTheBadge ? 28 : 20;
  const radius = isFlat ? 3 : 0;
  const fontSize = isForTheBadge ? 10 : 11;

  const displayLabel = isForTheBadge ? options.label.toUpperCase() : options.label;
  const displayMessage = isForTheBadge ? options.message.toUpperCase() : options.message;
  const accessibleTitle = `${options.label}: ${options.message}`;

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
  const messageFill = options.messageColor || palette.messageBg;

  const escapedTitle = escapeXml(accessibleTitle);
  const escapedLabel = escapeXml(displayLabel);
  const escapedMessage = escapeXml(displayMessage);

  const fontWeight = isForTheBadge ? '700' : '500';
  const messageFontWeight = isForTheBadge ? '700' : '600';
  const letterSpacingAttr = isForTheBadge ? ' letter-spacing="0.6"' : '';

  const gradientDef = isFlat
    ? '<linearGradient id="s" x2="0" y2="100%">' +
      '<stop offset="0" stop-color="#bbb" stop-opacity=".12"/>' +
      '<stop offset="1" stop-opacity=".12"/>' +
      '</linearGradient>'
    : '';

  const clipDef =
    radius > 0
      ? `<clipPath id="r"><rect width="${totalWidth}" height="${height}" rx="${radius}" fill="#fff"/></clipPath>`
      : '';

  const defs = gradientDef || clipDef ? `<defs>${gradientDef}${clipDef}</defs>` : '';
  const clipAttr = radius > 0 ? ' clip-path="url(#r)"' : '';
  const borderOverlay = palette.border
    ? `<rect x="0.5" y="0.5" width="${totalWidth - 1}" height="${height - 1}" rx="${Math.max(0, radius - 0.5)}" fill="none" stroke="${palette.border}" stroke-width="1"/>`
    : '';

  const labelShadowEl =
    hasLabel && palette.labelShadow && !isForTheBadge
      ? `<text x="${labelCenterX}" y="${textY + 1}" fill="${palette.labelShadow}" fill-opacity=".35">${escapedLabel}</text>`
      : '';
  const messageShadowEl =
    palette.messageShadow && !isForTheBadge
      ? `<text x="${messageCenterX}" y="${textY + 1}" fill="${palette.messageShadow}" fill-opacity=".35">${escapedMessage}</text>`
      : '';

  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${totalWidth}" height="${height}" role="img" aria-label="${escapedTitle}">`,
    `<title>${escapedTitle}</title>`,
    defs,
    `<g${clipAttr}>`,
    `<rect width="${leftWidth}" height="${height}" fill="${palette.labelBg}"/>`,
    `<rect x="${leftWidth}" width="${rightWidth}" height="${height}" fill="${escapeXml(messageFill)}"/>`,
    isFlat ? `<rect width="${totalWidth}" height="${height}" fill="url(#s)"/>` : '',
    borderOverlay,
    `</g>`,
    renderGraphIcon(iconX, iconY, iconSize, palette),
    `<g text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" text-rendering="geometricPrecision" font-size="${fontSize}"${letterSpacingAttr}>`,
    labelShadowEl,
    hasLabel
      ? `<text x="${labelCenterX}" y="${textY}" fill="${palette.labelText}" font-weight="${fontWeight}">${escapedLabel}</text>`
      : '',
    messageShadowEl,
    `<text x="${messageCenterX}" y="${textY}" fill="${palette.messageText}" font-weight="${messageFontWeight}">${escapedMessage}</text>`,
    `</g>`,
    `</svg>`,
  ].join('');
}

function getQueryParam(query: Record<string, any> | undefined, key: string): string {
  const value = query?.[key];
  if (Array.isArray(value)) {
    return typeof value[0] === 'string' ? value[0] : '';
  }
  return typeof value === 'string' ? value : '';
}

function sanitizeText(raw: string, maxLength: number): string {
  return raw.replace(CONTROL_CHARS_RE, '').trim().slice(0, maxLength);
}

function normalizeStyle(raw: string): BadgeStyle {
  return VALID_STYLES.includes(raw as BadgeStyle) ? (raw as BadgeStyle) : DEFAULT_STYLE;
}

function normalizeTheme(raw: string): BadgeTheme {
  return VALID_THEMES.includes(raw as BadgeTheme) ? (raw as BadgeTheme) : DEFAULT_THEME;
}

function normalizeMetric(raw: string): BadgeMetric {
  return VALID_METRICS.includes(raw as BadgeMetric) ? (raw as BadgeMetric) : DEFAULT_METRIC;
}

function isValidRepoSegment(segment: string, maxLength = 100): boolean {
  if (!segment || segment.length > maxLength) return false;
  if (segment === '.' || segment === '..') return false;
  if (CONTROL_CHARS_RE.test(segment)) return false;
  CONTROL_CHARS_RE.lastIndex = 0;
  return SAFE_SEGMENT_RE.test(segment);
}

function isValidOwnerPath(owner: string): boolean {
  if (!owner || owner.length > 200) return false;
  const parts = owner.split('/');
  if (parts.length === 0 || parts.length > 10) return false;
  return parts.every((part) => isValidRepoSegment(part, 100));
}

function parseRepoParams(query: Record<string, any> | undefined): { owner: string; repo: string } | null {
  let rawOwner = getQueryParam(query, 'owner').trim();
  let rawRepo = getQueryParam(query, 'repo').trim().replace(/\.svg$/i, '');

  // Support repo=owner/repo shorthand (including nested GitLab group paths).
  if (!rawOwner && rawRepo.includes('/')) {
    const clean = rawRepo.replace(/\.git$/i, '').replace(/^\/+|\/+$/g, '');
    const parts = clean.split('/').filter(Boolean);
    if (parts.length >= 2) {
      rawRepo = parts[parts.length - 1];
      rawOwner = parts.slice(0, -1).join('/');
    }
  } else {
    rawRepo = rawRepo.replace(/\.git$/i, '');
  }

  if (!isValidOwnerPath(rawOwner) || !isValidRepoSegment(rawRepo, 100)) {
    return null;
  }

  return { owner: rawOwner, repo: rawRepo };
}

async function fetchManifestBundles(): Promise<ManifestBundle[]> {
  const now = Date.now();
  if (manifestCache && now - manifestCache.fetchedAt < MANIFEST_CACHE_TTL_MS) {
    return manifestCache.bundles;
  }

  const hfRepo = process.env.HF_REGISTRY_REPO || 'codegraphcontext/registry';
  const manifestUrl = `https://huggingface.co/datasets/${hfRepo}/raw/main/manifest.json`;

  try {
    const response = await fetch(manifestUrl, {
      signal: AbortSignal.timeout(MANIFEST_TIMEOUT_MS),
      headers: { Accept: 'application/json' },
    });

    if (!response.ok) {
      return manifestCache?.bundles ?? [];
    }

    const data = await response.json();
    const bundles = Array.isArray(data?.bundles) ? (data.bundles as ManifestBundle[]) : [];
    manifestCache = { bundles, fetchedAt: now };
    return bundles;
  } catch {
    return manifestCache?.bundles ?? [];
  }
}

function findMatchingBundle(
  bundles: ManifestBundle[],
  owner: string,
  repo: string,
  branch: string
): ManifestBundle | null {
  const targetRepo = `${owner}/${repo}`.toLowerCase();
  const targetBranch = branch.toLowerCase();

  const matches = bundles.filter((bundle) => {
    const bundleRepo = typeof bundle?.repo === 'string'
      ? bundle.repo.trim().replace(/\.git$/i, '').toLowerCase()
      : '';
    if (bundleRepo !== targetRepo) return false;
    if (targetBranch) {
      const bundleBranch = typeof bundle?.branch === 'string'
        ? bundle.branch.trim().toLowerCase()
        : '';
      return bundleBranch === targetBranch;
    }
    return true;
  });

  if (matches.length === 0) return null;
  if (matches.length === 1) return matches[0];

  return matches.sort((a, b) => {
    const ta = a.generated_at ? Date.parse(a.generated_at) : 0;
    const tb = b.generated_at ? Date.parse(b.generated_at) : 0;
    return (Number.isFinite(tb) ? tb : 0) - (Number.isFinite(ta) ? ta : 0);
  })[0];
}

function formatBadgeMessage(bundle: ManifestBundle | null, metric: BadgeMetric): string {
  if (!bundle || metric === 'explore') {
    return 'explore graph';
  }

  const commit7 = typeof bundle.commit === 'string' ? sanitizeText(bundle.commit, 40).slice(0, 7) : '';
  const size = typeof bundle.size === 'string' ? sanitizeText(bundle.size, 24) : '';
  const indexedFallback = commit7 ? `indexed · ${commit7}` : 'indexed';

  if (metric === 'size') {
    return size || indexedFallback;
  }
  if (metric === 'commit') {
    return commit7 || 'indexed';
  }
  return indexedFallback;
}

function setBadgeHeaders(res: any, cacheControl: string): void {
  res.setHeader('Content-Type', 'image/svg+xml; charset=utf-8');
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Cache-Control', cacheControl);
}

export function __resetManifestCacheForTests(): void {
  manifestCache = null;
}

export default async function handler(req: any, res: any) {
  if (req?.method === 'OPTIONS') {
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('Access-Control-Allow-Methods', 'GET, HEAD, OPTIONS');
    return res.status(204).end();
  }

  const query = req?.query || {};
  const style = normalizeStyle(getQueryParam(query, 'style').trim());
  const theme = normalizeTheme(getQueryParam(query, 'theme').trim());
  const metric = normalizeMetric(getQueryParam(query, 'metric').trim());
  const rawLabel = sanitizeText(getQueryParam(query, 'label'), 60);
  const label = rawLabel || DEFAULT_LABEL;
  const branch = sanitizeText(getQueryParam(query, 'branch'), 120);

  const parsedRepo = parseRepoParams(query);
  if (!parsedRepo) {
    setBadgeHeaders(res, 'public, max-age=60');
    const errorSvg = renderBadgeSvg({
      label,
      message: 'invalid repo',
      style,
      theme,
      messageColor: ERROR_COLOR,
    });
    return res.status(400).send(errorSvg);
  }

  let matchedBundle: ManifestBundle | null = null;
  if (metric !== 'explore') {
    const bundles = await fetchManifestBundles();
    matchedBundle = findMatchingBundle(bundles, parsedRepo.owner, parsedRepo.repo, branch);
  }

  const message = formatBadgeMessage(matchedBundle, metric);
  const svg = renderBadgeSvg({ label, message, style, theme });

  setBadgeHeaders(res, 'public, max-age=300, s-maxage=3600, stale-while-revalidate=86400');
  return res.status(200).send(svg);
}
