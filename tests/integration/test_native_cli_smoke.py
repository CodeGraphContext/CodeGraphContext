"""Real CLI index/search/reopen checks without suppressed command failures."""

import importlib.util
import os
import subprocess
import sys

import pytest


BOOTSTRAP = """
import os, pathlib, sys
from unittest.mock import patch
with patch.object(pathlib.Path, 'home', return_value=pathlib.Path(os.environ['CGC_SMOKE_CONFIG'])):
    from codegraphcontext.core import get_database_manager
    from codegraphcontext.cli.main import app
    manager = get_database_manager(db_path=os.environ['CGC_RUNTIME_DB_PATH'])
    try:
        manager.get_driver()
        requested = os.environ.get('CGC_SMOKE_BACKEND')
        if requested != 'default':
            assert manager.get_backend_type() == requested, 'backend silently substituted'
        print('SMOKE_BACKEND=' + manager.get_backend_type(), flush=True)
        # Relate managers are independent owners, unlike the Kuzu singleton.
        # Release the probe writer before the CLI opens its own connection.
        manager.close_driver()
        sys.argv = ['cgc'] + sys.argv[1:]
        app()
    finally:
        if manager.get_backend_type() == 'falkordb':
            manager.close_driver(teardown=True)
        else:
            manager.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [
    ("default", None), ("ladybugdb", "ladybug"), ("relate", "relate"),
])
def test_cli_indexes_searches_and_reopens_native_database(tmp_path, backend, module):
    if module and importlib.util.find_spec(module) is None:
        if os.getenv("CGC_REQUIRE_NATIVE_SMOKE") == "1":
            pytest.fail(f"required backend {module} is missing")
        pytest.skip(f"{module} is not installed")
    repo = tmp_path / "Mixed Case Repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "def cgc_smoke_target():\n    return 'cgc_smoke_content'\n\n"
        "def cgc_smoke_caller():\n    return cgc_smoke_target()\n",
        encoding="utf-8",
    )
    config = tmp_path / "config"
    config.mkdir()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("CGC_", "NEO4J_", "FALKORDB_", "NORNIC_"))
           and key not in {"DEFAULT_DATABASE", "KUZUDB_PATH", "LADYBUGDB_PATH", "RELATE_PATH"}}
    env.update(
        CGC_SMOKE_CONFIG=str(config), CGC_SMOKE_BACKEND=backend,
        CGC_RUNTIME_DB_PATH=str(tmp_path / "store"),
        CGC_EMBEDDED_BUFFER_POOL_MB="256", SCIP_INDEXER="false",
        ENABLE_VECTOR_RESOLVE="false", ENABLE_AUTO_WATCH="false",
        PYTHONUTF8="1", NO_COLOR="1",
    )
    if backend != "default":
        env["CGC_RUNTIME_DB_TYPE"] = backend
    commands = [
        (["index", str(repo), "--no-progress"], "SMOKE_BACKEND="),
        (["find", "content", "cgc_smoke_content"], "cgc_smoke_target"),
        (["analyze", "callers", "cgc_smoke_target"], "cgc_smoke_caller"),
        (["query", "MATCH (f:Function {name: 'cgc_smoke_target'}) RETURN f.name AS name"],
         "cgc_smoke_target"),
    ]
    effective_backends = set()
    for args, expected in commands:
        result = subprocess.run(
            [sys.executable, "-c", BOOTSTRAP, *args], cwd=repo, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert expected in result.stdout, output
        effective_backends.update(line for line in result.stdout.splitlines() if line.startswith("SMOKE_BACKEND="))
    assert len(effective_backends) == 1, "backend changed between index and read"
