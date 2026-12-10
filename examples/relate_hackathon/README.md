# CodeGraphContext + Relate: connected code context you can check

**What code deserves review when a shared function changes?** This demonstration
uses CGC's own source to follow callers and multi-hop call chains through a
persistent, local Relate graph. The same graph serves normal CGC CLI and MCP tools.

- [Watch the 1:55 narrated demonstration](https://codegraphcontext.github.io/guides/relate-hackathon/)
- [Download the MP4](assets/demo.mp4), [captions](assets/captions.srt), or [native graph and raw evidence](evidence/relate-proof.zip)
- [Six-slide presentation](assets/presentation.pdf)
- [Submission description and contribution scope](submission.md)
- [Relate backend documentation](../../docs/docs/guides/relate.md)

## Run the small example

No model API key, Docker container, or database service is needed. Use Python
3.10 or later. The recorded environment was Linux, Python 3.12.16, published
CGC 0.6.15, and Relate 1.5.0.

```bash
git clone https://github.com/CodeGraphContext/CodeGraphContext.git
cd CodeGraphContext
python -m venv .venv
```

Activate with `source .venv/bin/activate` on Linux/macOS, or
`.venv\Scripts\Activate.ps1` in Windows PowerShell. Then:

```bash
python -m pip install 'codegraphcontext[relate]==0.6.15' 'relate-db==1.5.0'
python examples/relate_impact/demo.py --output ./relate-small-proof
```

Choose a new output directory. On first use the parser may download a grammar;
see [offline grammar guidance](../../docs/docs/reference/mcp-operating-notes.md#first-use-grammars-and-offline-work).
The small example checks `handle_order → checkout → calculate_total → apply_discount`,
then closes and reopens the graph and verifies the same path. Its output is
`relate-small-proof/results.json`; its native store is `relate-small-proof/graph/`.

## Reproduce the real-repository demonstration

Keep this checkout for the scripts, and create a separate source worktree at the
exact recorded commit. The verification script disables optional SCIP and vector
resolution so the pipeline matches the recording.

```bash
git worktree add --detach ../cgc-relate-source-5b60067 5b60067366cc0e398e8ca0eaac65b5f927fcbff5
python examples/relate_hackathon/verify.py --repo ../cgc-relate-source-5b60067/src/codegraphcontext --output ./relate-real-proof
python examples/relate_hackathon/capture_mcp.py --db-path ./relate-real-proof/graph --source-root ../cgc-relate-source-5b60067/src/codegraphcontext --output ./mcp-first.json
python examples/relate_hackathon/capture_mcp.py --db-path ./relate-real-proof/graph --source-root ../cgc-relate-source-5b60067/src/codegraphcontext --output ./mcp-reopened.json --compare ./mcp-first.json
```

Both capture commands open and close a real CGC stdio MCP server. The second
checks semantic equality of all four tool responses after a process restart.
It is an MCP transport demonstration, not a separately invoked LLM benchmark.
The indexer may create `.cgcignore` in the source worktree.

| Check | Recorded result |
| --- | --- |
| Production Python files | 155 |
| Failed files | 0 |
| Nodes / relationships | 16,523 / 27,446 |
| Direct `default_database` call sites | 11, across 8 scopes in 4 files |
| Independent AST comparison | 11 expected, 11 observed; no missing or extra sites |
| Example connected path | `index → _load_credentials → get_database_manager → default_database` |
| Restart check | Same four MCP responses after reopening |

The AST comparison covers direct calls named `default_database` in this pinned
source tree. It does not establish overall graph accuracy, runtime reachability,
or complete indirect-call coverage. Graph paths are static review candidates.
The recorded indexing phase was 20.341 seconds in one warm-parser run; it is not
a cold-install measurement or a comparison between database engines.

## Inspect the supplied native Relate graph

Extract `evidence/relate-proof.zip` into a new folder. It contains the actual
`graph/` directory, the recorded `results.json`, and two unmodified MCP transcripts.
The graph includes the original source-path strings. Counts can be queried
without those source files; regenerate the graph above to obtain local editor paths.

```bash
python -m zipfile -e examples/relate_hackathon/evidence/relate-proof.zip ./relate-recorded-proof
cgc --database relate --db-path ./relate-recorded-proof/graph query 'MATCH (n) RETURN count(n) AS nodes'
cgc --database relate --db-path ./relate-recorded-proof/graph query 'MATCH ()-[r]->() RETURN count(r) AS relationships'
```

Use separate copies if multiple processes need to write the store. Relate
directory mode supports one writer and separate read-only snapshots. The graph
and indexes must fit in memory; a read-only snapshot reflects its opening time.
CGC uses a directory, rather than a single in-memory graph, to retain context
across processes and support snapshots. Explicit `--db-path` keeps the judge's
store easy to inspect. Ordinary CGC contexts use their own backend directory;
see the [context guide](../../docs/docs/guides/contexts.md).

## Why connected context and Relate?

Files and symbols are graph nodes; calls and other extracted relationships are
edges. A direct-caller query finds the immediate review surface. A bounded
call-chain query connects an entry point to a shared policy and returns locations
that a developer can open. Relate provides embedded Cypher and persistence for
this workflow without a separate database service.

Relate is integrated with CGC's normal manager, tools, contexts, watching and
portable bundles. A standard install defaults to Relate on Windows and Python
3.10/3.11; Linux/macOS with Python 3.12+ use usable FalkorDB Lite. Existing saved
backend choices remain authoritative. Relate does not need to be the fastest
engine on every workload to make local connected context useful.

## Contribution, tools and attribution

CGC is a pre-existing MIT open-source project. The December 2026 Relate backend,
integration, default policy and this submission package are the contribution
being presented; earlier CGC extraction and MCP capabilities are reused.
[Integration PR #1966](https://github.com/CodeGraphContext/CodeGraphContext/pull/1966)
and [default-policy PR #1972](https://github.com/CodeGraphContext/CodeGraphContext/pull/1972)
provide the change history.

Development and production used Codex, Python, Tree-sitter, the CGC MCP SDK,
Relate, Pillow and FFmpeg. The cover illustration is AI-generated; narration
uses the neutral Kokoro `af_heart` voice. No person's voice was cloned. Video
editing shortens paths and displays captured responses; raw evidence is supplied.
Kokoro model provenance is in `evidence/production-credits.json`. No paid LLM is
needed to reproduce these checks. Connecting a separate coding agent is optional
and uses that client's provider/model/key configuration.

Public ecosystem evidence is CGC-wide: the dated 10 December 2026 snapshot had
4,481 stars and 871 forks. Independent integrations include
[pi-codegraphcontext](https://github.com/raphaelbahat/pi-codegraphcontext) and
[kfsm's MCP configuration](https://github.com/infosmid-org/kfsm/blob/main/.mcp.json).
These are not Relate-specific user counts or enterprise endorsements.
