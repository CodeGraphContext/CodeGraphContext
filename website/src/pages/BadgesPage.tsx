import React, { useState } from "react";
import { useSearchParams, Link } from "react-router-dom";
import { motion } from "framer-motion";
import { Award, Code2, Sparkles, ArrowRight } from "lucide-react";
import BadgeGenerator from "@/components/BadgeGenerator";
import GraphEmbedGenerator from "@/components/GraphEmbedGenerator";
import Footer from "@/components/Footer";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { parseRepoInput, getExploreRoute } from "@/lib/repo-provider";

const SAMPLE_REPOS = [
  "psf/requests",
  "pallets/flask",
  "gin-gonic/gin",
  "CodeGraphContext/CodeGraphContext",
];

const BadgesPage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const initialRepo =
    searchParams.get("repo") || "CodeGraphContext/CodeGraphContext";
  const initialBranch = searchParams.get("branch") || "";
  const initialTab = searchParams.get("tab") === "embed" ? "embed" : "badge";

  const [repoInput, setRepoInput] = useState(initialRepo);
  const parsed = parseRepoInput(repoInput);
  const exploreRoute = parsed ? getExploreRoute(parsed) : "/explore";

  return (
    <div className="min-h-screen bg-black text-white pt-24 pb-0 flex flex-col">
      <main className="flex-1 w-full max-w-6xl mx-auto px-4 md:px-6 pb-20">
        {/* Ambient glows */}
        <div className="pointer-events-none fixed inset-0 overflow-hidden -z-0">
          <div className="absolute top-24 left-1/4 w-96 h-96 bg-purple-600/10 rounded-full blur-[140px]" />
          <div className="absolute top-40 right-1/4 w-80 h-80 bg-cyan-500/10 rounded-full blur-[140px]" />
        </div>

        {/* Header */}
        <motion.div
          initial={{ opacity: 0, y: 16 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.4 }}
          className="relative z-10 text-center max-w-3xl mx-auto mb-10"
        >
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-purple-500/30 bg-purple-500/10 text-purple-300 text-xs font-mono uppercase tracking-widest mb-5">
            <Sparkles className="w-3.5 h-3.5" />
            Share Your Code Graph
          </div>
          <h1 className="text-4xl md:text-5xl font-black tracking-tight mb-4">
            README Badges &amp;{" "}
            <span className="bg-gradient-to-r from-purple-400 to-cyan-400 bg-clip-text text-transparent">
              Graph Embeds
            </span>
          </h1>
          <p className="text-gray-400 text-base md:text-lg">
            Add a live SVG badge to your GitHub README or embed an interactive
            code graph directly in your docs site, blog, or release notes.
          </p>
        </motion.div>

        {/* Shared repository input */}
        <div className="relative z-10 max-w-2xl mx-auto mb-10 p-5 rounded-2xl border border-white/10 bg-zinc-950/70 backdrop-blur-md">
          <Label
            htmlFor="shared-repo-input"
            className="text-xs font-mono uppercase tracking-widest text-gray-400 mb-2 block"
          >
            Repository (GitHub or GitLab URL / owner/repo)
          </Label>
          <div className="flex flex-col sm:flex-row gap-3">
            <Input
              id="shared-repo-input"
              value={repoInput}
              onChange={(e) => setRepoInput(e.target.value)}
              placeholder="e.g. psf/requests or https://github.com/owner/repo"
              className="bg-black/70 border-white/15 text-white font-mono text-sm h-11"
            />
            <Link
              to={exploreRoute}
              className="inline-flex items-center justify-center gap-2 whitespace-nowrap px-4 h-11 rounded-md border border-cyan-500/30 bg-cyan-500/10 hover:bg-cyan-500/20 text-cyan-200 text-xs font-semibold uppercase tracking-wider transition-colors"
            >
              Open Graph
              <ArrowRight className="w-3.5 h-3.5" />
            </Link>
          </div>
          <div className="flex flex-wrap items-center gap-2 mt-3">
            <span className="text-[11px] text-gray-500 font-mono">Try:</span>
            {SAMPLE_REPOS.map((sample) => (
              <button
                key={sample}
                type="button"
                onClick={() => setRepoInput(sample)}
                className={`text-[11px] font-mono px-2.5 py-1 rounded-full border transition-colors ${
                  repoInput.trim() === sample
                    ? "border-purple-500/60 bg-purple-500/20 text-purple-200"
                    : "border-white/10 bg-white/5 text-gray-400 hover:text-white hover:border-white/25"
                }`}
              >
                {sample}
              </button>
            ))}
          </div>
        </div>

        {/* Generator Tabs */}
        <Tabs defaultValue={initialTab} className="relative z-10 w-full">
          <div className="flex justify-center mb-8">
            <TabsList className="bg-zinc-950 border border-white/10 p-1 rounded-full">
              <TabsTrigger
                value="badge"
                className="rounded-full px-5 py-2 text-xs font-semibold uppercase tracking-wider data-[state=active]:bg-purple-600 data-[state=active]:text-white flex items-center gap-2"
              >
                <Award className="w-3.5 h-3.5" />
                SVG Badge
              </TabsTrigger>
              <TabsTrigger
                value="embed"
                className="rounded-full px-5 py-2 text-xs font-semibold uppercase tracking-wider data-[state=active]:bg-cyan-600 data-[state=active]:text-white flex items-center gap-2"
              >
                <Code2 className="w-3.5 h-3.5" />
                Interactive Embed
              </TabsTrigger>
            </TabsList>
          </div>

          <TabsContent value="badge" className="mt-0">
            <BadgeGenerator
              repoInput={repoInput}
              onRepoInputChange={setRepoInput}
              defaultBranch={initialBranch}
            />
          </TabsContent>

          <TabsContent value="embed" className="mt-0">
            <GraphEmbedGenerator
              repoInput={repoInput}
              onRepoInputChange={setRepoInput}
              defaultBranch={initialBranch}
            />
          </TabsContent>
        </Tabs>
      </main>

      <Footer />
    </div>
  );
};

export default BadgesPage;
