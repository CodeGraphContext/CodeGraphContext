import React from "react";
import { FaGlobe, FaYoutube, FaMedium, FaTwitter, FaReddit, FaGithub, FaBook, FaBullhorn, FaStackOverflow } from "react-icons/fa";
import { SiVercel } from "react-icons/si";
import GlassCard from "./GlassCard";
import SectionDivider from "./SectionDivider";

export default function SocialMentionsTimeline() {
  const links = [
    { name: "Website", url: "https://cgc.codes/", icon: <FaGlobe />, color: "hsl(263 70% 65%)", button: "Check our website" },
    { name: "Youtube", url: "https://www.youtube.com/watch?v=KYYSdxhg1xU", icon: <FaYoutube />, color: "#FF0000", button: "Watch on YouTube" },
    { name: "Blog", url: "https://medium.com/@shashankshekharsingh1205/building-codegraphcontext-my-end-term-journey-in-summer-of-bitcoin-2025-422c9a4dc87e", icon: <FaMedium />, color: "#02B875", button: "Read the blog" },
    { name: "Twitter", url: "https://x.com/braidpool/status/1968683721625637203", icon: <FaTwitter />, color: "#1DA1F2", button: "View on Twitter/X" },
    { name: "PulseMCP", url: "https://www.pulsemcp.com/servers/codegraphcontext", icon: <FaBullhorn />, color: "#6366F1", button: "See on PulseMCP" },
    { name: "MCPMarket", url: "https://mcpmarket.com/server/codegraphcontext", icon: <FaBook />, color: "#6366F1", button: "View on MCPMarket" },
    { name: "StackerNews", url: "https://stacker.news/items/1227191", icon: <FaStackOverflow />, color: "#F48024", button: "See on StackerNews" },
    { name: "Glama.ai", url: "https://glama.ai/mcp/servers/CodeGraphContext/CodeGraphContext", icon: <FaGlobe />, color: "hsl(180 100% 70%)", button: "See on Glama.ai" },
    { name: "Github", url: "https://github.com/punkpeye/awesome-mcp-servers?tab=readme-ov-file#coding-agents", icon: <FaGithub />, color: "#ffffff", button: "See on GitHub" },
    { name: "Mcpservers.org", url: "https://mcpservers.org/servers/shashankss1205/codegraphcontext", icon: <FaGlobe />, color: "hsl(263 70% 65%)", button: "See on Mcpservers.org" },
    { name: "Skyworks", url: "https://skywork.ai/skypage/en/codegraph-smart-code-companion/1978349276941164544", icon: <SiVercel />, color: "#ffffff", button: "See on Skyworks" },
    { name: "Reddit", url: "https://www.reddit.com/r/mcp/comments/1o22gc5/i_built_codegraphcontext_an_mcp_server_that/", icon: <FaReddit />, color: "#FF5700", button: "See Reddit post" },
  ];

  return (
    <section className="py-12 md:py-16 px-4 relative bg-black">
      <SectionDivider variant="wave" className="absolute top-0 left-0 right-0 z-0 opacity-40" />
      <div className="mx-auto max-w-5xl relative z-10">
        <div className="text-center mb-8">
          <h2 className="text-2xl sm:text-3xl md:text-4xl font-black mb-3 text-white uppercase tracking-tight py-2">
            Social Mentions & Recognitions
          </h2>
          <p className="text-sm text-gray-400 max-w-xl mx-auto">
            Find CodeGraphContext in community discussions, articles and project directories.
          </p>
        </div>
        
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {links.map((link) => (
            <a
              key={link.url}
              href={link.url}
              target="_blank"
              rel="noopener noreferrer"
              className="block group min-w-0 rounded-2xl focus-visible:outline focus-visible:outline-2 focus-visible:outline-cyan-400"
            >
              <GlassCard className="h-full rounded-2xl p-4 flex items-center gap-3">
                <span aria-hidden="true" className="shrink-0 text-xl" style={{ color: link.color }}>
                  {link.icon}
                </span>
                <div className="min-w-0 flex-1 break-words">
                  <span className="block font-semibold text-sm text-white">{link.name}</span>
                  <span className="block text-xs text-gray-400 group-hover:text-white">
                    {link.button}
                  </span>
                </div>
                <span aria-hidden="true" className="shrink-0 text-gray-400 group-hover:text-white">
                  ↗
                </span>
              </GlassCard>
            </a>
          ))}
        </div>
      </div>
    </section>
  );
}
