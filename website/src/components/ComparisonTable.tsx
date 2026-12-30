import { motion } from "framer-motion";
import GlassCard from "./GlassCard";

const workflows = [
  { task: "Index a repository", cli: "cgc index .", mcp: "add_code_to_graph, then check_job_status" },
  { task: "Find symbols", cli: "cgc find name my_function", mcp: "find_code" },
  { task: "Trace calls and inheritance", cli: "cgc analyze callers my_function", mcp: "analyze_code_relationships" },
  { task: "Review unused-code candidates", cli: "cgc analyze dead-code", mcp: "find_dead_code" },
  { task: "Monitor source changes", cli: "cgc watch . --sync-on-start", mcp: "watch_directory" },
  { task: "Load a graph bundle", cli: "cgc bundle load bundle_name", mcp: "load_bundle" },
  { task: "Compare a planned refactor", cli: "cgc simulate compare changes.json", mcp: "simulate_architectural_change" },
  { task: "Find churn and complexity hotspots", cli: "cgc simulate timeline", mcp: "analyze_architectural_evolution" },
  { task: "Summarize a codebase", cli: "cgc report", mcp: "generate_report" },
  { task: "Inspect database schemas", cli: "cgc datasource mysql --help", mcp: "find_datasource_nodes, after CLI ingestion" },
];

export default function ComparisonTable() {
  return (
    <section className="relative flex items-center justify-center bg-black py-24 px-4 overflow-hidden">
      <div className="container mx-auto max-w-6xl relative z-10">
        <motion.div
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          viewport={{ once: true }}
          className="text-center mb-12"
        >
          <h2 className="text-3xl sm:text-4xl md:text-5xl font-black mb-6 uppercase tracking-tight text-white">
            Why CodeGraphContext?
          </h2>
          <p className="text-sm font-mono text-gray-400 max-w-3xl mx-auto">
            Query the same source graph from your terminal or an MCP-connected assistant.
            Calls, imports, and source locations give you evidence to inspect during debugging and refactoring.
          </p>
        </motion.div>

        <div className="hidden md:block bg-[#050505] border border-white/10 rounded-2xl overflow-hidden">
          <table className="w-full table-fixed border-collapse text-sm">
            <thead className="bg-[#0a0a0a] text-left text-gray-200">
              <tr>
                <th scope="col" className="px-6 py-5 w-1/4">Task</th>
                <th scope="col" className="px-6 py-5">CLI</th>
                <th scope="col" className="px-6 py-5">MCP tools</th>
              </tr>
            </thead>
            <tbody>
              {workflows.map(row => (
                <tr key={row.task} className="border-t border-white/10">
                  <th scope="row" className="px-6 py-5 text-left font-semibold text-gray-200">{row.task}</th>
                  <td className="px-6 py-5 font-mono text-cyan-300 break-words">{row.cli}</td>
                  <td className="px-6 py-5 font-mono text-purple-300 break-words">{row.mcp}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="md:hidden space-y-4">
          {workflows.map(row => (
            <GlassCard key={row.task} hoverable={false} className="p-5 bg-black border-white/20">
              <h3 className="text-sm font-semibold text-gray-200 mb-3">{row.task}</h3>
              <dl className="text-xs space-y-2">
                <dt className="text-gray-400">CLI</dt>
                <dd className="font-mono text-cyan-300 break-words">{row.cli}</dd>
                <dt className="text-gray-400">MCP tools</dt>
                <dd className="font-mono text-purple-300 break-words">{row.mcp}</dd>
              </dl>
            </GlassCard>
          ))}
        </div>
        <p className="text-xs text-gray-400 text-center mt-6">
          Coverage depends on the language, indexer, and source construct. Review inferred links and unused-code candidates against source and tests.{' '}
          <a href="https://codegraphcontext.github.io/reference/mcp-operating-notes/" className="underline text-cyan-300">Read coverage notes</a>
        </p>
      </div>
    </section>
  );
}
