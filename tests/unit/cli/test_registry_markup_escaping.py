"""Unit tests for Rich markup escaping in registry_commands."""

from unittest.mock import patch

import pytest
import typer
from rich.console import Console

from codegraphcontext.cli import registry_commands
from codegraphcontext.core.bundle_registry import RegistryUnavailableError


def test_search_bundles_escapes_markup_in_query():
    """Queries containing Rich markup closing tags like '[/]' must not raise MarkupError."""
    buf_console = Console(record=True, force_terminal=False)
    bundles = [
        {
            "name": "demo[/]pkg",
            "full_name": "demo[/]pkg-main-1234567",
            "repo": "org/demo",
            "version": "1.0",
            "size": "1 MB",
        }
    ]

    with (
        patch.object(registry_commands, "console", buf_console),
        patch.object(registry_commands, "fetch_available_bundles", return_value=bundles),
    ):
        registry_commands.search_bundles("demo[/]")

    output = buf_console.export_text()
    assert "demo[/]" in output


def test_search_bundles_escapes_markup_when_no_match():
    """Unmatched queries with Rich markup must exit cleanly with typer.Exit(1), not MarkupError."""
    buf_console = Console(record=True, force_terminal=False)
    bundles = [
        {
            "name": "flask",
            "full_name": "flask-main-1234567",
            "repo": "pallets/flask",
            "version": "1.0",
            "size": "1 MB",
        }
    ]

    with (
        patch.object(registry_commands, "console", buf_console),
        patch.object(registry_commands, "fetch_available_bundles", return_value=bundles),
    ):
        with pytest.raises(typer.Exit) as exc_info:
            registry_commands.search_bundles("[/invalid]")

    assert exc_info.value.exit_code == 1
    assert "[/invalid]" in buf_console.export_text()


def test_search_bundles_escapes_markup_in_registry_error():
    """RegistryUnavailableError messages containing Rich markup must not crash search_bundles."""
    buf_console = Console(record=True, force_terminal=False)

    with (
        patch.object(registry_commands, "console", buf_console),
        patch.object(
            registry_commands,
            "fetch_available_bundles",
            side_effect=RegistryUnavailableError("upstream error [/bold]"),
        ),
    ):
        with pytest.raises(typer.Exit) as exc_info:
            registry_commands.search_bundles("flask")

    assert exc_info.value.exit_code == 1
    assert "upstream error [/bold]" in buf_console.export_text()


def test_download_bundle_escapes_markup_in_name():
    """Bundle names containing Rich markup must not raise MarkupError in download_bundle."""
    buf_console = Console(record=True, force_terminal=False)
    bundles = [
        {
            "name": "flask",
            "full_name": "flask-main-1234567",
            "repo": "pallets/flask",
            "version": "1.0",
            "size": "1 MB",
        }
    ]

    with (
        patch.object(registry_commands, "console", buf_console),
        patch.object(registry_commands, "fetch_available_bundles", return_value=bundles),
    ):
        with pytest.raises(typer.Exit) as exc_info:
            registry_commands.download_bundle("foo[/]bar")

    assert exc_info.value.exit_code == 1
    assert "foo[/]bar" in buf_console.export_text()


def test_request_bundle_escapes_markup_in_url():
    """Repository URLs containing Rich markup must not raise MarkupError in request_bundle."""
    buf_console = Console(record=True, force_terminal=False)

    with patch.object(registry_commands, "console", buf_console):
        registry_commands.request_bundle("https://github.com/org/repo[/]")

    assert "https://github.com/org/repo[/]" in buf_console.export_text()
