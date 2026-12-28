// api/github-stats.ts — cached GitHub repository metadata proxy (stars/forks)
// Avoids unauthenticated client-side hits to api.github.com (60 req/hr per visitor IP).

interface CachedStats {
  data: { stargazers_count: number | null; forks_count: number | null; open_issues_count?: number | null };
  fetchedAt: number;
}

const CACHE_TTL_MS = 10 * 60 * 1000;
let cachedStats: CachedStats | null = null;

export default async function handler(req: any, res: any) {
  res.setHeader("Access-Control-Allow-Origin", "*");
  res.setHeader("Access-Control-Allow-Methods", "GET, OPTIONS");
  res.setHeader("Cache-Control", "public, max-age=300, s-maxage=900, stale-while-revalidate=3600");

  if (req.method === "OPTIONS") {
    return res.status(200).end();
  }

  if (req.method !== "GET") {
    res.setHeader("Allow", "GET");
    return res.status(405).json({ error: `Method ${req.method} not allowed` });
  }

  const now = Date.now();
  if (cachedStats && now - cachedStats.fetchedAt < CACHE_TTL_MS) {
    return res.status(200).json(cachedStats.data);
  }

  const repo = process.env.GITHUB_REPOSITORY || "CodeGraphContext/CodeGraphContext";
  const headers: Record<string, string> = {
    Accept: "application/vnd.github+json",
    "User-Agent": "CodeGraphContext-Website",
  };
  if (process.env.GITHUB_TOKEN) {
    headers.Authorization = `Bearer ${process.env.GITHUB_TOKEN}`;
  }

  try {
    const response = await fetch(`https://api.github.com/repos/${repo}`, {
      headers,
      signal: AbortSignal.timeout(4000),
    });

    if (!response.ok) {
      if (cachedStats) {
        return res.status(200).json({ ...cachedStats.data, stale: true });
      }
      return res.status(502).json({
        error: `GitHub API unavailable (${response.status})`,
        stargazers_count: null,
        forks_count: null,
      });
    }

    const json = await response.json();
    const data = {
      stargazers_count: typeof json.stargazers_count === "number" ? json.stargazers_count : null,
      forks_count: typeof json.forks_count === "number" ? json.forks_count : null,
      open_issues_count: typeof json.open_issues_count === "number" ? json.open_issues_count : null,
    };

    cachedStats = { data, fetchedAt: now };
    return res.status(200).json(data);
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : "Unknown error";
    console.error("[github-stats proxy] fetch failed:", message);
    if (cachedStats) {
      return res.status(200).json({ ...cachedStats.data, stale: true });
    }
    return res.status(502).json({
      error: "Failed to fetch GitHub repository stats",
      stargazers_count: null,
      forks_count: null,
    });
  }
}
