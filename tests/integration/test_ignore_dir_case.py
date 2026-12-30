"""Graph queries must ignore the same directory segments as file discovery."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = r"""
import sys
from codegraphcontext.core import get_database_manager, ladybugdb_unavailable_reason
from codegraphcontext.utils.path_ignore import cypher_path_not_under_ignore_dirs

backend, db_path = sys.argv[1:]
if backend == 'ladybugdb':
    if reason := ladybugdb_unavailable_reason():
        print('UNAVAILABLE:', reason)
        sys.exit(77)
paths = [
    '/repo/VENDOR/file.py',
    r'C:\repo\vendor\file.py',
    '/repo/src/BUILD/output.py',
    '/repo/vendor_tools/file.py',
    '/repo/src/vendor.py',
]
fragment = cypher_path_not_under_ignore_dirs('p')
manager = get_database_manager(db_path=db_path)
try:
    assert manager.get_backend_type() == backend
    with manager.get_driver().session() as session:
        rows = session.run(f'UNWIND $paths AS p WITH p WHERE true {fragment} RETURN p AS path', paths=paths).data()
    assert sorted(row['path'] for row in rows) == sorted(paths[3:]), rows
finally:
    manager.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend,driver", [
    ("kuzudb", "kuzu"),
    ("ladybugdb", "ladybug"),
    ("relate", "relate"),
])
def test_ignore_dirs_matches_mixed_case_segments(tmp_path, backend, driver):
    if importlib.util.find_spec(driver) is None:
        pytest.skip(f"{driver} is not installed")
    env = dict(os.environ, IGNORE_DIRS="Vendor, Build", CGC_RUNTIME_DB_TYPE=backend,
               CGC_EMBEDDED_BUFFER_POOL_MB="64",
               PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    result = subprocess.run([sys.executable, "-c", SCRIPT, backend, str(tmp_path / "graph")],
                            env=env, capture_output=True, text=True, timeout=120)
    if result.returncode == 77 and "UNAVAILABLE:" in result.stdout:
        pytest.skip(result.stdout.strip())
    assert result.returncode == 0, result.stdout + result.stderr
