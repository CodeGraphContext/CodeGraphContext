"""`cgc index` and `cgc update` rebuild the index of a repository only if it changed, `--force` always, and
`cgc watch` if another version wrote it."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from codegraphcontext.cli import cli_helpers
from codegraphcontext.tools.indexing.index_state import Changes

FORCE, INDEX, UPDATE = cli_helpers.reindex_helper, cli_helpers.index_helper, cli_helpers.update_helper
SAME, EDITED, ERROR = Changes(), Changes(changed=["/r/a.go"], other=True), RuntimeError("no such column")


@pytest.mark.parametrize(
    "command, changes, rebuilt",
    [
        (INDEX, SAME, False), (INDEX, EDITED, True), (INDEX, None, True), (INDEX, ERROR, True),
        (UPDATE, SAME, False), (UPDATE, EDITED, True), (UPDATE, None, True), (UPDATE, ERROR, True),
        (FORCE, SAME, True),
    ],
)
def test_when_the_index_is_rebuilt(tmp_path, command, changes, rebuilt):
    database, builder, finder = MagicMock(), MagicMock(), MagicMock()
    builder.changes_since_index.side_effect = [changes]
    builder.delete_for_rebuild.return_value = []
    finder.list_indexed_repositories.return_value = [{"path": str(tmp_path)}]
    services = (database, builder, finder, SimpleNamespace(cgcignore_path=None))
    with (
        patch.object(cli_helpers, "_initialize_index_services", return_value=services),
        patch.object(cli_helpers, "_run_index_with_progress") as run,
        patch.object(cli_helpers.asyncio, "run"),
        patch.object(cli_helpers, "_print_index_execution_summary"),
        patch.object(cli_helpers, "_print_call_resolution_diagnostics"),
    ):
        command(str(tmp_path))
    assert run.called == rebuilt
    assert builder.delete_for_rebuild.called == rebuilt
    database.close_driver.assert_called()


@pytest.mark.parametrize("repositories, rebuilt, read", [
    ([{}], False, "Already indexed"), ([{"outdated": True}], True, "Another version"), ([], False, "Not indexed yet"),
    ([{"unfinished": "interrupted"}], True, "interrupted"), ([{"unfinished": "running"}], False, "Another process"),
])
def test_when_the_watcher_rebuilds_the_index(tmp_path, repositories, rebuilt, read):
    database, builder, finder = MagicMock(), MagicMock(), MagicMock()
    builder.build_graph_from_path_async = AsyncMock()
    builder.delete_for_rebuild.return_value = []
    finder.list_indexed_repositories.return_value = [{"path": str(tmp_path), **repo} for repo in repositories]
    finder.driver.session.return_value.__enter__.return_value.run.return_value.single.return_value = {"c": 0}
    services = (database, builder, finder, SimpleNamespace(cgcignore_path=None))
    with (
        patch.object(cli_helpers, "_initialize_services", return_value=services),
        patch("codegraphcontext.core.watcher.CodeWatcher") as watcher,
        patch("threading.Event") as stop,
        patch.object(cli_helpers.console, "print") as output,
    ):
        stop.return_value.wait.side_effect = KeyboardInterrupt
        cli_helpers.watch_helper(str(tmp_path))
    assert builder.delete_for_rebuild.called == rebuilt
    assert builder.build_graph_from_path_async.called == (rebuilt or not repositories)
    watcher.return_value.watch_directory.assert_called_once()
    assert read in " ".join(str(call.args[0]) for call in output.call_args_list if call.args)


def test_what_the_user_reads():
    assert str(Changes(["a", "b"], ["c"], [], True)) == "files: 2 changed, 1 added"
    assert "settings" in str(Changes(other=True))
    assert "KuzuDB lost 3 links" in str(Changes(lost_links=3))
    assert not Changes() and Changes(other=True) and Changes(lost_links=3)
