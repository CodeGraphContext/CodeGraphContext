"""Legacy markup records must not displace code in paged searches (#1857)."""

import os

import pytest

from codegraphcontext.tools.code_finder import CodeFinder


@pytest.fixture
def finder(tmp_path, monkeypatch):
    if os.getenv("CGC_TEST_EMBEDDED_BACKEND") == "ladybugdb":
        from codegraphcontext.core.database_ladybug import LadybugDBManager as Manager
    else:
        from codegraphcontext.core.database_kuzu import KuzuDBManager as Manager
    pytest.importorskip(Manager.BACKEND_SPEC.python_module)
    monkeypatch.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "512")
    manager = Manager(str(tmp_path / "db"))
    try:
        with manager.get_driver().session() as session:
            for label, path, name in [
                ("Function", "a.CSS", "navbar"), ("Class", "a.html", "navbar"),
                ("Variable", "a.HTM", "navbar"), ("Variable", "a.css", "--brand"),
                ("Function", "z.py", "navbar"), ("Class", "z.py", "navbar"),
                ("Variable", "z.py", "navbar"),
            ]:
                session.run(
                    f"CREATE (n:{label} {{uid: $uid, name: $name, path: $path, line_number: 1}})",
                    uid=label + path, name=name, path=(tmp_path / path).as_posix(),
                )
        yield CodeFinder(manager)
    finally:
        manager.close_driver()


@pytest.mark.parametrize("fuzzy", [False, True])
def test_markup_does_not_consume_the_only_result(finder, tmp_path, fuzzy):
    results = finder.find_related_code("navbar", fuzzy, 1, repo_path=str(tmp_path), source_limit=1)
    for key in ("functions_by_name", "classes_by_name", "variables_by_name", "content_matches"):
        assert [row["path"] for row in results[key]] == [(tmp_path / "z.py").as_posix()]
    assert finder.find_by_variable_name("brand")[0]["name"] == "--brand"


def test_full_text_queries_filter_before_limit(finder):
    # Inspect the Neo4j query without requiring a remote instance.
    finder._lacks_native_fulltext = False
    query = finder.format_query("Function", True)
    assert query.index("ENDS WITH '.css'") < query.index("LIMIT $limit")
