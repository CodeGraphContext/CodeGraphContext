"""Capture four real CGC stdio MCP responses, optionally compare after restart."""

import argparse
import asyncio
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def payloads(log):
    """Ignore elapsed times and transport metadata when comparing responses."""
    return [
        {
            "tool": call["tool"],
            "arguments": call["arguments"],
            "content": call["response"]["content"],
            "isError": call["response"].get("is_error", call["response"].get("isError", False)),
        }
        for call in log["calls"]
    ]


async def capture(args):
    source, store, output = (
        args.source_root.resolve(), args.db_path.resolve(), args.output.resolve()
    )
    if not store.is_dir():
        raise SystemExit("--db-path must be an existing Relate graph directory")
    if output.exists():
        raise SystemExit("Choose a new --output file; existing evidence is preserved")
    output.parent.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "CGC_RUNTIME_DB_TYPE": "relate", "CGC_RUNTIME_DB_PATH": str(store),
        "SCIP_INDEXER": "false", "ENABLE_VECTOR_RESOLVE": "false",
        "PYTHONUTF8": "1", "NO_COLOR": "1",
    }
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "codegraphcontext", "--database", "relate", "--db-path", str(store), "mcp", "start"],
        env=env,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    log = {
        "recorded_at": datetime.now(timezone.utc).isoformat(), "transport": "stdio",
        "cgc_version": version("codegraphcontext"), "relate_version": version("relate-db"),
        "source_commit": commit, "calls": [],
        "capture_kind": "Actual MCP requests and responses; not a separately invoked LLM session.",
    }
    with output.with_suffix(".stderr.log").open("x", encoding="utf-8") as errors:
        async with stdio_client(parameters, errlog=errors) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=45) as session:
                log["initialization"] = (await session.initialize()).model_dump(mode="json")
                calls = [
                    ("execute_cypher_query", {"cypher_query": "MATCH (n) RETURN count(n) AS nodes"}),
                    ("execute_cypher_query", {"cypher_query": "MATCH ()-[r]->() RETURN count(r) AS relationships"}),
                    ("analyze_code_relationships", {"query_type": "find_callers", "target": "default_database", "context": str(source / "core/backend_defaults.py"), "repo_path": str(source)}),
                    ("analyze_code_relationships", {"query_type": "call_chain", "target": "index->default_database", "context": "5", "repo_path": str(source)}),
                ]
                for name, arguments in calls:
                    started = time.perf_counter()
                    response = await session.call_tool(name, arguments)
                    if getattr(response, "is_error", getattr(response, "isError", False)):
                        raise RuntimeError(response)
                    decoded = [json.loads(c.text) for c in response.content if c.type == "text"]
                    if not decoded or any(d.get("success") is False for d in decoded):
                        raise RuntimeError(decoded)
                    log["calls"].append({
                        "tool": name, "arguments": arguments,
                        "seconds": round(time.perf_counter() - started, 4),
                        "response": response.model_dump(mode="json"),
                    })
    if args.compare:
        previous = json.loads(args.compare.read_text(encoding="utf-8"))
        if payloads(previous) != payloads(log):
            output.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
            raise SystemExit("MCP responses differ; inspect the two JSON files")
        log["matches_previous_after_restart"] = True
    output.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(f"Captured {len(log['calls'])} actual MCP tool responses: {output}")
    if args.compare:
        print("All four responses match after restarting the MCP server.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    asyncio.run(capture(parser.parse_args()))
