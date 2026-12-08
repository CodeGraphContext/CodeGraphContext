"""A second MCP process must explain native DB ownership and spare the owner."""

import importlib.util
import os
import subprocess
import sys
import time

import pytest


@pytest.mark.parametrize("backend,module,manager_name", [
    ("kuzudb", "kuzu", "KuzuDBManager"),
    ("ladybugdb", "ladybug", "LadybugDBManager"),
])
def test_second_mcp_start_reports_live_database_owner(tmp_path, backend, module, manager_name):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed on this interpreter")
    ready = tmp_path / "ready"
    database = tmp_path / "store"
    env = {**os.environ, "CGC_EMBEDDED_BUFFER_POOL_MB": "128"}
    owner_code = """
import importlib, pathlib, sys
manager = getattr(importlib.import_module(sys.argv[1]), sys.argv[2])(db_path=sys.argv[3])
driver = manager.get_driver()
try:
    pathlib.Path(sys.argv[4]).write_text('ready')
    sys.stdin.read()
    with driver.session() as session:
        assert session.run('RETURN 1 AS n').single()['n'] == 1
finally:
    manager.close_driver()
"""
    module_path = "database_kuzu" if backend == "kuzudb" else "database_ladybug"
    owner = subprocess.Popen(
        [sys.executable, "-c", owner_code, f"codegraphcontext.core.{module_path}",
         manager_name, str(database), str(ready)],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and owner.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "native database owner did not start"
        env.update(CGC_RUNTIME_DB_TYPE=backend, CGC_RUNTIME_DB_PATH=str(database))
        bootstrap = """
import pathlib, sys
from unittest.mock import patch
with patch.object(pathlib.Path, 'home', return_value=pathlib.Path(sys.argv[1])):
    from codegraphcontext.cli.main import app
    sys.argv = ['cgc', 'mcp', 'start']
    app()
"""
        result = subprocess.run(
            [sys.executable, "-c", bootstrap, str(tmp_path / "config")],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 1, output
        assert "already in use" in output and "gateway" in output, output
        assert "Traceback" not in output, output
        assert owner.poll() is None, "the contender stopped the database owner"
    finally:
        try:
            out, err = owner.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            owner.kill()
            out, err = owner.communicate(timeout=10)
        assert owner.returncode == 0, out + err
