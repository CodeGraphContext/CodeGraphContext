# CodeGraphContext + Relate: connected code context you can check

What code deserves review when a shared function changes? This demonstration
uses CGC's own source to follow callers and call chains through a persistent,
embedded Relate graph, then opens the returned source location.

<video controls preload="metadata" playsinline style="width:100%;max-width:1100px" poster="https://raw.githubusercontent.com/CodeGraphContext/CodeGraphContext/main/examples/relate_hackathon/assets/poster.png">
  <source src="https://raw.githubusercontent.com/CodeGraphContext/CodeGraphContext/main/examples/relate_hackathon/assets/demo.mp4" type="video/mp4">
  <track kind="captions" src="https://raw.githubusercontent.com/CodeGraphContext/CodeGraphContext/main/examples/relate_hackathon/assets/captions.vtt" srclang="en" label="English">
  Your browser does not support the video element. Use the MP4 download below.
</video>

**1 minute 58 seconds · 1080p · actual screen recordings with narration and captions.**
[Six-slide presentation (PDF)](https://raw.githubusercontent.com/CodeGraphContext/CodeGraphContext/main/examples/relate_hackathon/assets/presentation.pdf).
[Download the video](https://raw.githubusercontent.com/CodeGraphContext/CodeGraphContext/main/examples/relate_hackathon/assets/demo.mp4)
or [read the submission and judge guide](https://github.com/CodeGraphContext/CodeGraphContext/tree/main/examples/relate_hackathon).

[Open the interactive HTML graph](https://codegraphcontext.github.io/assets/demos/relate-graph.html).
It also works offline after downloading the standalone HTML.

## What the demonstration verifies

| Evidence | Recorded result |
| --- | --- |
| Source | 155 CGC production Python files at `5b60067` |
| Relate graph | 16,523 nodes and 27,446 relationships; no failed files |
| Direct-caller request | 11 call sites across 8 scopes in 4 files |
| Source comparison | All 11 sites match an independent AST scan for this query |
| Connected path | `index → _load_credentials → get_database_manager → default_database` |
| Persistence | Four actual MCP tool responses agree after a full server restart |

The film follows normal CLI indexing, automatic Relate selection on Python 3.11,
browser pan/zoom and source inspection, actual MCP Inspector requests, and an
interactive HTML export. It returns 11 caller rows and six call chains within
depth three. The MCP client is the official Inspector, and no separate LLM
conversation is depicted. Raw transcripts, a native Relate directory and
reproduction scripts are included in the
[evidence package](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/examples/relate_hackathon/evidence/relate-proof.zip).

## Try the small, key-free example

From a current repository checkout, using Python 3.10 or later:

```bash
python -m pip install 'codegraphcontext[relate]==0.6.15' 'relate-db==1.5.0'
python examples/relate_impact/demo.py --output ./relate-small-proof
```

It checks `handle_order → checkout → calculate_total → apply_discount`, closes
and reopens Relate, and verifies persistence. Choose a new output directory;
the native store is at `relate-small-proof/graph/`.

For exact source pinning and the real-repository MCP restart check, use the
[full judge quick start](https://github.com/CodeGraphContext/CodeGraphContext/tree/main/examples/relate_hackathon).
First parser use may download a grammar; see
[offline guidance](../reference/mcp-operating-notes.md#first-use-grammars-and-offline-work).

## Why Relate directory storage?

CGC extracts files and symbols as nodes, with calls and other relationships as
edges. Relate keeps that graph in the local process and persists it across
sessions. Directory mode supports a writer and separate read-only snapshots,
which suits the normal CLI and MCP workflow. Graph and indexes must fit in memory;
snapshots reflect their opening time. See [Relate backend details](relate.md).

## Scope and attribution

The December 2026 Relate contribution extends pre-existing CGC extraction,
CLI and MCP capabilities. The demonstration uses published CGC 0.6.15 and
Relate 1.5.0. The revised live recording uses Linux/Python 3.11.18 to show automatic
backend selection. The original restart-equality proof uses Python 3.12.16.
Static graph paths guide review; they do not
prove runtime reachability. The AST check is limited to the demonstrated direct
call sites, not overall graph accuracy. No general database speed or agent
productivity improvement is claimed.

Codex assisted development and production. The presentation uses real product
screens, the official CGC logo and editable components. Narration uses Kokoro's
neutral preset. The indexing excerpt is marked 2x, and some shots are slowed or
held for readability. Codex CLI could not initialize a separate assistant session
because its runtime directory was read-only, so the recorded MCP client is
Inspector. No paid LLM key is needed for reproduction.
Full contribution and tooling disclosures are in the
[submission description](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/examples/relate_hackathon/submission.md).
