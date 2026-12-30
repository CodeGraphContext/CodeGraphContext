import { useEffect, useId, useRef, useState } from "react";
import { Check, Copy, ExternalLink } from "lucide-react";
import { toast } from "sonner";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  BACKENDS,
  CLIENTS,
  OPERATING_SYSTEMS,
  PYTHON_VERSIONS,
  generateMcpConfig,
  getDefaultBackend,
  getUnavailableReason,
  type BackendId,
  type ClientId,
  type OsId,
  type PythonId,
} from "@/lib/mcp-config";

function detectOs(): OsId {
  const agent = navigator.userAgent;
  if (/Windows/i.test(agent)) return "windows";
  return /Mac/i.test(agent) ? "macos" : "linux";
}

function CopyBlock({ label, code }: { label: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout>>();

  useEffect(() => {
    setCopied(false);
    return () => clearTimeout(timer.current);
  }, [code]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      toast.success("Copied to clipboard!");
      clearTimeout(timer.current);
      timer.current = setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("Failed to copy");
    }
  };

  return (
    <div className="bg-[#1e1e1e] rounded-xl overflow-hidden border border-white/10 shadow-lg">
      <div className="bg-[#2d2d2d] pl-4 pr-2 py-1.5 flex items-center justify-between gap-3 border-b border-white/5">
        <span className="min-w-0 text-[11px] text-gray-300 font-mono break-all">{label}</span>
        <button
          type="button"
          onClick={handleCopy}
          aria-label={`Copy ${label}`}
          className="shrink-0 inline-flex items-center gap-1.5 rounded-md px-2 py-1.5 text-[11px] text-gray-300 hover:bg-white/10 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-400"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-green-500" /> : <Copy className="h-3.5 w-3.5" />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="px-4 py-3 font-mono text-xs sm:text-sm text-gray-200 whitespace-pre-wrap [overflow-wrap:anywhere]">
        <code>{code}</code>
      </pre>
    </div>
  );
}

interface Option<T extends string> {
  id: T;
  label: string;
  disabled?: boolean;
}

function Choice<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: Option<T>[];
  onChange: (value: T) => void;
}) {
  const id = useId();
  return (
    <div className="space-y-2 min-w-0">
      <Label htmlFor={id} className="text-xs text-gray-300">{label}</Label>
      <Select value={value} onValueChange={next => onChange(next as T)}>
        <SelectTrigger id={id} className="bg-white/5 border-white/15 text-white">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map(option => (
            <SelectItem key={option.id} value={option.id} disabled={option.disabled}>{option.label}</SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** Renders `code` spans inside a plain-text hint. */
function Hint({ text }: { text: string }) {
  return (
    <>
      {text.split("`").map((part, index) => index % 2
        ? <code key={index} className="text-gray-200 break-all">{part}</code>
        : part)}
    </>
  );
}

export default function McpConfigGenerator() {
  const [client, setClient] = useState<ClientId>("claude-desktop");
  const [os, setOs] = useState<OsId>(detectOs);
  const [python, setPython] = useState<PythonId>("3.12");
  // null follows the platform default until the user picks a backend.
  const [chosenBackend, setChosenBackend] = useState<BackendId | null>(null);
  const [commandPath, setCommandPath] = useState("");
  const pathId = useId();

  const defaultBackend = getDefaultBackend(os, python);
  const chosenProblem = chosenBackend && getUnavailableReason(chosenBackend, os, python);
  const backend = chosenBackend && !chosenProblem ? chosenBackend : defaultBackend;
  const backendLabel = (id: BackendId) => BACKENDS.find(item => item.id === id)?.label;

  const config = generateMcpConfig({ client, backend, os, python, commandPath });
  const clientInfo = CLIENTS.find(item => item.id === client)!;
  const hasAlternatives = config.files.length > 1 || Boolean(config.cli) || Boolean(config.deeplink);

  return (
    <div className="space-y-5 text-left">
      <div>
        <div className="grid sm:grid-cols-2 gap-4">
          <Choice<ClientId> label="MCP client" value={client} options={CLIENTS} onChange={setClient} />
          <Choice<OsId> label="Operating system" value={os} options={OPERATING_SYSTEMS} onChange={setOs} />
          <Choice<PythonId> label="Python version" value={python} options={PYTHON_VERSIONS} onChange={setPython} />
          <Choice<BackendId>
            label="Database"
            value={backend}
            options={BACKENDS.map(({ id, label }) => {
              const reason = getUnavailableReason(id, os, python);
              const suffix = reason ? ` (${reason})` : id === defaultBackend ? " (default)" : "";
              return { id, label: `${label}${suffix}`, disabled: Boolean(reason) };
            })}
            onChange={setChosenBackend}
          />
        </div>
        <p role="status" className="text-xs text-amber-300 [&:not(:empty)]:mt-3">
          {chosenProblem
            ? `${backendLabel(chosenBackend)} ${chosenProblem.replace(/^not/, "is not")}. Showing ${backendLabel(backend)}.`
            : null}
        </p>
      </div>

      <div className="space-y-2">
        <Label htmlFor={pathId} className="text-xs text-gray-300">Full path to cgc (optional)</Label>
        <Input
          id={pathId}
          value={commandPath}
          onChange={event => setCommandPath(event.target.value)}
          placeholder={os === "windows" ? "C:\\path\\to\\Scripts\\cgc.exe" : "/path/to/bin/cgc"}
          autoComplete="off"
          spellCheck={false}
          aria-describedby={`${pathId}-hint`}
          className="bg-white/5 border-white/15 text-white font-mono text-xs"
        />
        <p id={`${pathId}-hint`} className="text-xs text-gray-400">
          <Hint text={`Needed if your client cannot find \`cgc\`. Run \`${os === "windows" ? "where cgc" : "command -v cgc"}\` and paste the result.`} />
        </p>
      </div>

      <CopyBlock label="Install" code={config.install} />

      <div className="space-y-3">
        <p className="text-xs text-gray-300">
          {hasAlternatives ? `Connect ${clientInfo.label} using one of these:` : `Add this to your ${clientInfo.label} config:`}
        </p>
        {config.deeplink && (
          <a
            href={config.deeplink.url}
            className="inline-flex items-center gap-2 rounded-full bg-purple-600 hover:bg-purple-500 px-5 py-2.5 text-xs font-bold text-white transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-300"
          >
            {config.deeplink.label}
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        )}
        {config.cli && <CopyBlock label="Command" code={config.cli} />}
        {config.files.map(file => (
          <div key={file.path} className="space-y-1.5">
            {file.title && <p className="text-xs text-gray-400">{file.title}</p>}
            <CopyBlock label={file.path} code={file.content} />
          </div>
        ))}
      </div>

      <ul className="space-y-1.5 text-xs text-gray-400 list-disc pl-4">
        <li>If the file already has settings, merge this entry into it instead of replacing the file.</li>
        {config.notes.map(note => <li key={note}><Hint text={note} /></li>)}
        <li>
          <a href={clientInfo.docsUrl} target="_blank" rel="noopener noreferrer" className="underline text-cyan-300">
            {clientInfo.label} MCP docs
          </a>
        </li>
      </ul>
    </div>
  );
}
