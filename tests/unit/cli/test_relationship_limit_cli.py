from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from codegraphcontext.cli import main as cli
from codegraphcontext.utils import tool_limits


@pytest.mark.parametrize('command,method,field', [
    ('calls', 'what_does_function_call', 'called_function'),
    ('callers', 'who_calls_function', 'caller_function'),
])
def test_cli_one_hop_limit_is_applied_and_reports_truncation(monkeypatch, command, method, field):
    finder = MagicMock()
    db = MagicMock()
    rows = [{field: f'symbol_{i}'} for i in range(6)]
    getattr(finder, method).side_effect = lambda *args, limit=None: rows[:limit]
    monkeypatch.setattr(cli, '_load_credentials', lambda: None)
    monkeypatch.setattr(cli, '_initialize_services', lambda context: (db, object(), finder))
    monkeypatch.setattr(tool_limits, 'get_tool_result_limit', lambda name, default=None: 3 if name.endswith('_max') else 2)
    result = CliRunner().invoke(cli.app, ['analyze', command, 'target', '--limit', '3'])
    assert result.exit_code == 0, result.output
    assert getattr(finder, method).call_args.kwargs['limit'] == 4
    assert 'symbol_2' in result.output and 'symbol_3' not in result.output
    assert 'truncated' in result.output
    db.close_driver.assert_called_once()


@pytest.mark.parametrize('command,method', [('calls', 'what_does_function_call'), ('callers', 'who_calls_function')])
def test_cli_limit_clamped_and_nonpositive_rejected(monkeypatch, command, method):
    finder = MagicMock()
    getattr(finder, method).return_value = []
    monkeypatch.setattr(cli, '_load_credentials', lambda: None)
    monkeypatch.setattr(cli, '_initialize_services', lambda context: (MagicMock(), object(), finder))
    monkeypatch.setattr(tool_limits, 'get_tool_result_limit', lambda name, default=None: 3 if name.endswith('_max') else 2)
    runner = CliRunner()
    result = runner.invoke(cli.app, ['analyze', command, 'target', '--limit', '8'])
    assert result.exit_code == 0, result.output
    assert getattr(finder, method).call_args.kwargs['limit'] == 4
    assert 'using 3' in result.output
    invalid = runner.invoke(cli.app, ['analyze', command, 'target', '--limit', '0'])
    assert invalid.exit_code != 0
    assert getattr(finder, method).call_count == 1

@pytest.mark.parametrize('command,method', [('calls', 'what_does_function_call'), ('callers', 'who_calls_function')])
def test_cli_default_limit_and_visual_truncation(monkeypatch, command, method):
    finder = MagicMock()
    getattr(finder, method).return_value = [{'caller_function': str(i), 'called_function': str(i)} for i in range(3)]
    monkeypatch.setattr(cli, '_load_credentials', lambda: None)
    monkeypatch.setattr(cli, '_initialize_services', lambda context: (MagicMock(), object(), finder))
    monkeypatch.setattr(tool_limits, 'get_tool_result_limit', lambda name, default=None: 2)
    show_graph = MagicMock()
    monkeypatch.setattr(cli, 'visualize_call_graph', show_graph)
    result = CliRunner().invoke(cli.app, ['analyze', command, 'target', '--visual'])
    assert result.exit_code == 0, result.output
    assert getattr(finder, method).call_args.kwargs['limit'] == 3
    assert len(show_graph.call_args.args[0]) == 2
    assert 'truncated' in result.output
