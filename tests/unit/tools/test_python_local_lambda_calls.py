"""Local lambdas must win over same-named imports without leaking across scopes."""
from pathlib import Path

from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.languages.python import pre_scan_python


def _edges(tmp_path, source):
    main, util = tmp_path / 'main.py', tmp_path / 'util.py'
    main.write_text(source, encoding='utf-8')
    util.write_text('def helper():\n    return 0\n', encoding='utf-8')
    parser = TreeSitterParser('python')
    files = [{**parser.parse(path), 'repo_path': str(tmp_path)} for path in (main, util)]
    return [(edge['caller_name'], edge['called_name'], Path(edge['called_file_path']).name,
             edge.get('called_line_number'))
            for edge in build_function_call_groups(files, pre_scan_python([main, util], parser))[0]
            if edge['called_name'] == 'helper']


def test_local_lambda_shadows_import_without_leaking_to_sibling(tmp_path):
    edges = _edges(tmp_path, 'from util import helper\ndef one():\n    helper = lambda: 1\n    return helper()\ndef two():\n    return helper()\n')
    assert ('one', 'helper', 'main.py', 3) in edges
    assert ('two', 'helper', 'util.py', 1) in edges
    assert len(edges) == 2


def test_closure_reaches_enclosing_lambda(tmp_path):
    edges = _edges(tmp_path, 'from util import helper\ndef one():\n    helper = lambda: 1\n    def inner():\n        return helper()\n    return inner()\n')
    assert edges == [('inner', 'helper', 'main.py', 3)]


def test_inner_parameter_shadows_enclosing_lambda(tmp_path):
    path = tmp_path / 'main.py'
    path.write_text('def one():\n    helper = lambda: 1\n    def inner(helper):\n        return helper()\n', encoding='utf-8')
    calls = TreeSitterParser('python').parse(path)['function_calls']
    inner_call = next(call for call in calls if call['name'] == 'helper')
    assert 'local_lambda_line' not in inner_call


def test_global_declaration_does_not_use_enclosing_lambda(tmp_path):
    edges = _edges(tmp_path, 'from util import helper\ndef one():\n    helper = lambda: 1\n    def inner():\n        global helper\n        return helper()\n    return inner()\n')
    assert ('inner', 'helper', 'util.py', 1) in edges


def test_lambda_parameter_shadows_enclosing_lambda(tmp_path):
    path = tmp_path / 'main.py'
    path.write_text('def one():\n    helper = lambda: 1\n    inner = lambda helper: helper()\n', encoding='utf-8')
    calls = TreeSitterParser('python').parse(path)['function_calls']
    assert 'local_lambda_line' not in next(call for call in calls if call['name'] == 'helper')


def test_competing_rebinding_does_not_claim_an_exact_lambda_target(tmp_path):
    path = tmp_path / 'main.py'
    path.write_text('def one(fn):\n    helper = lambda: 1\n    helper = fn\n    return helper()\n', encoding='utf-8')
    calls = TreeSitterParser('python').parse(path)['function_calls']
    assert 'local_lambda_line' not in next(call for call in calls if call['name'] == 'helper')


def test_augmented_assignment_or_delete_invalidates_lambda_target(tmp_path):
    for operation in ('helper += fn', 'del helper'):
        path = tmp_path / 'main.py'
        path.write_text('def one(fn):\n    helper = lambda: 1\n    ' + operation + '\n    return helper()\n', encoding='utf-8')
        calls = TreeSitterParser('python').parse(path)['function_calls']
        assert 'local_lambda_line' not in next(call for call in calls if call['name'] == 'helper')


def test_default_expression_does_not_shadow_enclosing_lambda(tmp_path):
    edges = _edges(tmp_path, 'from util import helper\ndef one():\n    helper = lambda: 1\n    def inner(value=helper()):\n        return helper()\n    return inner()\n')
    assert ('inner', 'helper', 'main.py', 3) in edges
