# CodeGraphContext + Relate

## Tagline

Give coding agents persistent, connected code context they can trace back to source.

## Inspiration

A shared function can influence code across a repository. Finding its definition
is only the beginning: a reviewer also needs to see callers, entry points and
the connections between them. Coding agents need this context in a form they can
query and a developer can check.

CodeGraphContext already extracts code relationships and exposes them through
CLI and MCP tools. The new Relate integration brings that workflow to an embedded,
persistent graph that runs inside the application without a separate database
service. We use the integration to inspect CGC itself: what code deserves review
when its shared database-default policy changes?

## What it does

CGC extracts files, functions, classes and their relationships into Relate. A
coding agent can ask for callers or bounded call chains and receive source
locations alongside the connections. The same persistent graph works through
normal CGC CLI and MCP tools, project contexts, watching and portable bundles.

In the recorded demonstration, the published package indexes 155 production
Python files from CGC's pinned source into 16,523 nodes and 27,446 relationships.
A real stdio MCP request finds 11 direct call sites of `default_database` across
8 caller scopes in 4 files. A second request follows
`index → _load_credentials → get_database_manager → default_database`.
The video opens the default policy's source beside the interactive graph.
It records the normal CLI, automatic Relate selection on Python 3.11, browser
pan/zoom and file filtering, actual MCP Inspector requests, and an HTML export.

An independent Python AST scan agrees on all 11 direct call sites for this
specific query. After stopping and restarting the MCP server against the same
Relate directory, all four recorded tool responses agree. Judges receive the
native graph, raw transcripts, pinned source revision and replay commands.

## How we built it

The Relate backend implements CGC's existing database interface and adapts its
Cypher execution and result handling to Relate. It uses a persistent directory
to retain project context across processes. One writer and separate read-only
snapshots match the local workflow; graph and indexes must fit in memory.

The integration participates in the normal backend selection policy. Relate is
the standard default on Windows and Python 3.10/3.11. Linux/macOS with Python
3.12+ continue to use usable FalkorDB Lite. Saved backend choices are preserved.

The original restart-equality proof uses Python 3.12.16, published `codegraphcontext==0.6.15`,
`relate-db==1.5.0`, Tree-sitter extraction, CGC's code-finder tools, and actual
MCP client/server requests. It does not require a paid LLM API key.
The revised screen recording repeats the workflow on Python 3.11.18 to show
automatic backend selection. A fresh AST scan again matches all 11 caller sites.

## Challenges we ran into

An embedded engine must fit the existing workflow beyond accepting a Cypher
query. We needed persistence, read snapshots, ordinary tool behavior, project
contexts and platform/Python defaults to agree. We also needed an honest demo:
static relationships are review candidates, so the evidence includes source
checks and a narrowly scoped AST comparison rather than claiming universal
accuracy or a measured reduction in agent mistakes.

## Accomplishments we're proud of

- Relate works through the existing CGC interface and normal user workflow.
- The demonstration uses a real production source tree and real MCP responses.
- The persisted graph is supplied, and restart equality is checked independently.
- Reproduction starts with a small, key-free example, then scales to the exact
  recorded source revision.
- The work extends an established open-source ecosystem. A dated 10 December
  snapshot showed 4,481 stars and 871 forks; independent Pi and kfsm integrations
  show CGC being connected to other agent workflows. These describe CGC overall,
  not Relate-specific adoption or enterprise endorsements.

## What we learned

Connected context is most convincing when a reviewer can move from a returned
path to the exact source line and rerun the query. Embedding the database removes
a service-setup step, while persistence makes the context reusable. Portability
and inspectable evidence matter alongside query capabilities.

## What's next

Broaden language-specific reference checks, improve ambiguous call and import
resolution, and evaluate more real code-review tasks with controlled baselines.
Benchmark database indexing and query workloads on pinned repositories and
hardware. The current demonstration establishes functionality and reproducibility;
it does not establish a universal performance lead or measured agent productivity.

## Built with

Relate, Python, CodeGraphContext, Tree-sitter, MCP, MCP Inspector, Cypher, Codex,
Playwright, Pillow, FFmpeg, D3 and Kokoro ONNX. CGC is MIT-licensed. See the repository
for dependencies and attribution.

## Existing project and contest contribution disclosure

CodeGraphContext predates this hackathon. This entry presents the December 2026
Relate backend and integration, platform/Python default policy, and new judge
demo and evidence package. Existing extraction, CLI and MCP functionality is
reused. The entry does not claim the whole repository was created during the
contest. The integration history is public in PRs #1966 and #1972.

## AI and tooling disclosure

Codex assisted research, development, validation, writing and production.
The revised deck uses the official CGC logo, actual product screenshots and
editable diagrams. Kokoro's neutral `af_heart` preset provides synthetic narration,
without cloning anyone's voice. The film edits actual CGC CLI, browser explorer
and official MCP Inspector recordings with FFmpeg. Indexing footage is marked
2x, and some shots are slowed or held for readability. Raw MCP responses are
included. Codex CLI could not initialize a separate assistant session because
its runtime directory was read-only in this environment. The film therefore
depicts MCP tool use through Inspector and no separate LLM session.
No paid model key is required for the judge proof.
Optional agent use follows the chosen MCP client's provider/model/key setup.

## Submission links

- Repository: https://github.com/CodeGraphContext/CodeGraphContext
- Judge guide and video: https://codegraphcontext.github.io/guides/relate-hackathon/
- Reproduction: https://github.com/CodeGraphContext/CodeGraphContext/tree/main/examples/relate_hackathon
- Integration: https://github.com/CodeGraphContext/CodeGraphContext/pull/1966
- Default policy: https://github.com/CodeGraphContext/CodeGraphContext/pull/1972

The project owner must verify personal/team information and any final platform
attestations before submitting. This document contains project facts and draft
entry text; it is not a completed Devpost submission.
