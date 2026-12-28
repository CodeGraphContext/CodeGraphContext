import { Fragment, useMemo } from "react";
import {
  ArrowDown, ArrowRight, ArrowUpRight, ChevronLeft, ChevronRight, CircleHelp,
  FlaskConical, GitBranch, Network, TriangleAlert,
} from "lucide-react";
import type { PRAnalysis, ReviewFinding } from "../lib/pr-impact-types";
import { chain, diagramName, endOf, findingLabels, label, sourceUrl, startOf } from "../lib/pr-traces";
import type { PRReport } from "../lib/pr-report";

import "./pr-findings.css";

const categories = {
  regression: { title: findingLabels.regression, Icon: TriangleAlert, tone: "text-amber-300", fill: "bg-amber-400/10" },
  test: { title: findingLabels.test, Icon: FlaskConical, tone: "text-emerald-300", fill: "bg-emerald-400/10" },
  question: { title: findingLabels.question, Icon: CircleHelp, tone: "text-violet-300", fill: "bg-violet-400/10" },
};

type Props = {
  analysis: PRAnalysis;
  report: PRReport;
  finding: ReviewFinding;
  onSelect: (id: string) => void;
  inspect: () => void;
};

function EvidencePath({ analysis, report, finding }: Pick<Props, "analysis" | "report" | "finding">) {
  const { path } = finding;
  const nodes = chain(path);
  return <div className="finding-path rounded-xl border border-white/10 bg-[#0b111d]">
    <div className="flex flex-wrap items-center gap-2 border-b border-white/10 px-4 py-3">
      <GitBranch size={15} className="text-violet-300"/>
      <h3 className="text-sm font-semibold">Supporting call path</h3>
      <span className="ml-auto text-xs text-slate-400">{path.revision === "base" ? "Before PR" : "PR head"}</span>
    </div>
    <ol className="flex flex-col justify-center gap-1 p-4" data-steps={nodes.length}
      style={{backgroundImage:"radial-gradient(#253047 1px, transparent 1px)",backgroundSize:"17px 17px"}}>
      {nodes.map((fn,i) => {
        const edge = path.edges[i];
        const line = edge ? (edge.line ?? fn.line) : finding.line;
        const color = fn.isTest ? "border-emerald-300/25 bg-[#0d2929] text-emerald-300"
          : fn.status === "unchanged" ? "border-blue-300/25 bg-[#12213c] text-blue-300"
          : "border-amber-300/30 bg-[#332419] text-amber-300";
        const name = fn.isTest ? diagramName(fn.name) : fn.name;
        const dot = edge?.inferred;
        return <li key={fn.id + i} className="flex min-w-0 flex-col gap-1">
          <a className={`flex min-w-0 flex-1 flex-col justify-center gap-1 rounded-lg border px-3 py-2.5 transition hover:brightness-125 hover:border-white/40 ${color}`}
            href={sourceUrl(report,analysis,fn,line)} title={fn.name + " · " + fn.file + ":" + line}
            target="_blank" rel="noreferrer">
            <span className="flex items-center justify-between gap-2 text-xs font-medium">{label(fn)}<ArrowUpRight size={13}/></span>
            <span className="font-mono text-xs font-semibold leading-5 text-slate-100 [overflow-wrap:anywhere]">{name.split(/(?<=[._])/).map((part,j) => <Fragment key={j}>{j > 0 && <wbr/>}{part}</Fragment>)}</span>
            <span className="font-mono text-[11px] text-slate-300 [overflow-wrap:anywhere]">{fn.file.split("/").pop()}<wbr/>:{line}</span>
          </a>
          {edge && <span className="call-arrow flex shrink-0 gap-2 text-[11px] text-slate-400">
            <ArrowDown size={18} strokeDasharray={dot ? "3 2" : undefined}/>
            {dot && <span>inferred</span>}
          </span>}
        </li>;
      })}
    </ol>
  </div>;
}

export function PRFindings({report, analysis, finding, onSelect, inspect}: Props) {
  const entries = analysis.findings;
  const index = entries.indexOf(finding);
  const active = categories[finding.kind];
  const target = endOf(finding.path);
  const isBase = finding.path.revision === "base";
  const counts = useMemo(() => {
    const tests = new Set<string>(), callers = new Set<string>();
    for (const path of analysis.paths) {
      if (path.revision !== finding.path.revision || endOf(path).id !== target.id) continue;
      const from = startOf(path);
      if (from.isTest) tests.add(from.id);
      else if (from.status === "unchanged") callers.add(from.id);
    }
    return {tests:tests.size, callers:callers.size};
  }, [analysis, target.id, finding.path.revision]);

  const step = (n: number) => onSelect(entries[(index+n+entries.length)%entries.length].id);
  const prevNext = entries.length > 1 && <div className="flex shrink-0 items-center gap-2 text-xs text-slate-300">
    <button className="rounded-md border border-white/15 p-1.5 hover:bg-white/10" aria-label="Previous finding" onClick={() => step(-1)}><ChevronLeft size={16}/></button>
    <span className="tabular-nums">{index+1} / {entries.length}</span>
    <button className="rounded-md border border-white/15 p-1.5 hover:bg-white/10" aria-label="Next finding" onClick={() => step(1)}><ChevronRight size={16}/></button>
  </div>;

  return <section aria-label="Review findings" className="space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-xs text-slate-400">
      <span className="inline-flex items-center gap-2"><Network size={16} className="text-violet-300"/>
        {analysis.filesIndexed.toLocaleString()} files indexed · {analysis.changed.length} changed functions · {analysis.callers.length} affected callers · {analysis.tests.length} linked tests
      </span>
      <span>Static analysis · Tests not run</span>
    </div>
    {analysis.partial && <details className="rounded-lg border border-amber-400/20 bg-amber-400/5 px-3 py-2 text-xs leading-5 text-amber-200">
      <summary className="cursor-pointer">Partial analysis · Some paths may be missing</summary>
      {analysis.notes.map(note => <p key={note}>{note}</p>)}
    </details>}
    <div className="grid items-start gap-4 lg:grid-cols-[minmax(248px,27%)_minmax(0,1fr)]">
      <div className="hidden space-y-2 lg:block" aria-label="All findings">
        {entries.map(item => {
          const category = categories[item.kind];
          return <button key={item.id} onClick={() => onSelect(item.id)} aria-pressed={item === finding}
            className="group block w-full rounded-xl border border-white/10 bg-[#0f1520] px-4 py-3.5 text-left transition-colors hover:border-white/30 aria-pressed:border-violet-400/70 aria-pressed:bg-violet-400/[.09]">
            <span className={`flex items-center gap-2 text-xs font-semibold ${category.tone}`}>
              <category.Icon size={15}/>{category.title}
              <ChevronRight className="ml-auto text-slate-500 group-aria-pressed:text-violet-300" size={15}/>
            </span>
            <span className="mt-2 block break-words text-sm font-medium leading-5 text-slate-100">{item.title}</span>
            <span className="mt-2 block truncate font-mono text-[11px] text-slate-400">{endOf(item.path).file}:{item.line}</span>
          </button>;
        })}
      </div>
      <div className="min-w-0 rounded-2xl border border-white/[.13] bg-[#101622] p-4 sm:p-5">
        <div className="mb-3 flex items-center justify-between gap-2">
          <span className={`inline-flex items-center gap-2 rounded-md px-2 py-1 text-xs font-semibold ${active.fill} ${active.tone}`}>
            <active.Icon size={15}/>{active.title}
          </span>
          {prevNext}
        </div>
        <select className="mb-3 w-full min-w-0 rounded-lg border border-white/15 bg-[#0b111d] px-2 py-2 text-sm lg:hidden"
          aria-label="Select finding" value={finding.id} onChange={e => onSelect(e.target.value)}>
          {entries.map((f,i) => <option key={f.id} value={f.id}>{i+1}. {categories[f.kind].title} · {endOf(f.path).file.split("/").pop()}:{f.line}</option>)}
        </select>
        <div aria-live="polite" aria-atomic="true">
          <h2 className="text-xl font-semibold leading-7 tracking-tight text-white">{finding.title}</h2>
          <p className="mt-1.5 break-words text-sm leading-relaxed text-slate-300">{finding.detail}</p>
        </div>
        <div className="my-4 overflow-hidden rounded-lg border border-white/10 bg-[#0a101b]">
          <a className="flex items-center gap-2 break-all px-3.5 py-2.5 font-mono text-xs text-violet-200 hover:text-white"
            target="_blank" rel="noreferrer" href={sourceUrl(report,analysis,target,finding.line)}>
            {isBase && !analysis.baseCommit ? "PR diff · " : ""}{target.file}:{finding.line}<ArrowUpRight className="shrink-0" size={14}/>
          </a>
          {finding.before && <div className="flex items-start gap-3 bg-rose-400/[.09] px-3.5 py-1.5 font-mono text-xs leading-5 text-rose-200">
            <span aria-label="Before">−</span><code className="whitespace-pre-wrap break-all">{finding.before}</code>
          </div>}
          {finding.snippet && <div className="flex items-start gap-3 bg-emerald-400/[.09] px-3.5 py-1.5 font-mono text-xs leading-5 text-emerald-200">
            <span aria-label="After">+</span><code className="whitespace-pre-wrap break-all">{finding.snippet}</code>
          </div>}
        </div>
        <EvidencePath report={report} analysis={analysis} finding={finding}/>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 text-xs">
          <span className="text-slate-400">
            {counts.callers} unchanged {counts.callers === 1 ? "caller" : "callers"} · {counts.tests} linked {counts.tests === 1 ? "test" : "tests"} for this function
          </span>
          <button className="inline-flex items-center gap-2 font-semibold text-violet-300 hover:text-white" onClick={inspect}>
            Inspect in blast radius <ArrowRight size={15}/>
          </button>
        </div>
      </div>
    </div>
  </section>;
}
