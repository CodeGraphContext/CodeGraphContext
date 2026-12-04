"""Integration tests for find_dead_code(exclude_decorated_with=...) on embedded DBs."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")])
def test_find_dead_code_exclude_decorated_with_embedded(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")

    env = os.environ.copy()
    env.update(
        CGC_RUNTIME_DB_TYPE=backend,
        CGC_RUNTIME_DB_PATH=str(tmp_path / "db"),
        PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
    )
    script = """
import os
from codegraphcontext.core import get_database_manager
from codegraphcontext.tools.code_finder import CodeFinder

manager = get_database_manager(db_path=os.environ["CGC_RUNTIME_DB_PATH"])
try:
    with manager.get_driver().session() as session:
        rows = [
            ("/repo/a.py#plain", "plain", "/repo/a.py", 1, [""]),
            ("/repo/a.py#routed", "routed", "/repo/a.py", 2, ["@app.route"]),
            ("/repo/a.py#quoted", "quoted", "/repo/a.py", 3, ["@app.get('x')"]),
            ("/repo/a.py#slashed", "slashed", "/repo/a.py", 4, [r"@tag('x\\y')"]),
            ("/repo/a.py#test_quoted", "test_quoted", "/repo/a.py", 5, ["@app.get('x')"]),
        ]
        for uid, name, path, line_no, decorators in rows:
            session.run(
                "CREATE (:Function {uid:$uid, name:$name, path:$path, line_number:$line_no, is_dependency:false, decorators:$decorators})",
                uid=uid,
                name=name,
                path=path,
                line_no=line_no,
                decorators=decorators,
            )

    finder = CodeFinder(manager)

    res_route = finder.find_dead_code(exclude_decorated_with=["route"])
    assert sorted(r["function_name"] for r in res_route["potentially_unused_functions"]) == [
        "plain",
        "quoted",
        "slashed",
    ]

    res_quote = finder.find_dead_code(exclude_decorated_with=["app.get('x')"], include_low_confidence=True)
    assert sorted(r["function_name"] for r in res_quote["potentially_unused_functions"]) == [
        "plain",
        "routed",
        "slashed",
    ]

    res_slash = finder.find_dead_code(exclude_decorated_with=[r"x\\y"])
    assert sorted(r["function_name"] for r in res_slash["potentially_unused_functions"]) == [
        "plain",
        "quoted",
        "routed",
    ]
finally:
    manager.close_driver()
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
