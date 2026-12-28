"""A call on a Python local that shares a name with an import is not a call of the import (#2061)."""

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.languages.python import pre_scan_python

HEAD = "from util import helper\nimport util\n\n"


def _callees(tmp_path, body):
    """The functions of util.py that the calls in *body* link to."""
    util, main = tmp_path / "util.py", tmp_path / "main.py"
    util.write_text("def helper():\n    pass\n\n\ndef stray():\n    pass\n")
    main.write_text(HEAD + body)
    parser = TreeSitterParser("python")
    parsed = [{**parser.parse(path), "repo_path": str(tmp_path)} for path in (main, util)]
    fn_to_fn = build_function_call_groups(parsed, pre_scan_python([main, util], parser))[0]
    return [edge["called_name"] for edge in fn_to_fn if edge["called_file_path"].endswith("util.py")]


@pytest.mark.parametrize("body", [
    "def f(fn):\n    helper = fn\n    helper()\n",
    "def f(fn):\n    helper: object = fn\n    helper()\n",
    "def f(pair):\n    _, helper = pair\n    helper()\n",
    "def f(fns):\n    for helper in fns:\n        helper()\n",
    "def f(cm):\n    with cm as helper:\n        helper()\n",
    "def f(fn):\n    if (helper := fn):\n        helper()\n",
    "def f(fn):\n    helper = fn\n    def inner():\n        helper()\n    return inner\n",
    # no import: the name used to match any function called that in the repository
    "def f(fn):\n    stray = fn\n    stray()\n",
])
def test_call_on_a_local_value_does_not_link_to_its_namesake(tmp_path, body):
    assert _callees(tmp_path, body) == []


@pytest.mark.parametrize("body", [
    "def f():\n    helper()\n",
    "def f():\n    helper = util.helper\n    helper()\n",
    "def f(deco):\n    from util import helper\n    helper = deco(helper)\n    helper()\n",
    "def f(fn):\n    global helper\n    helper = fn\n    helper()\n",
    "def f(fn):\n    def inner():\n        helper = fn\n    helper()\n",
    "def f(fns):\n    [helper for helper in fns]\n    helper()\n",
    "def f(fn):\n    helper = fn\n    util.helper()\n",
])
def test_call_that_can_reach_the_import_keeps_its_link(tmp_path, body):
    assert _callees(tmp_path, body) == ["helper"]
