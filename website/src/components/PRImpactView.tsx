import { useMemo, useRef, useState } from "react";
import {
  ArrowRight, ArrowUpRight, ChevronLeft, ChevronRight, CodeXml, FlaskConical,
  GitBranch, GitCompareArrows, Loader2, Network, RefreshCw, Search,
} from "lucide-react";
import { PRCallMap } from "./PRCallMap";
import type { usePRAnalysis } from "../hooks/usePRAnalysis";
import type { ImpactEdge, ImpactFunction, ImpactPath, PRAnalysis } from "../lib/pr-impact-types";
import type { PRReport } from "../lib/pr-report";
import { chain, endOf, representative, sourceUrl, startOf } from "../lib/pr-traces";

type Panel = "changed" | "callers" | "tests" | "calls";
type Choice = { symbol?: ImpactFunction; edge?: ImpactEdge };
const control = "rounded-md border border-white/10 p-1.5 hover:bg-white/10 disabled:opacity-30";
const tones = {
  changed: "text-amber-300", callers: "text-blue-300", tests: "text-emerald-300", calls: "text-violet-300",
};

export function Trace({ path, report, analysis, targetLine }: { targetLine?: number; path: ImpactPath; report: PRReport; analysis: PRAnalysis }) {
  const steps = chain(path);
  return (
    <ol className="flex flex-col gap-2 text-xs sm:flex-row sm:flex-wrap sm:items-center">
      {steps.map((fn, i) => {
        const call = path.edges[i];
        const line = call?.line ?? (!call && targetLine ? targetLine : fn.line);
        const href = sourceUrl(report, analysis, fn, line);
        return <li key={fn.id + i} className="flex min-w-0 flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
          <a className="group flex min-w-0 items-center gap-1.5 rounded-lg border border-white/10 bg-white/[.03] px-3 py-2 hover:border-violet-400"
            href={href} target="_blank" rel="noreferrer">
            <span className="min-w-0 break-all font-mono">
              <span className={tones[fn.isTest ? "tests" : fn.status === "unchanged" ? "callers" : "changed"]}>{fn.name}</span>
              <span className="mt-1 block text-[11px] text-slate-400">{fn.file.split("/").pop()}:{line}</span>
            </span>
            <ArrowUpRight size={13} className="shrink-0 text-slate-400 group-hover:text-white"/>
          </a>
          {call && <span className="flex items-center gap-1 pl-2 text-slate-400 sm:pl-0">
            <ArrowRight size={15} className="rotate-90 sm:rotate-0"/>
            {call.inferred && <span className="text-[11px]">inferred</span>}
          </span>}
        </li>;
      })}
    </ol>
  );
}

function Summary({ report, analysis: a, explore, initialPath }: {
  report: PRReport; analysis: PRAnalysis; explore: () => void; initialPath?: ImpactPath;
}) {
  const [panel, setPanel] = useState<Panel>("changed");
  const [choice, setChoice] = useState<Choice>({});
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(30);
  const scrollTarget = useRef<HTMLDivElement>(null);
  const connections = useMemo(() => [...a.addedEdges, ...a.removedEdges], [a]);
  const tabs = [
    { key: "changed", title: a.changed.some(f=>f.typeOnly) ? "Changed symbols" : "Changed functions", count: a.changed.length, Icon: CodeXml },
    { key: "callers", title: "Affected callers", count: a.callers.length, Icon: GitBranch },
    { key: "tests", title: "Linked tests", count: a.tests.length, Icon: FlaskConical },
    { key: "calls", title: "Call changes", count: connections.length, Icon: GitCompareArrows },
  ] as const;
  const first = useMemo(() => initialPath && a.paths.includes(initialPath) ? initialPath : representative(a), [a, initialPath]);
  const traces = useMemo(() => {
    if (choice.edge) return [{ edges: [choice.edge], revision: choice.edge.from.revision }];
    const fn = choice.symbol;
    if (!fn) return first ? [first, ...a.paths.filter(p => p !== first)] : [];
    const starts = a.paths.filter(p => startOf(p).id === fn.id);
    const ends = a.paths.filter(p => endOf(p).id === fn.id);
    return fn.isTest || fn.status === "unchanged" ? starts : [...ends, ...starts];
  }, [a, choice, first]);
  const current = traces[offset];
  const path = current ?? (choice.symbol ? undefined : first);
  const selected = choice.symbol ?? (path && endOf(path)) ?? a.changed[0];
  const query = search.trim().toLowerCase();
  const matches = (fn: ImpactFunction) => !query || (fn.file + " " + fn.name).toLowerCase().includes(query);
  const symbols = panel === "calls" ? [] : a[panel].filter(matches);
  const edges = panel === "calls" ? connections.filter(e => matches(e.from) || matches(e.to)) : [];
  function select(next: Choice) {
    setChoice(next);
    setOffset(0);
    if (scrollTarget.current && scrollTarget.current.getBoundingClientRect().top < 0)
      scrollTarget.current.scrollIntoView({block:"start"});
  }
  function open(tab: Panel) {
    setPanel(tab);
    setSearch("");
    setLimit(30);
    setChoice(tab === "calls" ? {edge: connections[0]} : {symbol: tab === "changed" ? undefined : a[tab][0]});
    setOffset(0);
  }
  const description = {
    changed: "Functions touched by the diff, including test functions.",
    callers: "Unchanged functions that can reach a changed function along a static call path.",
    tests: "These tests can reach changed code. See Tests for edited cases and likely matches. Static paths do not measure branch coverage.",
    calls: "Added and removed caller–callee relationships between the two revisions.",
  };
  const selectedStyle = "border-violet-400/50 bg-violet-400/10";
  const hasGraph = a.paths.some(p => p.revision === "head") || !!a.addedEdges.length;
  return <section aria-label="Blast radius" className="space-y-4">
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 md:gap-3">
      {tabs.map(({key,title,count,Icon}) =>
        <button key={key} aria-pressed={panel === key} onClick={() => open(key)}
          className={`min-w-0 rounded-xl border p-3 text-left transition-colors sm:px-4 ${panel===key ? selectedStyle : "border-white/10 bg-[#101622] hover:border-white/25"}`}>
          <span className="flex items-center justify-between text-2xl font-semibold tabular-nums">
            {count.toLocaleString()}<Icon size={19} className={tones[key]} />
          </span>
          <span className="block text-xs text-slate-300 md:text-sm">{title}</span>
        </button>)}
    </div>
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-slate-400">
      <span className="inline-flex items-center gap-1.5"><Network className="text-violet-300" size={15}/>
        CGC indexed {a.filesIndexed.toLocaleString()} files · {a.functionsIndexed.toLocaleString()} functions · {a.callsIndexed.toLocaleString()} calls
      </span>
      <span>Static analysis · Tests not run</span>
      {hasGraph && <button className="flex items-center gap-1.5 font-semibold text-violet-300 hover:text-white md:ml-auto" onClick={explore}>
        Explore call graph <Network size={15}/>
      </button>}
    </div>
    {a.partial && <details className="rounded-lg border border-amber-400/20 bg-amber-400/5 px-3 py-2 text-xs leading-5 text-amber-200">
      <summary className="cursor-pointer font-medium">Partial analysis · See limits</summary>
      {a.notes.map(note => <p key={note}>{note}</p>)}
    </details>}
    {!a.changed.length && <p className="rounded-xl border border-white/10 p-5 text-sm leading-relaxed text-slate-300">
      {a.guide?.context?.summary ?? "No changes could be mapped to a function. Imports, configuration and top-level edits may still affect behavior. See Files for the diff."}
    </p>}
    {!!(selected || path) && <div ref={scrollTarget} className="overflow-hidden rounded-2xl border border-white/[.13] bg-[#0c121e]">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/10 px-4 py-3 sm:px-5">
        <h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">
          {choice.edge ? (choice.edge.from.revision === "head" ? "Added call" : "Removed call") : "Call paths"}
          <span className="rounded-md bg-white/[.06] px-2 py-1 font-mono text-xs font-normal text-slate-300">
            {(path?.revision ?? selected?.revision) === "base" ? "Before PR" : "PR head"}
          </span>
        </h2>
        {traces.length > 1 && <div className="flex items-center gap-2 text-xs text-slate-300">
          <button aria-label="Previous path" className={control} onClick={() => setOffset((offset+traces.length-1)%traces.length)}><ChevronLeft size={16}/></button>
          <span aria-live="polite" className="tabular-nums">{offset+1} / {traces.length}</span>
          <button aria-label="Next path" className={control} onClick={() => setOffset((offset+1)%traces.length)}><ChevronRight size={16}/></button>
        </div>}
      </div>
      <div className="hidden px-4 pb-4 pt-5 sm:block"
        style={{backgroundImage:"radial-gradient(#293144 1px, transparent 1px)", backgroundSize:"20px 20px"}}>
        <PRCallMap analysis={a} path={path} focus={choice.symbol && !path ? choice.symbol : undefined}
          onFocus={symbol => select({symbol})}/>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
          <span>Arrows point from caller to callee</span>
          <span className="flex items-center gap-2"><span className="w-6 border-t-2 border-dashed border-slate-400"/>Inferred call</span>
        </div>
      </div>
      <div className="border-t border-white/10 bg-[#111827] p-4 sm:p-5">
        {path ? <>
          <p className="mb-3 text-xs font-medium text-slate-300">Execution path · {path.revision === "base" && !a.baseCommit ? "Open the PR diff on GitHub" : "Open a call site on GitHub"}</p>
          {path.previous && <div className="mb-3 space-y-2 border-b border-white/10 pb-3">
            <span className="block text-xs font-semibold text-slate-400">Before PR · {a.baseCommit ? "Original source" : "Reconstructed from diff"}</span>
            <Trace path={{revision:"base", edges:path.previous}} report={report} analysis={a}/>
          </div>}
          {path.revision === "head" && <span className="mb-2 block text-xs font-semibold text-emerald-300">
            PR head{path.edges[0].from.status==="added" ? " · New entry point" : ""}
          </span>}
          <Trace path={path} report={report} analysis={a}/>
        </> : <>
          <a className="break-all font-mono text-sm text-violet-300 hover:underline" href={sourceUrl(report,a,selected)} target="_blank" rel="noreferrer">
            {selected.name} · {selected.file}:{selected.line} ↗
          </a>
          <p className="mt-2 text-sm text-slate-400">{selected.isTest ? "No path from this test to changed production code was resolved." : "No upstream calls were resolved for this function."} Dynamic calls or external users may be missing.</p>
        </>}
      </div>
    </div>}
    <div className="rounded-xl border border-white/10 bg-[#101520]">
      <div className="flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="max-w-2xl">
          <h2 className="text-base font-semibold">{tabs.find(t => t.key === panel)?.title}</h2>
          <p className="mt-1 text-xs leading-relaxed text-slate-400">{description[panel]}</p>
        </div>
        <label className="flex min-w-0 items-center gap-2 rounded-lg border border-white/15 px-3 py-2 text-sm focus-within:border-violet-400">
          <Search size={15} className="text-slate-400" />
          <input value={search} onChange={e => {setSearch(e.target.value);setLimit(30);}} placeholder="Filter by function or file" aria-label="Filter by function or file"
            className="min-w-0 flex-1 bg-transparent text-base outline-none sm:text-sm"/>
        </label>
      </div>
      <div className="divide-y divide-white/[.07] border-t border-white/10">
        {symbols.slice(0,limit).map(fn => (
          <button key={fn.id} onClick={() => select({symbol:fn})} aria-pressed={selected?.id === fn.id}
            className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-white/[.04] aria-pressed:bg-violet-400/10">
            {fn.isTest ? <FlaskConical size={16} className="shrink-0 text-emerald-300"/> : <CodeXml size={16} className={fn.status==="unchanged" ? "shrink-0 text-blue-300" : "shrink-0 text-amber-300"}/>}
            <span className="min-w-0 flex-1 break-all font-mono text-sm">
              {fn.name}
              <span className="mt-1 block text-xs text-slate-400">{fn.file}:{fn.line}</span>
            </span>
            <span className="text-xs capitalize text-slate-400">{fn.status}</span><ChevronRight size={16} className="shrink-0 text-slate-400"/>
          </button>))}
        {edges.slice(0,limit).map((e,i) => <button key={i} onClick={() => select({edge:e})} aria-pressed={choice.edge === e}
          className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-white/5 aria-pressed:bg-violet-400/10">
          <span className={e.from.revision==="base" ? "text-xs text-rose-300" : "text-xs text-emerald-300"}>{e.from.revision==="base" ? "Removed" : "Added"}</span>
          <span className="flex-1 break-all font-mono text-sm">{e.from.name} → {e.to.name}
            <span className="mt-1 block text-xs text-slate-400">{e.from.file}:{e.line || e.from.line}{e.inferred && " · inferred"}</span>
          </span><ChevronRight size={16} className="shrink-0 text-slate-400"/>
        </button>)}
        {!(edges.length + symbols.length) && <p className="px-4 py-5 text-sm text-slate-400">{query ? "No matches" : "None found in the indexed code."}</p>}
        {edges.length + symbols.length > limit && <button className="w-full p-3 text-sm text-violet-300" onClick={() => setLimit(limit+50)}>Show more</button>}
      </div>
    </div>
  </section>;
}

export function PRImpactView({ state, report, explore, files, initialPath }: {
  state: ReturnType<typeof usePRAnalysis>; report: PRReport; explore: () => void; files: () => void; initialPath?: ImpactPath;
}) {
  if (state.analysis) return <Summary report={report} analysis={state.analysis} explore={explore} initialPath={initialPath}/>;
  return <div className="flex flex-col items-center justify-center gap-4 rounded-2xl border border-white/10 bg-[#0d121d] px-6 py-14 text-center">
    {state.issue ? <Network size={32} className="text-amber-300"/> : <Loader2 size={32} className="animate-spin text-violet-300"/>}
    <h2 className="font-semibold">{state.issue ? "Call graph unavailable" : "Building the CGC call graph"}</h2>
    <p role="status" className="text-sm text-slate-400">{state.issue || state.status}</p>
    <div className="flex gap-5 text-sm font-medium text-violet-300">
      {state.issue && <button onClick={state.retry} className="flex items-center gap-2"><RefreshCw size={14}/>Retry</button>}
      <button onClick={files}>View file changes →</button>
    </div>
  </div>;
}
