import { forwardRef, useMemo } from "react";
import { Network } from "lucide-react";
import type { PRReport } from "../lib/pr-report";
import type { ImpactEdge, ImpactFunction, ImpactPath, PRAnalysis, ReviewFinding } from "../lib/pr-impact-types";
import { chain, diagramName, endOf, label, neighborhood, representative } from "../lib/pr-traces";

const ink = {
  test: { line: "#56e4bc", bg: "#0e2b29", border: "#206755" },
  caller: { line: "#94bcff", bg: "#142443", border: "#335483" },
  changed: { line: "#ffbf75", bg: "#332416", border: "#825329" },
};
const mono = "ui-monospace, 'DejaVu Sans Mono', monospace";
const sans = "Inter, 'DejaVu Sans', sans-serif";
function fit(value: string, count: number) {
  const clean = Array.from(value.replace(/[\p{Cc}\p{Cf}]/gu, " "));
  if (/[^\x20-\x7e]/.test(value)) count = Math.floor(count * .55);
  if (clean.length <= count) return clean.join("");
  const start = Math.floor(count * .42);
  return clean.slice(0, start).join("") + "…" + clean.slice(start - count + 1).join("");
}
const tone = (fn: ImpactFunction) => fn.isTest ? ink.test : fn.status === "unchanged" ? ink.caller : ink.changed;
interface Props {
  analysis: PRAnalysis;
  path?: ImpactPath;
  focus?: ImpactFunction;
  onFocus?: (fn: ImpactFunction) => void;
  print?: boolean;
}

/** Reuse the same vector nodes and edges for the live diagram and the card. */
export function PRCallMap({ analysis, path, focus, onFocus, print }: Props) {
  const { hub, incoming, outgoing } = useMemo(() => neighborhood(analysis, path, focus), [analysis, path, focus]);
  if (!hub) return null;
  const width = 1080, w = 294, gap = (width - 3 * w) / 2;
  const x = incoming.length && outgoing.length ? w + gap
    : incoming.length ? 610 : outgoing.length ? 176 : (width - w) / 2;
  const ys = (n: number) => n === 3 ? [52, 164, 276] : n === 2 ? [104, 224] : [164];
  function node(fn: ImpactFunction, left: number, y: number, selected = false) {
    const paint = tone(fn);
    const file = fn.file.split("/").pop() + ":" + fn.line;
    const name = diagramName(fn.name);
    const boundary = Math.max(name.lastIndexOf("_", 23), name.lastIndexOf(" ", 23)) + 1;
    const split = boundary >= 10 && name.length - boundary <= 24 ? boundary : 24;
    const lines = name.length > 23 && /^[ -~]+$/.test(name)
      ? [name.slice(0, split), fit(name.slice(split), 24)] : [fit(name, 23)];
    return <g transform={`translate(${left} ${y - 46})`}
      className={onFocus ? "group cursor-pointer" : undefined}
      role={onFocus ? "button" : undefined} tabIndex={onFocus ? 0 : undefined}
      aria-label={onFocus ? `Focus ${fn.name} in ${fn.file}` : undefined}
      onClick={onFocus ? () => onFocus(fn) : undefined}
      onKeyDown={event => {
        if (onFocus && (event.key === "Enter" || event.key === " ")) {
          event.preventDefault(); onFocus(fn);
        }
      }}>
      <title>{fn.name} · {fn.file}:{fn.line}</title>
      {selected && <rect x="-5" y="-5" width={w+10} height="102" rx="17" fill={paint.line} opacity=".1" />}
      <rect width={w} height="92" rx="12" fill={paint.bg} stroke={selected ? paint.line : paint.border}
        strokeWidth={selected ? 2 : 1.5} className={onFocus ? "group-hover:stroke-white group-focus-visible:stroke-white" : undefined} />
      <circle cx="20" cy="20" r="4.5" fill={paint.line}/>
      <text x="33" y="25" fontSize="15" fontWeight="600" fill={paint.line} fontFamily={sans}>{label(fn)}{fn.isTest && fn.status !== "unchanged" ? " · " + fn.status : ""}</text>
      {lines.map((line, i) => <text key={i} x="16" y={lines.length > 1 ? 44 + i*18 : 52}
        fontSize={lines.length > 1 ? 16 : 18} fontWeight="bold" fill="#f3f7ff">{line}</text>)}
      <text x="16" y={lines.length > 1 ? 82 : 77} fontSize="16" fill="#bdcadb">{fit(file, 26)}</text>
    </g>;
  }
  function branch(edge: ImpactEdge, i: number, left: boolean) {
    const fn = left ? edge.from : edge.to;
    const dx = left ? x - gap - w : x + w + gap;
    const y = ys(left ? incoming.length : outgoing.length)[i];
    const x1 = left ? dx + w : x + w, x2 = x1 + gap;
    const y1 = left ? y : 164, y2 = left ? 164 : y;
    const mid = x1 + gap / 2;
    const color = tone(fn).line;
    return <g key={(left ? "l" : "r") + fn.id}>
      <path d={`M${x1} ${y1} C${mid} ${y1}, ${mid} ${y2}, ${x2-10} ${y2}`}
        stroke={color} strokeDasharray={edge.inferred ? "6 5" : undefined} strokeWidth="2.4" fill="none" opacity=".86" />
      <path d={`M${x2 - 14} ${y2 - 6} l12 6 -12 6z`} fill={color} />
      {node(fn, dx, y)}
    </g>;
  }
  return <svg viewBox="0 0 1080 328" width={print ? 1080 : "100%"} height={print ? 328 : undefined}
    role={print ? "img" : "group"} aria-label="Function call graph" fontFamily={mono}>
    {incoming.map((e,i) => branch(e,i,true))}
    {outgoing.map((e,i) => branch(e,i,false))}
    {node(hub, x, 164, true)}
  </svg>;
}

const variants = {
  regression: { text: "Potential regression", color: "#ffb18b" },
  test: { text: "Test to add", color: "#56e4bc" },
  question: { text: "Review question", color: "#baa9ff" },
};

// Reserve extra width for wide and non-Latin glyphs. Keep each export self-contained.
function wrap(value: string, width: number, limit: number) {
  const lines = [""];
  let used = 0;
  for (const ch of value.replace(/[\p{Cc}\p{Cf}]/gu, " ").replace(/\s+/g, " ").trim()) {
    const cost = /[^ -~]/.test(ch) ? 1.05 : /[WM@%]/.test(ch) ? 1 : /[il., ']/.test(ch) ? .37 : /[A-Z]/.test(ch) ? .82 : .66;
    if (used + cost > width) {
      const last = lines.length - 1;
      if (lines.length === limit) {
        lines[last] = lines[last].trimEnd() + "…";
        break;
      }
      const split = lines[last].lastIndexOf(" ");
      let carry = "";
      if (ch !== " " && split > lines[last].length * .6) {
        carry = lines[last].slice(split + 1);
        lines[last] = lines[last].slice(0, split);
      }
      lines.push(carry);
      used = carry.length * .82;
      if (ch === " ") continue;
    }
    lines[lines.length - 1] += ch;
    used += cost;
  }
  return lines;
}

/** Use only the actual evidence chain. A second row folds back for longer paths. */
function FindingPath({ finding }: { finding: ReviewFinding }) {
  const steps = chain(finding.path);
  const twoRows = steps.length > 4;
  const cols = twoRows ? Math.ceil(steps.length / 2) : steps.length;
  const gap = cols > 4 ? 34 : 46;
  const w = Math.min(460, (1112 - gap * (cols - 1)) / cols);
  const x = (1200 - (cols * w + (cols - 1) * gap)) / 2;
  const h = twoRows ? 98 : 128;
  const chars = Math.floor((w - 28) / 10.7);
  return <g fontFamily={mono}>
    {steps.map((fn,i) => {
      const lower = i >= cols;
      const left = x + (lower ? 2 * cols - i - 1 : i) * (w + gap);
      const top = twoRows ? (lower ? 449 : 319) : 367;
      const edge = finding.path.edges[i];
      const paint = tone(fn);
      const filename = fn.file.split("/").pop();
      const file = filename + ":" + (edge ? edge.line ?? fn.line : finding.line);
      const name = fn.name.length <= chars * 2 ? fn.name : diagramName(fn.name);
      const split = Math.max(name.lastIndexOf(".", chars - 1), name.lastIndexOf("_", chars - 1)) + 1;
      const at = split > chars / 2 ? split : chars;
      const lines = name.length > chars && /^[ -~]+$/.test(name)
        ? [name.slice(0,at),fit(name.slice(at),chars)] : [fit(name,chars)];
      const down = i === cols - 1;
      const length = (down ? 32 : gap) - 8;
      return <g key={i} transform={`translate(${left} ${top})`}>
        {edge && <g transform={down ? `translate(${w/2} ${h+4}) rotate(90)` : lower
          ? `translate(-4 ${h/2}) rotate(180)` : `translate(${w+4} ${h/2})`}>
          <path d={`M0 0H${length-6}`} stroke="#9eb0cf" strokeWidth="2.6" strokeDasharray={edge.inferred ? "5 4" : undefined}/>
          <path d={`M${length} 0l-10 -6v12z`} fill="#9eb0cf"/>
        </g>}
        <rect width={w} height={h} rx="12" fill={paint.bg} stroke={paint.border} strokeWidth="1.7"/>
        <circle cx="19" cy="20" r="4.5" fill={paint.line}/>
        <text x="32" y="25" fontFamily={sans} fontSize="15" fontWeight="bold" fill={paint.line}>{label(fn)}</text>
        {lines.map((part,j) => <text key={j} x="14" y={h/2 + 6 + (j - (lines.length - 1)/2)*20}
          fontSize="17" fontWeight="bold" fill="#f3f7ff">{part}</text>)}
        <text x="14" y={h-12} fontSize="16" fill="#bdcadb">{fit(file,chars)}</text>
      </g>;
    })}
  </g>;
}

function FindingContent({ finding, analysis }: { finding: ReviewFinding; analysis: PRAnalysis }) {
  const variant = variants[finding.kind];
  const { path } = finding;
  const title = wrap(finding.title, 31, 2);
  const detail = wrap(finding.detail, 52, title.length === 1 ? 3 : 2);
  return <>
    <path d="M44 78H1156" stroke="#324156" />
    <circle cx="51" cy="112" r="6" fill={variant.color}/>
    <text x="70" y="119" fontSize="21" fontWeight="bold" fill={variant.color}>{variant.text}</text>
    <text x="1156" y="119" textAnchor="end" fontFamily={mono} fontSize="18" fill="#c2cde2">
      {fit(endOf(path).file + ":" + finding.line, 65)}
    </text>
    {title.map((line,i) => <text key={i} x="44" y={166 + i*37} fontWeight="bold" fontSize="34" fill="#f4f7ff">{line}</text>)}
    {detail.map((line,i) => <text key={i} x="44" y={166 + title.length*37 + i*27} fontSize="21" fill="#d0daec">{line}</text>)}
    <rect x="32" y="278" width="1136" height="280" fill="url(#call-grid)"/>
    <text x="44" y="301" fontSize="17" fontWeight="bold" fill="#b7c6de">
      Call path · {path.revision === "base" ? "Before PR" : "PR head"}
    </text>
    <text x="1156" y="301" textAnchor="end" fontSize="17" fill="#b7c6de">
      {path.edges.some(edge => edge.inferred) ? "Dashed arrows indicate inferred calls" : "Static calls"}
    </text>
    <FindingPath finding={finding}/>
    <text x="44" y="582" fontSize="18" fill="#bfcee4">
      {analysis.changed.length} changed functions · {analysis.callers.length} unchanged callers · {analysis.tests.length} tests with paths · {analysis.testMap?.edited.length ?? 0} edited tests
    </text>
  </>;
}

interface CardProps {
  report: PRReport;
  analysis: PRAnalysis;
  /** Omit for the first finding or pass null to export the overview. */
  selected?: ReviewFinding | null;
}

export const PRImpactCard = forwardRef<SVGSVGElement, CardProps>(({report, analysis, selected = analysis.findings?.[0]}, ref) => {
  const path = representative(analysis);
  const graph = neighborhood(analysis,path);
  const title = Array.from(report.meta.prTitle.replace(/[\p{Cc}\p{Cf}]/gu, " "));
  const limit = /[^ -~]/.test(report.meta.prTitle) ? 33 : 55;
  const inferred = [...graph.incoming,...graph.outgoing].some(e => e.inferred);
  return <svg ref={ref} xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 675" width="1200" height="675"
    role="img" aria-label="CGC blast radius" fontFamily={sans} style={{width:"100%",height:"auto"}}>
    <rect width="1200" height="675" fill="#0a101c" />
    <defs>
      <pattern id="call-grid" patternUnits="userSpaceOnUse" width="21" height="21">
        <circle cx="1" cy="1" r="1.1" fill="#25324a" />
      </pattern>
      <linearGradient id="call-band"><stop stopColor="#9375ff"/><stop offset="1" stopColor="#63edc8"/></linearGradient>
    </defs>
    <rect width="1200" height="6" fill="url(#call-band)" />
    <Network x="44" y="31" size={28} color="#c0afff"/>
    <text x="84" y="54" fontWeight="bold" fontSize="22" fill="#f2eeff">CodeGraphContext</text>
    <text x="1154" y="54" fontSize="19" fontFamily={mono} fill="#c1b5ef" textAnchor="end">{fit(report.meta.repo,54)} #{report.meta.prNumber}</text>
    {selected?.path.edges.length ? <FindingContent finding={selected} analysis={analysis}/> : <>
    <text x="44" y="110" fontSize="30" fontWeight="bold" fill="#f4f7ff">{title.length > limit ? title.slice(0,limit).join("") + "…" : title.join("")}</text>
    <text x="44" y="158" fontSize="21" fontWeight="600">
      <tspan fill={ink.changed.line}>{analysis.changed.length} changed functions</tspan>
      <tspan dx="32" fill={ink.caller.line}>{analysis.callers.length} unchanged callers</tspan>
      <tspan dx="32" fill={ink.test.line}>{analysis.tests.length} tests with paths</tspan>
      {analysis.testMap && <tspan dx="32" fill="#c3b3fc">{analysis.testMap.edited.length} edited tests</tspan>}
    </text>
    <rect x="38" y="184" width="1124" height="356" fill="url(#call-grid)" />
    <g transform="translate(60 198)"><PRCallMap analysis={analysis} path={path} print/></g>
    <text x="44" y="578" fontSize="18" fill="#bfcde5">
      {path ? "Static call graph · " + (path.revision === "base" ? "before this PR" : "PR head") : "No upstream path found for this change"}
      {inferred && " · Dashed arrows indicate inferred calls"}
    </text>
    </>}
    <path d="M44 602H1156" stroke="#324156" />
    <text x="44" y="646" fontSize="18" fontFamily={mono} fill="#cbbcff">cgc.codes  /  {report.commit}</text>
    <text x="1156" y="646" fontSize="18" textAnchor="end" fill="#b7c1d6">
      {analysis.partial ? "Partial analysis · " : ""}{analysis.filesIndexed} files indexed · Tests not run
    </text>
  </svg>;
});
PRImpactCard.displayName = "PRImpactCard";
