# CodeGraphContext + Relate: connected code context you can check

**What code deserves review when a shared function changes?** This demonstration
uses CGC's own source to follow callers and multi-hop call chains through a
persistent, local Relate graph. The same graph serves normal CGC CLI and MCP tools.

- [Watch the 1:58 narrated demonstration](https://codegraphcontext.github.io/guides/relate-hackathon/)
- [Download the MP4](assets/demo.mp4), [captions](assets/captions.srt), or [native graph and raw evidence](evidence/relate-proof.zip)
- [Six-slide presentation](assets/presentation.pdf)
- [Open the interactive HTML graph](https://codegraphcontext.github.io/assets/demos/relate-graph.html) or [download an offline copy](assets/interactive-graph.html)
- [Submission description and contribution scope](submission.md)
- [Relate backend documentation](../../docs/docs/guides/relate.md)

## Run the small example

No model API key, Docker container, or database service is needed. Use Python
3.10 or later. The revised screen recording uses Linux, Python 3.11.18,
published CGC 0.6.15, and Relate 1.5.0. The original restart-equality proof
uses Python 3.12.16. Both index the same pinned source and produce the same counts.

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

## Follow the live CLI, browser and MCP workflow

The revised film records working applications rather than a slide playback.
On Python 3.11, with no saved backend override, these normal commands select Relate:

```bash
cgc --db-path ./graph-live index ../cgc-relate-source-5b60067/src/codegraphcontext
cgc --db-path ./graph-live stats
cgc --db-path ./graph-live analyze callers default_database
cgc --db-path ./graph-live visualize --port 8734
```

Use **Flowchart** in the browser, pan or zoom, filter the file tree for
`backend_defaults`, and open the file's **Code** tab. If the pinned source is
outside the viewer's working directory, set `CGC_ALLOWED_ROOTS` to that exact
absolute source directory before starting the viewer. The focused query in
[focused-view.cypher](assets/focused-view.cypher) limits the picture to the
default policy and relevant caller relationships.

For the same MCP client shown in the film:

```bash
npx @modelcontextprotocol/inspector@2.18.0 --web --config examples/relate_hackathon/mcp-demo.json --server CodeGraphContext
```

The configuration starts `cgc --db-path ./graph-live mcp start` and sets no
database override. Ensure the Inspector's working directory contains that graph
and its environment resolves the intended Python 3.11 CGC installation. Stop the
visualizer first so the MCP server can own the directory's writer connection.
In **Tools**, execute `analyze_code_relationships` with:

| Field | Direct callers | Call chains |
| --- | --- | --- |
| `query_type` | `find_callers` | `call_chain` |
| `target` | `default_database` | `index->default_database` |
| `context` | Absolute path to `core/backend_defaults.py` | `3` |
| `repo_path` | Absolute path to indexed `src/codegraphcontext` | Same source directory |

The recording returns 11 caller rows and six chains within depth three.
The [actual caller response](evidence/live-mcp-callers.json),
[chain response](evidence/live-mcp-chain.json), and
[fresh source check](evidence/live-demo-validation.json) accompany the film.
The direct-call check again matches all 11 source call sites. The client is the
official MCP Inspector. A separately invoked Codex session could not initialize
in this environment because its runtime directory was read-only, so the film
shows no LLM conversation or generated assistant answer.

**Export → Interactive HTML** creates CGC's native graph export. The supplied
standalone HTML preserves its data and renderer, with D3 inlined for offline use.
It opens without a running CGC server and supports pan, zoom and node expansion.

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
Relate, Playwright, MCP Inspector, Pillow and FFmpeg. The revised presentation
uses the official CGC logo, real product screens and editable components.
Narration uses the neutral Kokoro `af_heart` voice. No person's voice was cloned.
The film edits actual screen recordings, marks the indexing excerpt at 2x, and
slows or holds some shots for readability. Raw responses are supplied.
Kokoro model provenance is in `evidence/production-credits.json`. No paid LLM is
needed to reproduce these checks. Connecting a separate coding agent is optional
and uses that client's provider/model/key configuration.

Public ecosystem evidence is CGC-wide: the dated 10 December 2026 snapshot had
4,481 stars and 871 forks. Independent integrations include
[pi-codegraphcontext](https://github.com/raphaelbahat/pi-codegraphcontext) and
[kfsm's MCP configuration](https://github.com/infosmid-org/kfsm/blob/main/.mcp.json).
These are not Relate-specific user counts or enterprise endorsements.
