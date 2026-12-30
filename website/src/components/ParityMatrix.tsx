import { Check, Minus } from "lucide-react";
import GlassCard from "./GlassCard";
import { LANGUAGES } from "@/data/language-support";

const scipDefaults = LANGUAGES.filter(l => l.scip === "default").length;
const scipOptIn = LANGUAGES.filter(l => l.scip === "opt-in").map(l => l.label).join(", ");
const browserFull = LANGUAGES.filter(l => l.browser === "full").length;
const browserClasses = LANGUAGES.filter(l => l.browser === "classes").map(l => l.label).join(", ");

const engines = ["Python engine", "SCIP", "Browser"] as const;

const capabilities: { label: string; values: [string, string, string] }[] = [
  {
    label: "Setup",
    values: ["Included with cgc index", "Set SCIP_INDEXER=true and install the language's indexer, or use Docker", "None, runs in the web explorer"],
  },
  {
    label: "Parsing",
    values: ["Tree-sitter", "Language indexers, with Tree-sitter for the remaining files", "Tree-sitter compiled to WASM"],
  },
  {
    label: "Languages and formats",
    values: [`${LANGUAGES.length}`, `${scipDefaults} by default, ${scipOptIn} as an opt-in`, `${browserFull}, plus ${browserClasses} class names`],
  },
  {
    label: "Links between files",
    values: ["Resolved from imports and scope", "Resolved by the language's own tooling", "Matched by name"],
  },
  { label: "Jupyter notebooks", values: ["Yes", "Parsed with Tree-sitter", "No"] },
  { label: "Maven and Gradle modules", values: ["Yes", "No", "No"] },
  { label: "Query from", values: ["CLI, MCP and HTTP API", "CLI, MCP and HTTP API", "Web explorer"] },
];

const Mark = ({ supported, limit }: { supported: boolean; limit?: string }) => {
  if (limit) return <span className="text-[11px] text-amber-300">{limit}</span>;
  return supported ? (
    <><Check aria-hidden className="inline h-4 w-4 text-cyan-300" /><span className="sr-only">Yes</span></>
  ) : (
    <><Minus aria-hidden className="inline h-4 w-4 text-gray-600" /><span className="sr-only">No</span></>
  );
};

const perColumn = Math.ceil(LANGUAGES.length / 3);
const languageColumns = [0, 1, 2].map(i => LANGUAGES.slice(i * perColumn, (i + 1) * perColumn));

export default function ParityMatrix() {
  return (
    <section id="languages" className="bg-black py-24 px-4">
      <div className="container mx-auto max-w-6xl">
        <div className="text-center mb-12">
          <h2 className="text-3xl sm:text-4xl md:text-5xl font-black mb-6 uppercase tracking-tight text-white">
            Language support
          </h2>
          <p className="text-sm font-mono text-gray-400 max-w-3xl mx-auto">
            CGC has three ways to index code. The Python engine covers the most languages, SCIP gives the most
            precise links, and the browser needs no install.
          </p>
        </div>

        <div className="hidden md:block bg-[#050505] border border-white/10 rounded-2xl overflow-hidden mb-8">
          <table className="w-full table-fixed border-collapse text-sm">
            <caption className="sr-only">Indexing engines compared</caption>
            <thead className="bg-[#0a0a0a] text-left text-gray-200">
              <tr>
                <th scope="col" className="px-6 py-4 w-1/5"><span className="sr-only">Capability</span></th>
                {engines.map(engine => <th key={engine} scope="col" className="px-6 py-4">{engine}</th>)}
              </tr>
            </thead>
            <tbody>
              {capabilities.map(row => (
                <tr key={row.label} className="border-t border-white/10 align-top">
                  <th scope="row" className="px-6 py-4 text-left font-semibold text-gray-200">{row.label}</th>
                  {row.values.map((value, i) => <td key={engines[i]} className="px-6 py-4 text-gray-400">{value}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="md:hidden space-y-4 mb-8">
          {engines.map((engine, i) => (
            <GlassCard key={engine} hoverable={false} className="p-5 border-white/20">
              <h3 className="text-sm font-semibold text-gray-200 mb-3">{engine}</h3>
              <dl className="text-xs space-y-2">
                {capabilities.map(row => (
                  <div key={row.label} className="grid grid-cols-[7.5rem_1fr] gap-3">
                    <dt className="text-gray-400">{row.label}</dt>
                    <dd className="text-gray-200">{row.values[i]}</dd>
                  </div>
                ))}
              </dl>
            </GlassCard>
          ))}
        </div>

        <div className="grid lg:grid-cols-3 gap-4">
          {languageColumns.map((languages, i) => (
            <div key={i} className="bg-[#050505] border border-white/10 rounded-2xl overflow-hidden">
              <table className="w-full border-collapse text-sm">
                <caption className="sr-only">Languages by engine, part {i + 1} of 3</caption>
                <thead className="bg-[#0a0a0a] text-xs text-gray-400">
                  <tr>
                    <th scope="col" className="px-4 py-3 text-left font-medium">Language</th>
                    <th scope="col" className="px-2 py-3 font-medium">Python</th>
                    <th scope="col" className="px-2 py-3 font-medium">SCIP</th>
                    <th scope="col" className="px-2 py-3 font-medium">Browser</th>
                  </tr>
                </thead>
                <tbody>
                  {languages.map(language => (
                    <tr key={language.key} className="border-t border-white/5">
                      <th scope="row" className="px-4 py-2 text-left font-normal text-gray-200">{language.label}</th>
                      <td className="px-2 py-2 text-center"><Mark supported /></td>
                      <td className="px-2 py-2 text-center"><Mark supported={Boolean(language.scip)} limit={language.scip === "opt-in" ? "Opt-in" : undefined} /></td>
                      <td className="px-2 py-2 text-center"><Mark supported={Boolean(language.browser)} limit={language.browser === "classes" ? "Classes" : undefined} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>

        <p className="text-xs text-gray-400 text-center mt-6 max-w-3xl mx-auto">
          SCIP indexes the main language of a repository and falls back to Tree-sitter if its indexer is unavailable.
          C and C++ also need a compile_commands.json. Coverage varies by language construct.{" "}
          <a href="https://codegraphcontext.github.io/contributing_languages/" className="underline text-cyan-300">Read language notes</a>
        </p>
      </div>
    </section>
  );
}
