"""Importer lookup reaches the file a relative JS/TS specifier names (#1845)."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

FILES = {
    "src/pages/DashboardPage.tsx": "export function DashboardPage() { return null; }\n",
    "src/admin/DashboardPage.ts": "export function DashboardPage() { return 1; }\n",
    "src/widgets/index.ts": "export const widget = 1;\n",
    "src/app.ts": "import { DashboardPage } from './pages/DashboardPage';\n",
    "src/esm.ts": "import { DashboardPage } from './pages/DashboardPage.js';\n",
    "src/lazy.ts": "export function load() { return import('./pages/DashboardPage'); }\n",
    "src/barrel.ts": "export { DashboardPage } from './pages/DashboardPage';\n",
    # Imports both namesakes: only the line that reaches the target may match.
    "src/both.ts": (
        "import { DashboardPage as A } from './admin/DashboardPage';\n"
        "import { DashboardPage as B } from './pages/DashboardPage';\n"
        "import React from 'react';\n"
    ),
    "src/missing.ts": "import { DashboardPage } from './gone/DashboardPage';\n",
    "src/uses_widgets.ts": "import { widget } from './widgets';\n",
    "src/widgets/inner.ts": "import { widget } from '.';\n",
}

PAGES = [["app.ts", 1], ["barrel.ts", 1], ["both.ts", 2], ["esm.ts", 1], ["lazy.ts", 1]]
EXPECTED = {
    "DashboardPage": sorted(PAGES + [["both.ts", 1]]),
    "pages/DashboardPage": PAGES,
    "src/pages/DashboardPage.tsx": PAGES,
    "src/admin/DashboardPage.ts": [["both.ts", 1]],
    "widgets": [["inner.ts", 1], ["uses_widgets.ts", 1]],
    "src/widgets/index.ts": [["inner.ts", 1], ["uses_widgets.ts", 1]],
    # Already worked: a package, and a specifier exactly as written.
    "react": [["both.ts", 3]],
    "./pages/DashboardPage": [["app.ts", 1], ["barrel.ts", 1], ["both.ts", 2], ["lazy.ts", 1]],
    # A partial file name is not a module.
    "Dashboard": [],
    "index": [],
}

SCRIPT = """
import asyncio, json, os, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder
m = get_database_manager(db_path=os.environ['CGC_RUNTIME_DB_PATH'])
try:
    async def index():
        jobs = JobManager()
        builder = GraphBuilder(m, jobs, asyncio.get_running_loop())
        await builder.build_graph_from_path_async(Path(sys.argv[1]), job_id=jobs.create_job(sys.argv[1], is_dependency=False))
    asyncio.run(index())
    finder, out = CodeFinder(m), {}
    for target in json.loads(sys.argv[2]):
        for scope in (None, sys.argv[1]):
            deps = finder.find_module_dependencies(target, repo_path=scope)
            files = finder.analyze_code_relationships('find_importers', target, repo_path=scope)['results']
            limited = finder.analyze_code_relationships('find_importers', target, repo_path=scope, result_limit=1)
            out[f'{target}|{bool(scope)}'] = {
                'limited': len(limited['results']),
                'limited_total': limited.get('results_total'),
                'limited_truncated': limited['truncated'],
                'limited_lower_bound': limited.get('results_total_is_lower_bound', False),
                'deps': sorted([Path(r['importer_file_path']).name, r['import_line_number']] for r in deps['importers']),
                'alongside': sorted({r['imported_module'] for r in deps['imports']}),
                'files': sorted(r['file_name'] for r in files),
                'specifiers': sorted({i['imported_module'] for r in files for i in r['imports']}),
            }
    print('RESULT ' + json.dumps(out))
finally:
    m.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug"), ("relate", "relate")])
def test_importers_of_a_local_js_file(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    repo = (tmp_path / "repo").resolve()
    for rel, source in FILES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf8")
    env = dict(
        os.environ,
        CGC_RUNTIME_DB_TYPE=backend,
        CGC_RUNTIME_DB_PATH=str(tmp_path / "graph.db"),
        SCIP_INDEXER="false",
        PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
    )
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(repo), json.dumps(list(EXPECTED))],
        env=env, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    answers = json.loads(next(x[7:] for x in result.stdout.splitlines() if x.startswith("RESULT ")))

    for target, expected in EXPECTED.items():
        for scoped in (False, True):
            answer = answers[f"{target}|{scoped}"]
            assert answer["deps"] == expected, (target, scoped)
            assert answer["files"] == sorted({name for name, _ in expected}), (target, scoped)
            total = len({name for name, _ in expected})
            assert answer["limited"] == min(1, total), (target, scoped)
            assert answer["limited_truncated"] == (total > 1), (target, scoped)
            assert answer["limited_total"] == (total if total > 1 else None), (target, scoped)
            assert answer["limited_lower_bound"] is False, (target, scoped)
    # `both.ts` reaches this target through one of its two namesake specifiers.
    admin = answers["src/admin/DashboardPage.ts|False"]
    assert admin["specifiers"] == ["./admin/DashboardPage"]
    assert admin["alongside"] == ["./pages/DashboardPage", "react"]
