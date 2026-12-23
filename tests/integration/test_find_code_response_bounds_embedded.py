"""#1855 on the embedded engines: the serialized find_code response stays bounded.

A repository of 30 files, each holding one ~60-line function, is indexed for real. The response
of ``find_code`` is then taken through the real dispatcher (``MCPServer.handle_tool_call``) and
the text cap, because the defect only shows in the serialized text: 35 row objects and about
39k tokens for 20 distinct rows, and a cap preview that never reached ``ranked_results``.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = '''
import asyncio, json, os, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.server import MCPServer, _apply_response_token_limit
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.handlers import analysis_handlers
from codegraphcontext.utils.gcf_encoder import encode_response

repo = Path(sys.argv[1])
manager = get_database_manager(db_path=os.environ["CGC_RUNTIME_DB_PATH"])
try:
    async def run():
        jobs = JobManager()
        await GraphBuilder(manager, jobs, asyncio.get_running_loop()).build_graph_from_path_async(
            repo, job_id=jobs.create_job(str(repo), is_dependency=False))
        finder = CodeFinder(manager)
        server = MCPServer.__new__(MCPServer)
        server.disabled_tools, server._context_note_pending = set(), False
        server.find_code_tool = lambda **a: analysis_handlers.find_code(finder, **a)
        args = {"query": "handle_request", "repo_path": str(repo)}
        default = await server.handle_tool_call("find_code", args)
        # Thirty functions (and possibly synthetic module rows) match.
        raised = await server.handle_tool_call("find_code", {**args, "result_limit": 27})
        assert default["truncated"] and raised["truncated"]
        assert len(raised["results"]["ranked_results"]) == 27
        assert default["results"]["ranked_results"] == raised["results"]["ranked_results"][:15]
        return default, raised
    response, raised = asyncio.run(run())
    text = encode_response(response)
    results = response["results"]
    rows = [row for value in results.values() if isinstance(value, list) for row in value if isinstance(row, dict)]
    os.environ["MAX_TOOL_RESPONSE_TOKENS"] = "5000"
    capped = json.loads(_apply_response_token_limit("find_code", text))
    print("RESULT " + json.dumps({
        "first_key": next(iter(results)),
        "ranked": len(results["ranked_results"]),
        "bodies": sum(1 for row in rows if row.get("source")),
        "chars": len(text),
        "raised_chars": len(encode_response(raised)),
        "capped": capped.get("truncated", False),
        "answer_in_preview": '"ranked_results"' in capped.get("preview", ""),
    }))
finally:
    manager.close_driver()
'''


def _index_and_query(tmp_path: Path, backend: str) -> dict:
    repo = (tmp_path / "repo").resolve()
    for i in range(30):
        body = "\n".join(
            f"    value_{i}_{n} = payload.get('field_{n}', {n})  # normalise field {n} for request {i}"
            for n in range(55))
        path = repo / "pkg" / f"mod_{i}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"def handle_request_{i}(payload):\n{body}\n    return payload\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(CGC_RUNTIME_DB_TYPE=backend, CGC_RUNTIME_DB_PATH=str(tmp_path / "graph.db"),
               TOOL_RESULT_LIMITS="{}", SCIP_INDEXER="false", ENABLE_INHERIT_RESOLVE="false", ENABLE_VECTOR_RESOLVE="false")
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    result = subprocess.run([sys.executable, "-c", _SCRIPT, str(repo)], env=env,
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("RESULT "))
    return json.loads(line[len("RESULT "):])


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")])
def test_find_code_response_is_bounded_and_the_answer_survives_the_text_cap(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")
    got = _index_and_query(tmp_path, backend)
    assert got["first_key"] == "ranked_results" and got["ranked"] == 15
    # 20 distinct matches: each source body is sent once, not 35 times (155 KB, ~39k tokens before)
    assert got["bodies"] == 20
    assert got["chars"] < 100_000  # under the 25k-token MCP output limit cited in #1855
    assert got["chars"] < got["raised_chars"] < 160_000
    assert got["capped"] and got["answer_in_preview"]
