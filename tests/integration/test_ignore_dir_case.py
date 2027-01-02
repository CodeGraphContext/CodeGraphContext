"""Graph queries must ignore the same directory segments as file discovery."""

import pytest

from codegraphcontext.core import ladybugdb_unavailable_reason
from codegraphcontext.utils.path_ignore import cypher_path_not_under_ignore_dirs


def test_ignore_dirs_matches_mixed_case_segments(monkeypatch):
    if reason := ladybugdb_unavailable_reason():
        pytest.skip(reason)
    import ladybug

    monkeypatch.setenv("IGNORE_DIRS", "Vendor, Build")
    paths = [
        "/repo/VENDOR/file.py",
        r"C:\repo\vendor\file.py",
        "/repo/src/BUILD/output.py",
        "/repo/vendor_tools/file.py",
        "/repo/src/vendor.py",
    ]
    fragment = cypher_path_not_under_ignore_dirs("p")
    db = ladybug.Database(":memory:", buffer_pool_size=64 * 1024**2)
    conn = ladybug.Connection(db)
    try:
        rows = conn.execute(
            f"UNWIND $paths AS p WITH p WHERE true {fragment} RETURN p",
            {"paths": paths},
        )
        assert sorted(row[0] for row in rows) == sorted(paths[3:])
    finally:
        conn.close()
        db.close()
