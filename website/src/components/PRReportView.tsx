import { useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight, ArrowUpRight, Check, ListChecks, ChevronRight, Copy, Download, FileCode2, Files,
  GitBranch, GitCommitHorizontal, Github, GitPullRequest, Link2, List, Network,
  Search, Share2, Workflow,
} from "lucide-react";
import { toast } from "sonner";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "./ui/dialog";
import { usePRAnalysis } from "../hooks/usePRAnalysis";
import { PRImpactView } from "./PRImpactView";
import { PRImpactCard } from "./PRCallMap";
import { PRGuide, PRTests } from "./PRGuide";
import { PRFindings } from "./PRFindings";
import { findingLabels } from "../lib/pr-traces";
import type { PRAnalysis, ReviewFinding, ImpactPath } from "../lib/pr-impact-types";
import { PRChangeMap, PRShareCard } from "./PRChangeMap";
import { MAP_LIMIT, createReport, findingUrl, renderCardPng, reviewMarkdown, type ReportFile, type PRReport } from "../lib/pr-report";
import type { PRGraphData } from "../lib/pr-mock-data";

const button = "inline-flex shrink-0 items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-sm font-semibold transition-colors";
const secondary = `${button} border border-white/15 bg-white/[0.03] hover:bg-white/10`;
const primary = `${button} border border-violet-400/50 bg-violet-600 text-white hover:bg-violet-500`;
const modal = "max-h-[94dvh] w-[94vw] overflow-auto rounded-xl border-white/15 bg-[#101520] text-slate-100";

function ShareReport({ report, analysis, selected, section }: { section:string; report: PRReport; analysis?: PRAnalysis; selected?: ReviewFinding }) {
  const card = useRef<SVGSVGElement>(null);
  const [copied, setCopied] = useState("");
  const [fallback, setFallback] = useState("");
  const [saving, setSaving] = useState(false);
  const [choice, setChoice] = useState("");
  const base = new URL(report.route, window.location.origin);
  const entries = analysis?.findings ?? [];
  const picked = entries.find(f => f.id === choice);
  const url = picked ? findingUrl(base.href, picked.id) : base.href +
    (analysis && (section === "impact" || section === "tests" || section==="review") ? "&view=" + (section==="tests" ? "tests" : "impact") : "");

  async function copy(value: string, kind: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(kind);
      setFallback("");
    } catch {
      setFallback(value);
      setCopied("");
    }
  }

  async function download() {
    setSaving(true);
    try {
      const png = await renderCardPng(card.current);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(png);
      a.download = `${report.meta.repo.replace("/", "-")}-pr-${report.meta.prNumber}-${report.commit}${picked ? "-" + picked.id : ""}.png`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 15000);
    } catch {
      toast.error("Couldn’t save the image. You can still copy the Markdown or link.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog onOpenChange={open => {
      if (open) setChoice(selected?.id ?? "");
      setCopied(""); setFallback("");
    }}>
      <DialogTrigger className={primary}><Share2 size={16} /> Share report</DialogTrigger>
      <DialogContent className={`${modal} max-w-3xl`}>
        <DialogTitle>{entries.length ? "Share your review" : analysis ? "Share the blast radius" : "Share this change map"}</DialogTitle>
        <DialogDescription className="text-slate-400">
          {entries.length ? "The PNG captures your selection. Markdown includes every finding and its call path. Links follow the latest PR." :
            <>Drop the PNG into a GitHub comment or paste the Markdown summary. Links open {report.meta.source === "github" ? "the latest PR" : "this saved example"}.</>}
        </DialogDescription>
        {!!entries.length && <label className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
          PNG and link
          <select className="min-w-0 flex-1 basis-60 rounded-lg border border-white/15 bg-[#0b111d] p-2 text-sm"
            aria-label="PNG and link" value={choice} onChange={e => {setChoice(e.target.value);setCopied("");setFallback("");}}>
            <option value="">Blast radius overview</option>
            {entries.map(f => <option key={f.id} value={f.id}>{findingLabels[f.kind]} · {f.title}</option>)}
          </select>
        </label>}
        <div className="min-w-0 overflow-hidden rounded-lg border border-white/10">{analysis ? <PRImpactCard ref={card} report={report} analysis={analysis} selected={picked ?? null}/> : <PRShareCard ref={card} report={report} />}</div>
        <div className="flex flex-wrap gap-2" aria-live="polite">
          <button className={secondary} onClick={() => copy(url, "link")}>
            {copied === "link" ? <Check size={16} /> : <Link2 size={16} />} {copied === "link" ? "Link copied" : "Copy link"}
          </button>
          <button className={secondary} onClick={() => copy(reviewMarkdown(report, base.href, analysis), "markdown")}>
            {copied === "markdown" ? <Check size={16} /> : <Copy size={16} />} {copied === "markdown" ? "Markdown copied" : "Copy Markdown"}
          </button>
          <button className={`${primary} sm:ml-auto`} disabled={saving} onClick={download}>
            <Download size={16} /> {saving ? "Saving…" : "Download PNG"}
          </button>
        </div>
        {fallback && <textarea autoFocus onFocus={e => e.target.select()} aria-label="Copy manually" readOnly value={fallback}
          className="h-28 rounded-lg bg-black/30 p-3 font-mono text-xs" />}
      </DialogContent>
    </Dialog>
  );
}

// Mount the line elements only when the dialog is open.
function Patch({ code }: { code: string }) {
  return (
    <pre className="min-w-0 max-h-[67dvh] overflow-auto rounded-lg bg-black/30 py-3 text-xs leading-6">
      {code.split("\n").map((line, i) => {
        const tone = line.startsWith("+") ? "bg-emerald-400/10 text-emerald-200"
          : line.startsWith("-") ? "bg-rose-400/10 text-rose-200"
          : line.startsWith("@@") ? "bg-sky-400/10 text-sky-200" : "text-slate-300";
        return <span key={i} className={`block min-w-full w-max px-3 ${tone}`}>{line || " "}</span>;
      })}
    </pre>
  );
}

function FileDetails({ file, report, onSelect, onExplore }: {
  file: ReportFile; report: PRReport; onSelect: (path: string) => void; onExplore: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const related = file.relations;
  const source = report.meta.source === "github" ? "the available diff" : "the saved graph";
  const code = file.patch;
  return (
    <aside aria-label="Selected file" className="min-w-0 border-t border-white/10 bg-[#121724] p-5 lg:border-l lg:border-t-0">
      <div className="mb-4 flex items-center gap-2 text-xs font-medium text-slate-400">
        <FileCode2 size={17} /> Selected file
        <span className="ml-auto rounded-md bg-white/5 px-2 py-1 capitalize text-slate-300">{file.status}</span>
      </div>
      <h2 className="break-all font-mono text-lg font-semibold tracking-tight text-white">{file.name}</h2>
      <div className="mt-1 break-all font-mono text-xs text-slate-400">{file.folder === "/" ? "Repository root" : file.folder}</div>
      {file.previousFilename && <p className="mt-2 break-all text-xs text-slate-400">Previously {file.previousFilename}</p>}
      {file.additions != null && <div className="mt-4 flex items-center gap-3 font-mono text-sm">
        <span className="text-emerald-300">+{file.additions}</span>
        <span className="text-rose-300">−{file.deletions}</span>
        {!!(file.additions + file.deletions) &&
          <div className="flex h-1.5 flex-1 overflow-hidden rounded-full bg-rose-400">
            <div className="bg-emerald-400" style={{ width: `${100 * file.additions / (file.additions + file.deletions)}%` }} />
          </div>}
      </div>}
      {code ? (
        <Dialog>
          <DialogTrigger className={`${secondary} mt-4 w-full`}>View diff <ChevronRight size={15} /></DialogTrigger>
          <DialogContent className={`${modal} max-w-5xl`}>
            <DialogTitle className="break-all pr-8 font-mono text-sm">{file.path}</DialogTitle>
            <DialogDescription className="text-slate-400">Available patch at {report.commit} · <a className="text-violet-300 underline" href={report.github + "/files"} target="_blank" rel="noreferrer">Open full diff on GitHub</a></DialogDescription>
            <Patch code={code} />
          </DialogContent>
        </Dialog>
      ) : (
        <a className={`${secondary} mt-4 w-full`} href={report.github + "/files"} target="_blank" rel="noreferrer">View diff on GitHub <ArrowUpRight size={15} /></a>
      )}
      <h3 className="mb-3 mt-6 flex items-center gap-2 text-sm font-semibold">
        <Workflow className="text-violet-300" size={16} /> Connections <span className="font-mono text-xs text-slate-400">{related.length}</span>
      </h3>
      {!related.length && <p className="text-sm leading-relaxed text-slate-400">No connections found for this file in {source}. Other callers may exist outside this view.</p>}
      <div className="max-h-56 space-y-2 overflow-auto">
        {related.slice(0, expanded ? related.length : 3).map(({ from, to, type }, i) => {
          const other = file.path === from.file ? to : from;
          const canSelect = other.file !== file.path && report.files.some(f => f.path === other.file);
          return (
            <button key={i} className="flex w-full items-center gap-2 rounded-lg border border-white/10 bg-[#0d121d] p-2.5 text-left text-xs enabled:hover:border-violet-400"
              disabled={!canSelect} title={`${from.file} → ${to.file}`} onClick={() => onSelect(other.file)}>
              <div className="min-w-0 flex-1">
                <code className="block truncate text-slate-200">{from.name}</code>
                <span className="my-1 flex items-center gap-1 text-[11px] text-violet-300"><ArrowRight size={12} /> {type}</span>
                <code className="block truncate text-slate-200">{to.name}</code>
              </div>
              {canSelect && <ChevronRight size={15} className="text-slate-400" />}
            </button>
          );
        })}
      </div>
      {related.length > 3 && <button className="mt-2 text-xs text-violet-300" onClick={() => setExpanded(!expanded)}>
        {expanded ? "Show fewer" : `Show all ${related.length} connections`}
      </button>}
      <button onClick={onExplore} className={`${button} mt-4 w-full bg-violet-400/10 text-violet-200 hover:bg-violet-400/20`}>
        <Network size={17} /> {report.meta.source === "github" ? "Explore file imports" : "Explore full graph"}
      </button>
    </aside>
  );
}

export default function PRReportView({ data, onExplore }: { data: PRGraphData; onExplore: (graph?: PRGraphData) => void }) {
  const report = useMemo(() => createReport(data), [data]);
  const { meta, files } = report;
  const live = meta.source === "github";
  const state = usePRAnalysis(data);
  const query = new URLSearchParams(window.location.search);
  const [view, setView] = useState<"guide" | "tests" | "review" | "impact" | "files">(
    !live ? "files" : query.has("finding") ? "review" : query.get("view") === "impact" ? "impact" :
      query.get("view") === "tests" ? "tests" : "guide"
  );
  const [selection, setSelection] = useState(query.get("finding") ?? "");
  const [focusPath, setFocusPath] = useState<ImpactPath>();
  const impact = state.analysis;
  const entries = impact?.findings ?? [];
  const finding = entries.find(f => f.id === selection) ?? entries[0];
  const stale = !!selection && !!impact && selection !== finding?.id;
  const guide = impact?.guide && (view === "guide" || (view === "review" && !finding));
  const tests = view === "tests" && impact?.testMap;
  const showFiles = view === "files";
  const review = view === "review" && !!finding;
  function openImpact(path?: ImpactPath) {
    setFocusPath(path);
    setView("impact");
    jump();
  }
  async function exploreCalls() {
    const { explorerData } = await import("../lib/pr-analysis");
    if (impact) onExplore(explorerData(data, impact));
  }
  const [list, setList] = useState(false);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState(files[0]?.path);
  const current = files.find(f => f.path === selected);
  const details = useRef<HTMLDivElement>(null);
  const navigation = useRef<HTMLDivElement>(null);
  function jump() {
    if (navigation.current && navigation.current.getBoundingClientRect().top < 0)
      navigation.current.scrollIntoView({block:"start"});
  }
  const outsideTop = current && files.indexOf(current) >= MAP_LIMIT;
  function select(path: string) {
    setSelected(path);
    if (window.matchMedia("(max-width: 1023px)").matches) {
      requestAnimationFrame(() => details.current?.scrollIntoView({ block: "nearest" }));
    }
  }
  const filtered = files.filter(f => f.path.toLowerCase().includes(search.trim().toLowerCase()));

  return (
    <main className="mx-auto max-w-7xl px-4 py-5 sm:px-6 lg:px-8 lg:py-7">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <a href={report.github} target="_blank" rel="noreferrer" className="flex min-w-0 items-center gap-2 font-medium text-violet-300 hover:underline">
          <GitPullRequest size={18} className="shrink-0" /><span className="truncate">{meta.repo}</span> #{meta.prNumber}
        </a>
        <span className="rounded-md bg-white/[.06] px-2 py-1 text-xs text-slate-300">{live && impact ? "CGC code graph" : report.source}</span>
        {meta.pinned && <span className="text-xs text-amber-200">
          {meta.pinned === "limit" ? "GitHub rate limit reached · Saved diff" : "Example · Saved diff"} at {report.commit}
        </span>}
        {meta.pinned === "example" && <Link to={report.route} className="text-xs text-violet-300 underline underline-offset-4">Load latest</Link>}
        {meta.source === "snapshot" && <Link to={report.route + "?live=1"} className="text-xs text-slate-400 underline underline-offset-4 hover:text-white">Load latest</Link>}
      </div>
      <div className="mb-3 mt-3 flex flex-wrap items-center justify-between gap-4">
        <h1 className="min-w-0 flex-1 basis-96 break-words text-2xl font-semibold leading-tight tracking-tight text-white lg:text-3xl">{meta.prTitle.split(/(`[^`\n]+`)/g).map((chunk,i) => i%2
          ? <code className="font-mono text-[0.93em] text-slate-200" key={i}>{chunk.slice(1,-1)}</code> : chunk)}</h1>
        <div className="flex flex-wrap gap-2">
          <a className={secondary} href={report.github} target="_blank" rel="noreferrer"><Github size={16} /> GitHub <ArrowUpRight size={14} /></a>
          {!!files.length && <ShareReport report={report} analysis={!showFiles && (impact?.changed.length || impact?.guide?.context) ? impact : undefined} selected={review ? finding : undefined} section={view} />}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm text-slate-400">
        <span className="truncate">@{meta.author}</span>
        <div className="flex min-w-0 items-center gap-2 font-mono text-xs">
          <GitBranch size={15} className="shrink-0" /><span className="truncate">{meta.sourceBranch}</span>
          <ArrowRight size={14} className="shrink-0" /><span className="truncate">{meta.targetBranch}</span>
        </div>
        <span className="flex items-center gap-1 font-mono text-xs"><GitCommitHorizontal size={16} /> {report.commit}</span>
      </div>

      <div className="mb-4 mt-4 flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 className="flex items-center gap-2 font-semibold"><Files size={18} className="text-slate-400" /> {report.coverage}</h2>
        <span className="font-mono font-semibold text-emerald-300">+{report.additions.toLocaleString("en-US")}</span>
        <span className="font-mono font-semibold text-rose-300">−{report.deletions.toLocaleString("en-US")}</span>
        {report.fromPatches && <span className="text-xs text-amber-200">Visible patches only</span>}
      </div>
      {live && <div ref={navigation} className="mb-4 flex scroll-mt-3 flex-wrap items-center gap-x-3 gap-y-2 border-b border-white/10 text-xs font-semibold sm:gap-x-6 sm:text-sm">
        {impact?.guide && <button className="flex items-center gap-1.5 border-b-2 border-transparent pb-3 text-slate-400 aria-pressed:border-violet-400 aria-pressed:text-violet-200" aria-pressed={!!guide} onClick={()=>setView("guide")}>Overview</button>}
        {!!entries.length && <button className="flex items-center gap-1.5 border-b-2 border-transparent pb-3 text-slate-400 aria-pressed:border-violet-400 aria-pressed:text-violet-200" aria-pressed={review} onClick={() => setView("review")}>
          <ListChecks className="hidden sm:block" size={17}/>Findings <span className="rounded-md bg-violet-400/15 px-1.5 text-xs leading-5 text-violet-200">{entries.length}</span>
        </button>}
        <button className="flex items-center gap-2 border-b-2 border-transparent pb-3 text-slate-400 aria-pressed:border-violet-400 aria-pressed:text-violet-200" aria-pressed={view==="impact"} onClick={() => openImpact()}>
          <Network className="hidden sm:block" size={17}/>Blast radius
        </button>
        {impact?.testMap && <button className="flex items-center gap-1.5 border-b-2 border-transparent pb-3 text-slate-400 aria-pressed:border-violet-400 aria-pressed:text-violet-200" aria-pressed={!!tests} onClick={()=>setView("tests")}>Tests</button>}
        <button className="flex items-center gap-2 border-b-2 border-transparent pb-3 text-slate-400 aria-pressed:border-violet-400 aria-pressed:text-violet-200" aria-pressed={showFiles} onClick={() => setView("files")}>
          <Files className="hidden sm:block" size={16}/>Files
        </button>
      </div>}
      {stale && !showFiles && <p role="status" className="mb-3 text-sm text-amber-200">The linked finding is unavailable on this revision. Showing the latest analysis.</p>}
      {view === "impact" && impact && !entries.length && !stale && <p className="mb-3 text-sm text-slate-400">No review rule matched a traceable change in this index. Other risks may still exist.</p>}
      {guide ? <PRGuide analysis={impact} report={report} inspect={openImpact} tests={()=>{setView("tests");jump();}}
        review={f=>{setSelection(f.id);setView("review");jump();}}/>
        : tests ? <PRTests analysis={impact} report={report} inspect={openImpact}/>
        : review ? <PRFindings report={report} analysis={impact} finding={finding}
        onSelect={setSelection} inspect={() => openImpact(finding.path)} />
        : !showFiles ? <PRImpactView state={state} report={report} files={() => setView("files")} explore={exploreCalls} initialPath={focusPath} /> : current ? (
        <div className="grid overflow-hidden rounded-2xl border border-white/[.13] bg-[#0d121d] lg:grid-cols-[minmax(0,1fr)_320px]">
          <div className="flex min-w-0 flex-col">
            <div className="flex items-center justify-between gap-2 border-b border-white/10 px-4 py-3 sm:px-5">
              <h2 className="text-sm font-semibold">{list ? "Changed files" : "Change map"}</h2>
              <div className="flex rounded-lg border border-white/10 bg-black/20 p-1 text-xs font-medium text-slate-400">
                <button aria-pressed={!list} className="flex items-center gap-1.5 rounded-md px-3 py-1.5 aria-pressed:bg-white/10 aria-pressed:text-white"
                  onClick={() => setList(false)}><Workflow size={14} /> Map</button>
                <button aria-pressed={list} className="flex items-center gap-1.5 rounded-md px-3 py-1.5 aria-pressed:bg-white/10 aria-pressed:text-white"
                  onClick={() => setList(true)}><List size={15} /> List</button>
              </div>
            </div>
            {list ? (
              <div className="flex-1 px-4 py-3">
                <label className="mb-2 flex items-center gap-2 rounded-lg border border-white/10 px-3 py-2 text-sm focus-within:border-violet-400">
                  <Search size={15} /><input className="w-full bg-transparent outline-none" placeholder="Filter by file path" aria-label="Filter by file path" value={search} onChange={e => setSearch(e.target.value)} />
                </label>
                <div className="max-h-96 overflow-auto">
                  {filtered.map(file => (
                    <button key={file.path} onClick={() => select(file.path)} aria-pressed={selected === file.path}
                      className="flex w-full items-center gap-2 rounded-md px-2 py-2.5 text-left font-mono text-xs hover:bg-white/5 aria-pressed:bg-violet-400/15">
                      <span className="flex-1 break-all">{file.path}</span>
                      {file.additions != null && <><span className="text-emerald-300">+{file.additions}</span><span className="text-rose-300">−{file.deletions}</span></>}
                    </button>
                  ))}
                  {!filtered.length && <p className="py-6 text-center text-sm text-slate-400">No matching files</p>}
                </div>
              </div>
            ) : (
              <div className="flex flex-1 flex-col justify-center p-2 sm:p-4" style={{ backgroundImage: "radial-gradient(#273042 1px, transparent 1px)", backgroundSize: "20px 20px" }}>
                <div className="hidden md:block"><PRChangeMap report={report} selected={selected} onSelect={select} /></div>
                <div className="mx-auto w-full max-w-md md:hidden"><PRChangeMap report={report} selected={selected} onSelect={select} mobile /></div>
              </div>
            )}
            <div className="flex flex-wrap justify-between gap-2 border-t border-white/10 px-5 py-3 text-xs text-slate-400">
              {list ? `${filtered.length} of ${files.length} loaded files` : files.length > MAP_LIMIT ? (
                <><span>{outsideTop ? `${MAP_LIMIT - 1} largest changes and the selected file` : `${MAP_LIMIT} largest changes grouped by folder`}</span><button className="text-violet-300 hover:underline" onClick={() => { setSearch(""); setList(true); }}>See all {files.length} files →</button></>
              ) : "Select a file to inspect its changes."}
            </div>
          </div>
          <div ref={details} className="grid min-w-0">
            <FileDetails key={current.path} file={current} report={report} onSelect={select} onExplore={() => onExplore()} />
          </div>
        </div>
      ) : <p className="py-16 text-center text-slate-400">This PR has no changed files.</p>}
      {showFiles && <p className="mt-4 text-xs leading-relaxed text-slate-400">
        {meta.source === "github"
          ? "Connections show matching JavaScript, TypeScript and Python imports in visible patches between changed files. The diff can omit other dependencies."
          : "The map groups changed files by folder. Connections come from the saved graph at the displayed commit."}
      </p>}
    </main>
  );
}
