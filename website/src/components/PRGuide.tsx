import {useState} from "react";
import {ArrowRight, ArrowUpRight, BookOpen, ChevronRight, FlaskConical, GitPullRequest, Network} from "lucide-react";
import type { ImpactFunction, ImpactPath, PRAnalysis, ReviewFinding } from "../lib/pr-impact-types";
import type { PRReport } from "../lib/pr-report";
import type { TestEvidence } from "../lib/pr-test-map";
import {chain, findingLabels, sourceUrl} from "../lib/pr-traces";
import { Trace } from "./PRImpactView";

interface Props {
  report: PRReport;
  analysis: PRAnalysis;
  inspect: (path?: ImpactPath) => void;
}
const panel = "min-w-0 overflow-hidden rounded-2xl border border-white/[.13] bg-[#101622]";
const title = "flex items-center gap-2 text-base font-semibold text-slate-100";
const link = "inline-flex items-center gap-1 text-sm font-semibold text-violet-300 hover:text-violet-100";
const source = "inline-flex max-w-full items-start gap-1 break-all font-mono text-xs leading-5 text-violet-200 hover:underline";
const long = "[overflow-wrap:anywhere]";
const tone = {test:"text-emerald-300",regression:"text-amber-300",question:"text-violet-300"};

function Status({analysis:a}: Pick<Props,"analysis">) {
  const types = a.changed.filter(f=>f.typeOnly).length;
  const support = a.changed.filter(f=>f.isTest || f.testSupport).length;
  const direct = new Set(a.paths.filter(p=>p.revision==="head" && p.edges[0]?.from.isTest && p.edges.every(e=>!e.inferred)).map(p=>p.edges[0].from.id));
  return <div className="mb-3 text-xs leading-relaxed text-slate-400">
    <div className="flex flex-wrap justify-between gap-2">
      <span>{a.filesIndexed.toLocaleString()} files indexed · {a.changed.length} changed {types ? "symbols" : "functions"} · {a.callers.length} unchanged callers · {a.tests.length} tests with a path at the PR head</span>
      <span>Static analysis · Tests not run</span>
    </div>
    {!!support && <p>{a.changed.length-support} production · {support} in tests or helpers</p>}
    {!!types && <p>{types} type-only {types===1?"edit":"edits"} · Type references are separate from runtime calls.</p>}
    {a.recoveredTests && <p className="mt-1 text-sky-200">Recovered {a.recoveredTests.loaded} of {a.recoveredTests.found} additional test files missing from the archive at this commit.</p>}
    {a.tests.length > direct.size && <p>{a.tests.length-direct.size} {a.tests.length-direct.size === 1 ? "test has" : "tests have"} only inferred paths. A path to a function does not show which branch ran.</p>}
    {a.partial && <details className="mt-2 text-amber-200"><summary className="cursor-pointer">Partial analysis · Some paths may be missing</summary>
      {a.notes.map(n => <p key={n}>{n}</p>)}</details>}
  </div>;
}

function TestLabel({item}: {item:TestEvidence}) {
  const linked = item.kind === "path";
  const inferred = item.path?.edges.some(e=>e.inferred);
  return <span className={`inline-flex rounded-md px-2 py-1 text-xs font-medium ${linked ? "bg-emerald-500/10 text-emerald-300" :
    item.kind === "related" ? "bg-amber-400/10 text-amber-200" : "bg-slate-400/10 text-slate-300"}`}>
    {linked ? inferred ? "Inferred path" : "Call path" : item.kind === "related" ? item.target?.typeOnly ? "Type reference" : "Likely related" : "Unresolved"}
  </span>;
}

function TestTotals({analysis:a}: Pick<Props,"analysis">) {
  const edited = a.testMap?.edited ?? [];
  const count = (kind:TestEvidence["kind"]) => edited.filter(t=>t.kind === kind).length;
  return <p className="mt-1 text-sm leading-relaxed text-slate-300">
    {edited.length} edited test {edited.length === 1 ? "function" : "functions"} · {count("path")} with paths · {count("related")} likely related · {count("unresolved")} unresolved
    {a.notes.filter(note=>note.includes("unavailable at the PR head")).map(note=>
      <span key={note} className="mt-1 block text-amber-200">{note}</span>)}
  </p>;
}

export function PRGuide({analysis:a,report,inspect,review,tests}:Props & {
  review:(f:ReviewFinding)=>void; tests:()=>void;
}) {
  const [index,setIndex] = useState(0);
  const edits = a.guide?.edits ?? [];
  const edit = edits[index];
  const path = edit ? edit.path : a.guide?.path;
  const items = a.testMap?.edited ?? [];
  const findings = a.findings ?? [];
  const compare = a.paths.find(p => p.previous && p.edges.at(-1)?.to.id === edit?.fn.id &&
    !p.edges[0].from.isTest && p.edges[0].from.status === "unchanged") ?? (path?.previous ? path : undefined);
  const fn = a.changed.find(f=>!f.isTest) ?? a.changed[0];
  const pair = a.traitChanges?.[0];
  const context = a.guide?.context;
  const evidence = context?.evidence;
  const comments = !a.changed.length && !!a.commentOnly?.length && !!context;
  const refs = a.typeReferences?.filter(r=>r.target.id===edit?.fn.id) ?? [];
  const question = edit?.question ?? context?.question;
  const questionSource = edit?.question ? sourceUrl(report,a,edit.fn,edit.line) : report.github+"/files";
  return <section aria-label="Review guide">
    <Status analysis={a}/>
    <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1.7fr)_minmax(320px,1fr)]">
      <div className="grid min-w-0 gap-4">
        <div className={panel+" p-4 sm:p-5"}>
          <h2 className={title}><BookOpen size={17} className="text-violet-300"/>What changes</h2>
          {context && <div className={"mt-3 text-sm leading-6 text-slate-200 "+long}>
            <p>{context.summary}</p>
            {evidence && <a className={source+" mt-2"} target="_blank" rel="noreferrer"
              href={report.github+"/blob/"+report.meta.commit+"/"+evidence.file.split("/").map(encodeURIComponent).join("/")+"#L"+evidence.line}>
              {evidence.file}:{evidence.line} · {evidence.text} ↗</a>}
            {comments && <a className={link+" mt-3"} target="_blank" rel="noreferrer" href={report.github+"/files"}>Check the comments in the diff <ArrowUpRight size={15}/></a>}
          </div>}
          {edit ? <>
            {edits.length>1 && <div className="mt-3 flex flex-wrap gap-2">
              {edits.map((entry,i)=><button key={entry.fn.id} aria-pressed={index===i} onClick={()=>setIndex(i)}
                className="max-w-full break-all rounded-md border border-white/10 px-2.5 py-1.5 font-mono text-xs text-slate-300 hover:border-violet-400 aria-pressed:border-violet-400/60 aria-pressed:bg-violet-400/10 aria-pressed:text-violet-200">{entry.fn.name}</button>)}
            </div>}
            <p className={"mt-3 text-[15px] leading-relaxed text-slate-100 "+long}>{edit.explanation}</p>
            {edit.testNote && <p className={"mt-2 text-sm leading-6 text-sky-200 "+long}>{edit.testNote}</p>}
            <div className="my-3 overflow-hidden rounded-lg border border-white/10 bg-[#0a101b] text-xs leading-relaxed">
              {edit.before && <div className="grid gap-1 bg-rose-400/[.08] px-3 py-2 text-rose-200 sm:grid-cols-[60px_minmax(0,1fr)]">
                <span>Before</span><code className={long}>{edit.before}</code></div>}
              <div className="grid gap-1 bg-emerald-400/[.09] px-3 py-2 text-emerald-200 sm:grid-cols-[60px_minmax(0,1fr)]">
                <span>{edit.before ? "After" : "Added"}</span><code className={long}>{edit.after}</code></div>
            </div>
            <a className={source} href={sourceUrl(report,a,edit.fn,edit.line)} target="_blank" rel="noreferrer">{edit.fn.file}:{edit.line}<ArrowUpRight size={14} className="shrink-0"/></a>
          </> : !pair && !context && <p className="mt-3 text-sm leading-6 text-slate-300">{fn ? <>
            {fn.status === "deleted" ? "Review the removed function " : "Start with "}
            <a className={source} href={sourceUrl(report,a,fn)} target="_blank" rel="noreferrer">{fn.name}</a> in {fn.file}.
          </> : "Open Files to review this diff. No edits could be mapped to a function."}</p>}
          {pair && <div className={"mt-3 text-sm leading-6 text-slate-200 "+long}>
            <p>Two traits define <code>{pair.method}</code> on <code>{pair.type}</code>. Only one override was removed.</p>
            <div className="my-3 grid gap-1 rounded-lg border border-white/10 bg-[#0a101b] p-3">
              {[pair.removed, pair.retained].map(method => <a key={method.id}
                className="grid gap-1 py-1 hover:underline sm:grid-cols-[100px_minmax(0,1fr)]"
                href={sourceUrl(report,a,method)} target="_blank" rel="noreferrer">
                {method === pair.removed ? <span className="text-rose-200">Removed</span> : <span className="text-blue-200">Unchanged</span>}
                <code className="text-xs leading-6">{method.name} ↗</code>
              </a>)}
            </div>
            {a.guide?.traitNote && <p>{a.guide.traitNote}</p>}
          </div>}
        </div>
        {!comments && <div className={panel}>
          <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-4 sm:px-5">
            <h2 className={title}><Network size={17} className="text-blue-300"/>Suggested reading order</h2>
            <button className={link} onClick={()=>inspect(path)}>Blast radius <ArrowRight size={15}/></button>
          </div>
          {path ? <div className="p-4 sm:p-5">
            <p className="mb-3 text-sm leading-relaxed text-slate-300">{path.edges[0].from.isTest ? "Start with the test, then follow the calls to the implementation." :
              "Follow the caller into the changed code. Each step opens its source."}</p>
            <ol className="grid gap-1">
              {chain(path).map((step,i)=>{
                const call = path.edges[i];
                const at = call?.line ?? (step.id === edit?.fn.id ? edit.line : step.line);
                return <li key={step.id+i}>
                  <a className="flex items-center gap-3 rounded-lg border border-white/10 bg-[#0b111d] px-3 py-2.5 hover:border-violet-400"
                    href={sourceUrl(report,a,step,at)} target="_blank" rel="noreferrer">
                    <span className="font-mono text-xs text-slate-500">{String(i+1).padStart(2,"0")}</span>
                    <span className={"min-w-0 flex-1 "+long}>
                      <span className={"block font-mono text-[13px] font-medium "+(step.isTest?"text-emerald-300":step.status==="unchanged"?"text-blue-200":"text-amber-200")}>{step.name}</span>
                      <span className="block text-xs text-slate-400">{step.isTest ? "Test" : step.status==="unchanged"?"Unchanged caller":step.status==="deleted"?"Removed":"Changed"} · {step.file}:{at}</span>
                    </span><ArrowUpRight className="shrink-0 text-slate-500" size={16}/>
                  </a>
                  {call && <div className="pl-4 text-[11px] text-slate-400">↓ {call.inferred ? "Inferred call" : "Calls"}</div>}
                </li>;
              })}
            </ol>
            <p className="mt-2 text-xs text-slate-400">{path.revision === "base" ? "Before PR" : "PR head"} · Static call order</p>
            {compare && <button onClick={()=>inspect(compare)} className={link+" mt-3 max-w-full break-all text-left"}>Compare {compare.edges[0].from.name} before and after <ArrowRight size={15}/></button>}
          </div> : edit?.fn.typeOnly ? <div className="grid gap-2 p-5 text-sm text-slate-300">
            <p>Compile-time dependencies · Verify these with the type checker.</p>
            {refs.slice(0,5).map((r,i)=><a key={i} className={source} target="_blank" rel="noreferrer"
              href={sourceUrl(report,a,{...r.target,file:r.file},r.line)}>
              {r.name} → {r.via && r.via.name+" → "}{r.target.name} · {r.file}:{r.line} ↗
            </a>)}
          </div> : <p className="p-5 text-sm text-slate-400">
            {evidence?.file.endsWith(".feature") ? "Start with the changed scenario, then check its step definitions and the CI workflow." :
              evidence ? "Open the highlighted line above, then compare its effect with the tests or build configuration." :
              pair ? "Read the removed override in the PR diff. Compare the retained implementation with the test at the PR head." :
              "CGC could not trace a caller. Start with the edited code and tests."}</p>}
        </div>}
      </div>
      <div className="grid min-w-0 gap-4">
        {!comments && <div className={panel+" p-4 sm:p-5"}>
          <h2 className={title}><FlaskConical size={17} className="text-emerald-300"/>Test evidence</h2>
          <TestTotals analysis={a}/>
          {!items.length && <TestFocus analysis={a} report={report} limit={3}/>}
          {items.slice(0,3).map(item=><button onClick={tests} key={item.test.id} className={"mt-3 block w-full rounded-lg border border-white/10 bg-[#0b111d] p-3 text-left hover:border-emerald-300/60 "+long}>
            <TestLabel item={item}/>
            <span className="mt-2 block font-mono text-xs leading-5 text-slate-200">{item.test.name}</span>
            {item.example && <code className="mt-2 block text-xs leading-5 text-blue-200">{item.example}</code>}
            {item.assertion && <code className="mt-1 block whitespace-pre-wrap text-xs leading-5 text-emerald-200">{item.assertion}</code>}
          </button>)}
          <button className={link+" mt-4"} onClick={tests}>Explore test evidence <ArrowRight size={15}/></button>
        </div>}
        <div className={panel+" p-4 sm:p-5"}>
          <h2 className={title}><GitPullRequest size={17} className="text-violet-300"/>What to review</h2>
          {findings.length ? findings.map(f=><button key={f.id} onClick={()=>review(f)} className={"group mt-3 flex w-full items-center gap-2 border-t border-white/10 pt-3 text-left "+long}>
            <span className="min-w-0 flex-1"><span className={"text-xs font-medium "+tone[f.kind]}>{findingLabels[f.kind]}</span>
              <span className="mt-1 block text-sm text-slate-100 group-hover:text-violet-200">{f.title}</span></span>
            <ChevronRight className="shrink-0 text-slate-400" size={15}/>
          </button>) : question ? <a className={"mt-3 block text-sm leading-6 text-slate-100 hover:text-violet-200 "+long}
            href={questionSource} target="_blank" rel="noreferrer">
            <span className="block text-xs font-medium text-violet-300">Question from the diff ↗</span>{question}</a> :
            <p className="mt-2 text-sm text-slate-400">{comments ? "Confirm the wording agrees with the documented behavior." :
              pair ? "Compare the two trait contracts with the test expectations. A test at the PR head cannot call the removed override." :
              "No matching review rule. Check the changed functions and any unresolved tests before drawing conclusions."}</p>}
        </div>
      </div>
    </div>
  </section>;
}

function TestFocus({analysis:a,report,limit}:Pick<Props,"analysis"|"report"> & {limit:number}) {
  const matches = a.testMap?.focus;
  if (!matches?.length) return null;
  return <div className="mt-3 space-y-2 rounded-lg border border-sky-300/15 bg-sky-400/[.04] p-3 text-xs text-slate-300">
    <h3 className="font-semibold text-sky-200">Inputs on linked paths</h3>
    <p>Compare these arguments with the edit. Branch execution is unverified.</p>
    {matches.slice(0,limit).map(({test,line,detail,different})=><a key={test.id} target="_blank" rel="noreferrer"
      href={sourceUrl(report,a,test,line)} className={"block border-t border-white/10 pt-2 leading-5 hover:underline "+long}>
      <span className="block font-mono text-violet-200">{test.name} ↗</span>
      <span className={different?"text-amber-200":""}>{detail}</span>
    </a>)}
    {matches.length>limit && <p>{matches.length-limit} more in the linked tests</p>}
  </div>;
}

export function PRTests({analysis:a,report,inspect}:Props) {
  const [limit,setLimit] = useState(20);
  const map = a.testMap;
  if (!map) return null;
  const outgoing = new Map(a.nearby.filter(e => e.from.isTest && e.from.revision === "head" && !e.to.isTest)
    .map(e => [e.from.id,e]));
  const origin = (fn:ImpactFunction) => <a key={fn.id} className={source+" py-1.5"} href={sourceUrl(report,a,fn)} target="_blank" rel="noreferrer">{fn.name} ↗</a>;
  return <section aria-label="Test evidence">
    <Status analysis={a}/>
    <div className={panel+" p-4 sm:p-5"}>
      <h2 className={title}>Tests added or edited</h2>
      <TestTotals analysis={a}/>
      <p className="mt-2 text-sm leading-6 text-slate-400">A path shows that a test can reach changed code. Only running the test can confirm which branches it exercises. Likely matches share code identifiers and count separately.</p>
      <TestFocus analysis={a} report={report} limit={limit}/>
      {map.edited.slice(0,limit).map(item=><article className="mt-4 min-w-0 space-y-2 border-t border-white/10 pt-4" key={item.test.id}>
        <TestLabel item={item}/>
        <h3 className={"text-sm font-semibold "+long}>{item.test.name}</h3>
        <a className={source} href={sourceUrl(report,a,item.test,item.testLine)} target="_blank" rel="noreferrer">{item.test.file}:{item.testLine}<ArrowUpRight size={14}/></a>
        {item.example && <a className="block break-all rounded-lg bg-blue-500/[.06] p-3 font-mono text-xs leading-5 text-blue-200 hover:underline" href={sourceUrl(report,a,item.test,item.exampleLine)} target="_blank" rel="noreferrer">{item.example} ↗</a>}
        {item.assertion && <pre className="whitespace-pre-wrap break-all rounded-lg bg-emerald-500/[.06] p-3 text-xs leading-5 text-emerald-200">{item.assertion}</pre>}
        <p className={"text-sm text-slate-300 "+long}>{item.reason}</p>
        {!item.path && outgoing.has(item.test.id) && <div className="space-y-2">
          <span className="text-xs text-slate-400">One call from this test · Connection to the change unknown</span>
          <Trace path={{revision:"head", edges:[outgoing.get(item.test.id)!]}} report={report} analysis={a}/>
        </div>}
        {item.path ? <>
          <Trace path={item.path} report={report} analysis={a} targetLine={item.targetLine}/>
          <button className={link} onClick={()=>inspect(item.path)}>Inspect in blast radius <ArrowRight size={15}/></button>
        </> : item.target && <a href={sourceUrl(report,a,item.target,item.targetLine)} className={source} target="_blank" rel="noreferrer">Likely match · {item.target.revision === "base" && "Before PR · "}{item.target.name} · {item.target.file}:{item.targetLine} ↗</a>}
      </article>)}
      {limit < map.edited.length && <button className={link+" mt-3"} onClick={()=>setLimit(limit+20)}>More edited tests</button>}
      <details className="mt-4 border-t border-white/10 pt-4">
        <summary className="cursor-pointer text-sm text-slate-200">{map.unchanged.length} unchanged tests with paths at the PR head</summary>
        <div className="grid gap-1 py-2">{map.unchanged.slice(0,limit).map(origin)}</div>
        {limit < map.unchanged.length && <button className={link} onClick={()=>setLimit(limit+20)}>More unchanged tests</button>}
      </details>
      {!!map.removed.length && <details className="mt-4"><summary className="cursor-pointer text-sm text-rose-200">{map.removed.length} removed tests · Before PR</summary>
        <div className="grid py-2">{map.removed.slice(0,limit).map(origin)}</div>
        {limit < map.removed.length && <button className={link} onClick={()=>setLimit(limit+20)}>More removed tests</button>}
      </details>}
    </div>
  </section>;
}
