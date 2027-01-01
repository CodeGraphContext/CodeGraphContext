import { lazy, Suspense, useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { AlertCircle, ArrowRight, GitPullRequest, Github, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { fetchReviewPR, parsePRUrl } from "../lib/pr-github";
import { restoreAddedFiles } from "../lib/pr-report";
import type { PRGraphData } from "../lib/pr-mock-data";
import PRReportView from "../components/PRReportView";

const PRReviewer = lazy(() => import("../components/PRReviewer"));
const examples = [
  ["CodeGraphContext/CodeGraphContext", 989],
  ["sktime/sktime-mcp", 334],
  ["sktime/sktime-mcp", 440],
  ["CodeGraphContext/CodeGraphContext", 982],
] as const;

function PRHeader() {
  const navigate = useNavigate();
  const [url, setUrl] = useState("");
  return (
    <header className="border-b border-white/10 bg-[#0d1018]">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-3 px-4 py-3 sm:px-8 md:gap-6">
        <Link to="/" className="flex items-center gap-2 text-base font-bold tracking-tight">
          <img src="/cgcIcon.png" alt="" className="h-8 w-8" /> CodeGraphContext
        </Link>
        <form
          className="order-last flex w-full min-w-0 items-center gap-2 rounded-lg border border-white/15 bg-black/20 px-3 py-1.5 focus-within:border-violet-400 md:order-none md:mx-auto md:max-w-lg md:flex-1"
          onSubmit={event => {
            event.preventDefault();
            const parsed = parsePRUrl(url);
            if (!parsed) {
              toast.error("Enter a public PR URL like https://github.com/owner/repo/pull/123");
              return;
            }
            navigate(`/pr-reviewer/${parsed.owner}/${parsed.repo}/pull/${parsed.number}?live=1`);
            setUrl("");
          }}
        >
          <Github size={17} className="text-slate-400" />
          <input aria-label="Public GitHub pull request URL" placeholder="Paste a public GitHub PR URL" value={url}
            onChange={event => setUrl(event.target.value)} className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-slate-400" />
          <button aria-label="Open pull request" className="rounded-md p-1 text-violet-300 hover:bg-violet-400/20"><ArrowRight size={18} /></button>
        </form>
        <a href="https://github.com/CodeGraphContext/CodeGraphContext/blob/main/website/README.md#pr-reviewer"
          target="_blank" rel="noopener noreferrer" className="ml-auto flex items-center gap-2 text-sm font-medium text-violet-300 hover:text-white md:ml-0">
          <GitPullRequest size={16} /> Add to repo
        </a>
      </div>
    </header>
  );
}

function Loading() {
  return <p role="status" className="flex items-center justify-center gap-3 py-28 text-slate-300"><Loader2 className="animate-spin text-violet-400" /> Loading pull request…</p>;
}

function PRContent() {
  const params = useParams();
  const { owner = "psf", repo = "requests", prNumber = "1385" } = params;
  const landing = !params.owner;
  const live = new URLSearchParams(useLocation().search).get("live") === "1" || landing;
  const [data, setData] = useState<PRGraphData | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [graph, setGraph] = useState<PRGraphData | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function load(): Promise<PRGraphData> {
      const parsed = parsePRUrl(`https://github.com/${owner}/${repo}/pull/${prNumber}`);
      if (!parsed || parsed.owner !== owner || parsed.repo !== repo || String(parsed.number) !== prNumber) {
        throw new Error("Invalid GitHub PR address. Paste the full pull request URL above.");
      }
      if (!live) {
        const response = await fetch(`/pr-data/${owner}__${repo}__${prNumber}.json`, { signal });
        // SPA hosts may return index.html with status 200 for a missing snapshot.
        if (response.ok && response.headers.get("content-type")?.includes("application/json")) {
          const saved: PRGraphData | null = await response.json().catch(() => null);
          if (saved?.metadata?.repo === `${owner}/${repo}` && saved.metadata.prNumber === parsed.number) {
            return restoreAddedFiles(saved);
          }
        }
      }
      return fetchReviewPR(owner, repo, parsed.number, signal, landing);
    }
    load().then(result => {
      if (!signal.aborted) setData(result);
    }).catch(reason => {
      if (!signal.aborted) setError(reason instanceof Error ? reason.message : "Unable to load this pull request.");
    });
    return () => controller.abort();
  }, [owner, repo, prNumber, live, landing, attempt]);

  if (error) {
    return (
      <div role="alert" className="mx-auto max-w-lg px-5 py-24 text-center">
        <AlertCircle size={34} className="mx-auto mb-4 text-amber-300" />
        <h1 className="text-2xl font-semibold">Couldn’t open this PR</h1>
        <p className="my-4 text-slate-300">{error}</p>
        <button className="inline-flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold hover:bg-violet-500"
          onClick={() => { setError(""); setAttempt(n => n + 1); }}><RefreshCw size={15} /> Retry</button>
      </div>
    );
  }
  if (!data) return <Loading />;
  return (
    <>
      <div hidden={!!graph}><PRReportView data={data} onExplore={view => setGraph(view || data)} /></div>
      {graph && (
        <Suspense fallback={<Loading />}>
          <PRReviewer data={graph} onClose={() => setGraph(null)} />
        </Suspense>
      )}
    </>
  );
}

export default function PRReviewerPage() {
  const location = useLocation();
  return (
    <div className="min-h-screen bg-[#090c13] text-slate-100">
      <PRHeader />
      <PRContent key={location.pathname + location.search} />
      <footer className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-5 gap-y-2 px-4 pb-8 text-xs text-slate-400 sm:px-8">
        <span>Explore saved examples</span>
        {examples.map(([repo, number]) => (
          <Link key={number} to={`/pr-reviewer/${repo}/pull/${number}`} className="text-slate-300 hover:text-violet-300 hover:underline">
            {repo.split("/")[1]} #{number}
          </Link>
        ))}
      </footer>
    </div>
  );
}
