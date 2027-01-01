import { forwardRef } from "react";
import { FileCode2, Folder, GitPullRequest, Network } from "lucide-react";
import { MAP_LIMIT, type PRReport, type ReportFile } from "../lib/pr-report";

const colors = ["#b397ff", "#54d8eb", "#ffb96e", "#82a8ff", "#f493c5", "#69dfb6", "#f8df83", "#76c1fd"];
const mono = "ui-monospace, 'DejaVu Sans Mono', monospace";
const sans = "Inter, 'DejaVu Sans', sans-serif";

function compact(value: string, limit: number) {
  const letters = Array.from(value.replace(/[\p{Cc}\p{Cf}]/gu, " "));
  // Avoid overlapping the diff counts when a font uses full-width glyphs.
  if (/[\u2e80-\uffff]|\p{Extended_Pictographic}/u.test(value)) limit = Math.floor(limit * .56);
  if (letters.length <= limit) return letters.join("");
  const end = Math.ceil(limit * 0.52);
  return letters.slice(0, limit - end - 1).join("") + "…" + letters.slice(-end).join("");
}

function branch(x: number, y: number, x2: number, y2: number) {
  const mid = (x2 + x) / 2;
  return `M${x},${y} C${mid},${y} ${mid},${y2} ${x2},${y2}`;
}

interface MapProps {
  report: PRReport;
  selected?: string;
  onSelect?: (path: string) => void;
  mobile?: boolean;
  print?: boolean;
}

// Edges represent directory membership. They never imply a dependency.
export function PRChangeMap({ report, selected, onSelect, mobile, print }: MapProps) {
  const files = report.files.slice(0, MAP_LIMIT);
  // A selection from the full list can be outside the ranked preview.
  if (selected && !files.some(file => file.path === selected)) {
    const extra = report.files.find(file => file.path === selected);
    if (extra) files[files.length - 1] = extra;
  }
  const groups = new Map<string, ReportFile[]>();
  for (const file of files) {
    if (!groups.has(file.folder)) groups.set(file.folder, []);
    groups.get(file.folder).push(file);
  }
  const width = mobile ? 380 : 1060;
  const row = mobile ? 64 : print ? 49 : 60;
  const height = print ? 400 : Math.max(mobile ? 120 : 310, files.length * row + 28);
  const step = Math.min(row * (print ? 2.8 : 1.55), (height - row) / Math.max(1, files.length - 1));
  const start = (height - (files.length - 1) * step) / 2;
  const cy = height / 2;
  let index = 0;
  const dirs = [...groups.entries()].map(([path, members], i) => {
    const top = start + step * index;
    index += members.length;
    return { path, members, color: colors[i], top, y: top + (members.length - 1) * step / 2 };
  });

  return (
    <svg xmlns="http://www.w3.org/2000/svg" viewBox={`0 0 ${width} ${height}`}
      width={print ? 1120 : "100%"} height={print ? 408 : undefined} x={print ? 40 : undefined} y={print ? 132 : undefined}
      fontFamily={mono} role={onSelect ? "group" : "img"} aria-label="Changed files grouped by folder">
      {!mobile && <>
        {dirs.map(({ path, y, color }) => (
          <g key={path} fill="none" stroke={color}>
            <path d={branch(87, cy, 220, y)} strokeWidth="12" opacity=".075" />
            <path d={branch(87, cy, 220, y)} strokeWidth="2.6" opacity=".82" />
          </g>
        ))}
        <g transform={`translate(86 ${cy})`}>
          <circle r="75" fill="#a389ff" fillOpacity=".04" stroke="#51437a" strokeDasharray="2 6" />
          <circle r="62" fill="#221d3e" stroke="#554386" />
          <circle r="52" fill="#2d234f" stroke="#ac92ff" strokeWidth="2" />
          <GitPullRequest x="-16" y="-31" size={32} color="#cebaff" />
          <text y="24" textAnchor="middle" fontWeight="bold" fontSize={report.meta.prNumber > 99999 ? 13 : 18} fill="#ede6ff">
            #{report.meta.prNumber}
          </text>
        </g>
      </>}
      {dirs.map(({ path, members, color, top, y }) => (
        <g key={path}>
          {!mobile && <g>
            <title>{path}</title>
            <rect x="220" y={y - 19} width="238" height="38" rx="9" fill={color} fillOpacity=".09" stroke={color} strokeOpacity=".48" />
            <Folder x="234" y={y - 10} size={20} color={color} />
            <text x="266" y={y + 6} fontSize={path.length >= 20 ? 13.5 : 16} fill={color}>{compact(path === "/" ? "Repository root" : path, 22)}</text>
          </g>}
          {members.map((file, i) => {
            const fy = top + step * i;
            const active = selected === file.path;
            const x = mobile ? 28 : 562;
            const origin = mobile ? 10 : 458;
            const plus = file.additions;
            const minus = file.deletions;
            const large = Math.max(plus ?? 0, minus ?? 0) >= 10000;
            return (
              <g key={file.path} role={onSelect ? "button" : undefined} tabIndex={onSelect ? 0 : undefined}
                aria-label={file.path} aria-pressed={onSelect ? active : undefined}
                className={onSelect ? "group cursor-pointer outline-none" : undefined}
                onClick={onSelect ? () => onSelect(file.path) : undefined}
                onKeyDown={event => {
                  if (onSelect && (event.key === "Enter" || event.key === " ")) {
                    event.preventDefault();
                    onSelect(file.path);
                  }
                }}>
                <title>{file.path}</title>
                {mobile && i > 0 && <path d={`M10,${fy - step} V${fy}`} stroke={color} strokeOpacity=".6" />}
                <path d={branch(origin, mobile ? fy : y, x, fy)} fill="none" stroke={color} strokeOpacity={active ? 1 : .65} strokeWidth={active ? 3 : 1.8} />
                <circle cx={origin} cy={mobile ? fy : y} r="3.5" fill={color} />
                <rect x={x} width={width - x - 6} y={fy - (mobile ? 27 : 20)} height={mobile ? 54 : 40} rx="9"
                  fill={active ? "#25253b" : "#151c2a"} stroke={active ? color : "#30394a"} strokeWidth={active ? 2 : 1}
                  className={onSelect ? "group-hover:stroke-slate-300 group-focus-visible:stroke-white" : undefined} />
                <circle cx={x} cy={fy} r="4.5" fill={color} />
                <FileCode2 x={x + 15} y={fy - 10} size={20} color={color} />
                <text x={x + 46} y={fy + (mobile ? -2 : 6)} fill="#eef2ff" fontSize={mobile ? 14 : 17}>
                  {compact(file.name, mobile ? 21 : 27)}
                </text>
                {mobile && <text x={x + 46} y={fy + 16} fill={color} fontSize="12">{compact(path, 25)}</text>}
                <g textAnchor="end" fontSize={mobile ? (large ? 11 : 13) : (large ? 13 : 16)}>
                  {plus == null
                    ? <text x={width - 21} y={fy + 5} fill="#99a7bc">—</text>
                    : <>
                      <text x={width - (mobile ? 21 : 101)} y={fy + (mobile ? -2 : 6)} fill="#5ae7aa">+{plus}</text>
                      <text x={width - 21} y={fy + (mobile ? 16 : 6)} fill="#ff8998">−{minus}</text>
                    </>}
                </g>
              </g>
            );
          })}
        </g>
      ))}
    </svg>
  );
}

function ReviewLine({ report }: { report: PRReport }) {
  const { reviewPath, files } = report;
  if (!files.length) return null;
  return (
    <text x="48" y="574" fontSize="18" fill="#b3bfd2">
      {reviewPath ? <>
        Review path
        <tspan dx="20" fontFamily={mono} fill="#e4dcff">{compact(reviewPath.from.name, 34)}</tspan>
        <tspan dx="12" fill="#aa94fb">{reviewPath.type}</tspan>
        <tspan dx="12" fontFamily={mono} fill="#e4dcff">{compact(reviewPath.to.name, 34)}</tspan>
      </> : <>
        Largest file change
        <tspan dx="20" fontFamily={mono} fill="#e4dcff">{compact(files[0].path, 72)}</tspan>
      </>}
    </text>
  );
}

function cardTitle(title: string) {
  const letters = Array.from(title.replace(/[\p{Cc}\p{Cf}]/gu, " "));
  // Trim the end of long titles, allowing extra space for wide characters.
  let width = 0;
  for (const [i, char] of letters.entries()) {
    width += /[WM@]|[^\x20-\x7e]/u.test(char) ? 1.12 : /[A-Z]/.test(char) ? .82 : .66;
    if (width > 39) return letters.slice(0, i).join("") + "…";
  }
  return letters.join("");
}

export const PRShareCard = forwardRef<SVGSVGElement, { report: PRReport }>(({ report }, ref) => (
  <svg ref={ref} xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 675" width="1200" height="675"
    role="img" aria-label={`Change map for ${report.meta.repo} PR #${report.meta.prNumber}`}
    fontFamily={sans} style={{ width: "100%", height: "auto" }}>
    <defs>
      <pattern id="report-grid" patternUnits="userSpaceOnUse" width="22" height="22">
        <circle cx="1" cy="1" r="1" fill="#303749" />
      </pattern>
      <linearGradient id="report-accent">
        <stop stopColor="#a786ff" /><stop offset="1" stopColor="#56d8ee" />
      </linearGradient>
    </defs>
    <rect width="1200" height="675" fill="#0b101a" />
    <rect width="1200" height="5" fill="url(#report-accent)" />
    <Network x="46" y="34" size={27} color="#b39bff" />
    <text x="85" y="56" fill="#ede9ff" fontWeight="bold" fontSize="22">CodeGraphContext</text>
    <text x="1152" y="55" textAnchor="end" fill="#bcb2ee" fontSize="19" fontFamily={mono}>
      {compact(report.meta.repo, 53)} #{report.meta.prNumber}
    </text>
    <text x="46" y="110" fontSize={/^[\x20-\x7e]{1,31}$/.test(report.meta.prTitle) ? 34 : 27} fontWeight="bold" fill="#f6f8fc">{cardTitle(report.meta.prTitle)}</text>
    <path d="M46 130 H1154 M46 596 H1154" stroke="#30394a" />
    <rect x="42" y="134" width="1116" height="406" fill="url(#report-grid)" opacity=".65" />
    <PRChangeMap report={report} print />
    <ReviewLine report={report} />
    <text x="48" y="639" fontWeight="bold" fontSize="20" fill="#ecf2ff">
      {report.partial ? `Top ${Math.min(MAP_LIMIT, report.files.length)} of ${report.files.length} loaded` : report.total > MAP_LIMIT ? `Top ${MAP_LIMIT} of ${report.total} files` : report.coverage}
      <tspan dx="20" fontFamily={mono} fill="#5ae7aa">+{report.additions}</tspan>
      <tspan dx="14" fontFamily={mono} fill="#ff8998">−{report.deletions}</tspan>
      {report.fromPatches && <tspan dx="14" fontSize="15" fill="#abb6cd">visible patches</tspan>}
    </text>
    <text x="1152" y="639" textAnchor="end" fontSize="17" fill="#aab5ca">
      {report.partial ? `${report.total} total files · ` : ""}{report.source} · {report.commit} <tspan dx="14" fill="#bca9ff" fontWeight="bold">cgc.codes</tspan>
    </text>
  </svg>
));
PRShareCard.displayName = "PRShareCard";
