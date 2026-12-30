const ipRateLimits = new Map();
const repoCooldowns = new Map();
const activeRepoJobs = new Map();

const DEFAULT_RATE_LIMIT_WINDOW_MS = 15 * 60 * 1000;
const DEFAULT_RATE_LIMIT_MAX = 10;
const DEFAULT_REPO_COOLDOWN_MS = 5 * 60 * 1000;
const DEFAULT_ACTIVE_JOB_TTL_MS = 45 * 60 * 1000;

// Whitelists for values that are passed on to the bundle workflow. The workflow
// repeats these checks because it can also be dispatched directly; keep
// .github/workflows/generate-bundle-on-demand.yml in step with any change here.
const GITHUB_REPO_URL = /^https?:\/\/(?:www\.)?github\.com\/([A-Za-z0-9][A-Za-z0-9-]{0,38})\/([A-Za-z0-9._-]{1,104})\/?$/;
const EMAIL_ADDRESS = /^[A-Za-z0-9_][A-Za-z0-9._%+-]{0,63}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.){1,8}[A-Za-z]{2,63}$/;

// Whitelists for values that end up in registry file names, URLs and the manifest.
// "__" separates the parts of a bundle's file name, and the CLI refuses names with "..".
const BUNDLE_LABEL = /^(?!.*(?:\.\.|__))[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;
const COMMIT_SHA = /^[0-9a-fA-F]{7,40}$/;
const SHA256_HEX = /^[0-9a-f]{64}$/;
const WORKFLOW_RUN_ID = /^[0-9]{1,20}$/;
// More than a browser can encode as one base64 string, so no website upload gets near it
const MAX_BUNDLE_BYTES = 512 * 1024 * 1024;

function parsePositiveInt(rawValue, fallback) {
  const parsedValue = Number.parseInt(String(rawValue ?? ""), 10);
  return Number.isFinite(parsedValue) && parsedValue > 0 ? parsedValue : fallback;
}

function getRateLimitConfig() {
  return {
    windowMs: parsePositiveInt(process.env.BUNDLE_TRIGGER_RATE_LIMIT_WINDOW_MS, DEFAULT_RATE_LIMIT_WINDOW_MS),
    maxRequests: parsePositiveInt(process.env.BUNDLE_TRIGGER_RATE_LIMIT_MAX, DEFAULT_RATE_LIMIT_MAX),
  };
}

function getRepoProtectionConfig() {
  return {
    cooldownMs: parsePositiveInt(process.env.BUNDLE_TRIGGER_REPO_COOLDOWN_MS, DEFAULT_REPO_COOLDOWN_MS),
    activeJobTtlMs: parsePositiveInt(process.env.BUNDLE_TRIGGER_ACTIVE_JOB_TTL_MS, DEFAULT_ACTIVE_JOB_TTL_MS),
  };
}

function getClientIp(req) {
  const forwardedFor = req?.headers?.["x-forwarded-for"];
  if (typeof forwardedFor === "string" && forwardedFor.length > 0) {
    return forwardedFor.split(",")[0].trim();
  }

  const realIp = req?.headers?.["x-real-ip"];
  if (typeof realIp === "string" && realIp.length > 0) {
    return realIp.trim();
  }

  return req?.socket?.remoteAddress || "unknown";
}

function cleanupExpiredEntries(now = Date.now()) {
  const { windowMs } = getRateLimitConfig();
  const { cooldownMs, activeJobTtlMs } = getRepoProtectionConfig();

  for (const [ip, entry] of ipRateLimits.entries()) {
    if (now - entry.windowStart >= windowMs) {
      ipRateLimits.delete(ip);
    }
  }

  for (const [repo, nextAllowedAt] of repoCooldowns.entries()) {
    if (now >= nextAllowedAt + cooldownMs) {
      repoCooldowns.delete(repo);
    }
  }

  for (const [repo, job] of activeRepoJobs.entries()) {
    if (now - job.startedAt >= activeJobTtlMs) {
      activeRepoJobs.delete(repo);
    }
  }
}

function checkRateLimit(ip, now = Date.now()) {
  cleanupExpiredEntries(now);
  const { windowMs, maxRequests } = getRateLimitConfig();

  const existing = ipRateLimits.get(ip);
  if (!existing) {
    ipRateLimits.set(ip, { count: 1, windowStart: now });
    return { allowed: true, remaining: maxRequests - 1, retryAfterSeconds: 0 };
  }

  if (now - existing.windowStart >= windowMs) {
    ipRateLimits.set(ip, { count: 1, windowStart: now });
    return { allowed: true, remaining: maxRequests - 1, retryAfterSeconds: 0 };
  }

  if (existing.count >= maxRequests) {
    const retryAfterMs = windowMs - (now - existing.windowStart);
    const retryAfterSeconds = Math.max(1, Math.ceil(retryAfterMs / 1000));
    return { allowed: false, remaining: 0, retryAfterSeconds };
  }

  existing.count += 1;
  ipRateLimits.set(ip, existing);
  return { allowed: true, remaining: maxRequests - existing.count, retryAfterSeconds: 0 };
}

function checkRepoCooldown(repoKey, now = Date.now()) {
  cleanupExpiredEntries(now);
  const { cooldownMs } = getRepoProtectionConfig();

  const nextAllowedAt = repoCooldowns.get(repoKey);
  if (!nextAllowedAt || now >= nextAllowedAt) {
    return { allowed: true, retryAfterSeconds: 0 };
  }

  const retryAfterSeconds = Math.max(1, Math.ceil((nextAllowedAt - now) / 1000));
  return { allowed: false, retryAfterSeconds, cooldownMs };
}

function setRepoCooldown(repoKey, now = Date.now()) {
  const { cooldownMs } = getRepoProtectionConfig();
  repoCooldowns.set(repoKey, now + cooldownMs);
}

function getActiveRepoJob(repoKey, now = Date.now()) {
  cleanupExpiredEntries(now);
  return activeRepoJobs.get(repoKey) || null;
}

function markRepoJobActive(repoKey, runId = null, runUrl = null, now = Date.now()) {
  activeRepoJobs.set(repoKey, {
    startedAt: now,
    runId,
    runUrl,
  });
}

function clearRepoJob(repoKey) {
  activeRepoJobs.delete(repoKey);
}

function normalizeRepoKey(owner, repo) {
  return `${String(owner || "").toLowerCase()}/${String(repo || "").toLowerCase()}`;
}

/**
 * Parse a GitHub repository URL into its owner, repository name and canonical URL.
 * Returns null for anything else. Callers should use the returned `url`, never the input.
 */
function parseGitHubRepoUrl(value) {
  const match = typeof value === "string" ? GITHUB_REPO_URL.exec(value) : null;
  if (!match) {
    return null;
  }

  const owner = match[1];
  const repo = match[2].replace(/\.git$/, "");
  if (repo.length === 0 || repo.length > 100 || repo === "." || repo === ".." || repo.endsWith(".git")) {
    return null;
  }

  return { owner, repo, url: `https://github.com/${owner}/${repo}` };
}

/** Like parseGitHubRepoUrl, but also accepts "owner/repo" and "github.com/owner/repo". */
function parseGitHubRepo(value) {
  if (typeof value !== "string" || /^https?:/i.test(value)) {
    return parseGitHubRepoUrl(value);
  }
  return parseGitHubRepoUrl(`https://github.com/${value.replace(/^(?:www\.)?github\.com\//, "")}`);
}

/** Accepts a version or another short name that is safe as one part of a file name. */
function isValidBundleLabel(value) {
  return typeof value === "string" && BUNDLE_LABEL.test(value);
}

/** Return a branch name as one part of a file name ("feature/x" becomes "feature-x"), or null if it is not acceptable. */
function toBranchLabel(value) {
  if (typeof value !== "string" || !value.split("/").every(isValidBundleLabel)) {
    return null;
  }
  const label = value.replaceAll("/", "-");
  return isValidBundleLabel(label) ? label : null;
}

function isValidCommitSha(value) {
  return typeof value === "string" && COMMIT_SHA.test(value);
}

function isValidSha256(value) {
  return typeof value === "string" && SHA256_HEX.test(value);
}

function isValidBundleSize(value) {
  return Number.isInteger(value) && value > 0 && value <= MAX_BUNDLE_BYTES;
}

function isValidRunId(value) {
  return typeof value === "string" && WORKFLOW_RUN_ID.test(value);
}

/** Accepts exactly one plain email address, so no lists, display names or headers. */
function isValidEmail(value) {
  return typeof value === "string" && value.length <= 254 && EMAIL_ADDRESS.test(value);
}

function isAllowedOrigin(originHeader) {
  const allowListRaw = process.env.BUNDLE_TRIGGER_ALLOWED_ORIGINS;
  if (!allowListRaw || allowListRaw.trim().length === 0) {
    return true;
  }

  if (!originHeader || typeof originHeader !== "string") {
    return false;
  }

  const allowedOrigins = allowListRaw
    .split(",")
    .map((origin) => origin.trim())
    .filter(Boolean);

  return allowedOrigins.includes(originHeader);
}

function isAuthorizedRequest(req) {
  const expectedApiKey = process.env.BUNDLE_TRIGGER_API_KEY;
  if (!expectedApiKey) {
    return true;
  }

  const providedKey = req?.headers?.["x-bundle-trigger-key"];
  return typeof providedKey === "string" && providedKey === expectedApiKey;
}

function __resetSecurityStateForTests() {
  ipRateLimits.clear();
  repoCooldowns.clear();
  activeRepoJobs.clear();
}

export {
  checkRateLimit,
  checkRepoCooldown,
  clearRepoJob,
  getActiveRepoJob,
  getClientIp,
  isAllowedOrigin,
  isAuthorizedRequest,
  isValidBundleLabel,
  isValidBundleSize,
  isValidCommitSha,
  isValidEmail,
  isValidRunId,
  isValidSha256,
  markRepoJobActive,
  normalizeRepoKey,
  parseGitHubRepo,
  parseGitHubRepoUrl,
  setRepoCooldown,
  toBranchLabel,
  __resetSecurityStateForTests,
};