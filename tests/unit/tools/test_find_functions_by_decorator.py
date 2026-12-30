"""Decorator lookup against a real KùzuDB, using decorators as the parsers store them."""

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.code_finder import CodeFinder

pytest.importorskip("kuzu")

DECORATORS = {
    "plain": ["@staticmethod"],
    "called": ['@app.route("/users")', "@log"],
    "called_elsewhere": ['@app.route("/orders")'],
    "similar": ["@log_decorator", "@staticmethods"],
    "quoted": ["@tag('it\\'s')"],
    "bare": ["route"],
    "placeholder": [""],
    "undecorated": [],
}


class _Adapter:
    def __init__(self, driver):
        self._driver = driver

    def get_driver(self, graph_name=None):
        return self._driver

    def get_backend_type(self) -> str:
        return "kuzudb"


def _reset_manager() -> None:
    if KuzuDBManager._instance is not None:
        KuzuDBManager._instance.close_driver()
    KuzuDBManager._instance = None
    KuzuDBManager._db = None
    KuzuDBManager._conn = None


@pytest.fixture(scope="module")
def finder(tmp_path_factory):
    root = tmp_path_factory.mktemp("decorators")
    _reset_manager()
    manager = KuzuDBManager(db_path=str(root / "db"))
    driver = manager.get_driver()
    with driver.session() as session:
        for line, (name, decorators) in enumerate(DECORATORS.items(), start=1):
            path = (root / ("b.py" if name == "called_elsewhere" else "a.py")).resolve().as_posix()
            session.run(
                "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: $l, "
                "decorators: $d, is_dependency: false})",
                u=name, n=name, p=path, l=line, d=decorators,
            )
    finder = CodeFinder(_Adapter(driver))
    finder.test_root = root
    yield finder
    _reset_manager()


def _names(rows):
    return {row["function_name"] for row in rows}


@pytest.mark.parametrize("term, expected", [
    ("staticmethod", {"plain"}),
    ("@staticmethod", {"plain"}),
    (" @staticmethod ", {"plain"}),
    ("app.route", {"called", "called_elsewhere"}),
    ("@app.route", {"called", "called_elsewhere"}),
    ('@app.route("/users")', {"called"}),
    ("log", {"called"}),
    ("route", {"bare"}),
    ("tag", {"quoted"}),
    ("@tag('it\\'s')", {"quoted"}),
    ("missing", set()),
    ("x' OR true OR d = '", set()),
])
def test_matches_the_decorator_name_or_its_full_text(finder, term, expected):
    assert _names(finder.find_functions_by_decorator(term)) == expected


@pytest.mark.parametrize("term", ["", "  ", "@"])
def test_an_empty_name_matches_nothing(finder, term):
    assert finder.find_functions_by_decorator(term) == []


def test_file_repository_and_limit_still_apply(finder):
    root = finder.test_root
    assert _names(finder.find_functions_by_decorator("app.route", path=str(root / "a.py"))) == {"called"}
    assert _names(finder.find_functions_by_decorator("app.route", repo_path=str(root))) == {"called", "called_elsewhere"}
    assert finder.find_functions_by_decorator("app.route", repo_path=str(root / "other")) == []
    assert len(finder.find_functions_by_decorator("app.route", limit=1)) == 1
