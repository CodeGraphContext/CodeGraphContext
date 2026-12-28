"""Tests that Rich markup in dynamic values is escaped in simulator CLI commands."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console

from codegraphcontext.cli import simulator as sim_mod


def _make_console() -> tuple[Console, StringIO]:
    buf = StringIO()
    return Console(file=buf, force_terminal=False, color_system=None, width=160), buf


def test_print_metrics_escapes_title_cycles_and_service_names(monkeypatch: pytest.MonkeyPatch) -> None:
    console, buf = _make_console()
    monkeypatch.setattr(sim_mod, "console", console)

    summary = {
        "maintainability_score": 85,
        "nodes_count": 10,
        "external_nodes_count": 2,
        "edges_count": 12,
        "circular_dependencies_count": 1,
        "circular_dependency_groups": [
            [{"name": "svc[/cyan][bold]A"}, {"name": "svc[/cyan]B"}],
        ],
        "coupling": {
            "services": {
                "api[/cyan]svc": {"ca": 1, "ce": 2, "instability": 0.67},
            }
        },
        "cohesion": {
            "api[/cyan]svc": {
                "nodes_count": 4,
                "internal_edges": 3,
                "external_outgoing_edges": 1,
                "cohesion_density": 0.5,
                "internal_edge_ratio": 0.75,
            }
        },
    }

    sim_mod.print_metrics(summary, title="Metrics: repo[/bold][red]name")

    output = buf.getvalue()
    assert "repo[/bold][red]name" in output
    assert "svc[/cyan][bold]A" in output
    assert "api[/cyan]svc" in output


def test_simulate_metrics_escapes_exception_message(monkeypatch: pytest.MonkeyPatch) -> None:
    console, buf = _make_console()
    monkeypatch.setattr(sim_mod, "console", console)
    monkeypatch.setattr(sim_mod, "load_cgc_credentials", lambda _ctx: None)
    db_manager = MagicMock()
    monkeypatch.setattr(sim_mod, "_initialize_services", lambda _ctx: (db_manager,))

    with patch.object(sim_mod, "CodeGraphTwin") as mock_twin:
        mock_twin.return_value.load_from_db.side_effect = RuntimeError("db error [/bold red] [tag]")
        sim_mod.simulate_metrics(path="/tmp/repo", context=None)

    output = buf.getvalue()
    assert "db error [/bold red] [tag]" in output
    db_manager.close_driver.assert_called_once()


def test_simulate_run_escapes_missing_path_and_exception(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    console, buf = _make_console()
    monkeypatch.setattr(sim_mod, "console", console)
    monkeypatch.setattr(sim_mod, "load_cgc_credentials", lambda _ctx: None)

    missing_cfg = str(tmp_path / "missing[/bold red].json")
    with pytest.raises(typer.Exit) as exc_info:
        sim_mod.simulate_run(config_path=missing_cfg, path=str(tmp_path), context=None)
    assert exc_info.value.exit_code == 1
    assert "missing[/bold red].json" in buf.getvalue()

    cfg_file = tmp_path / "scenario.json"
    cfg_file.write_text('{"name": "scen[/bold]name", "steps": []}', encoding="utf-8")
    db_manager = MagicMock()
    monkeypatch.setattr(sim_mod, "_initialize_services", lambda _ctx: (db_manager,))

    with patch.object(sim_mod, "CodeGraphTwin") as mock_twin:
        mock_twin.return_value.load_from_db.side_effect = RuntimeError("run failed [/bold red]")
        sim_mod.simulate_run(config_path=str(cfg_file), path=str(tmp_path), context=None)

    assert "run failed [/bold red]" in buf.getvalue()
    db_manager.close_driver.assert_called_once()


def test_simulate_compare_escapes_missing_path_title_and_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    console, buf = _make_console()
    monkeypatch.setattr(sim_mod, "console", console)
    monkeypatch.setattr(sim_mod, "load_cgc_credentials", lambda _ctx: None)

    missing_cfg = str(tmp_path / "cmp[/bold red].json")
    with pytest.raises(typer.Exit) as exc_info:
        sim_mod.simulate_compare(config_path=missing_cfg, path=str(tmp_path), context=None)
    assert exc_info.value.exit_code == 1
    assert "cmp[/bold red].json" in buf.getvalue()

    cfg_file = tmp_path / "compare.json"
    cfg_file.write_text('{"name": "plan[/bold][red]v2", "steps": []}', encoding="utf-8")
    db_manager = MagicMock()
    monkeypatch.setattr(sim_mod, "_initialize_services", lambda _ctx: (db_manager,))

    fake_diff = {
        "maintainability_score": {"baseline": 70, "simulated": 80, "delta": 10},
        "circular_dependencies": {"baseline": 2, "simulated": 1, "delta": -1},
        "coupling_edges": {"baseline": 5, "simulated": 3, "delta": -2},
        "nodes_count": {"baseline": 10, "simulated": 10, "delta": 0},
        "edges_count": {"baseline": 12, "simulated": 10, "delta": -2},
    }
    twin_instance = MagicMock()
    twin_instance.load_from_db.return_value = twin_instance
    twin_instance.compare_scenarios.return_value = fake_diff

    with patch.object(sim_mod, "CodeGraphTwin", return_value=twin_instance):
        sim_mod.simulate_compare(config_path=str(cfg_file), path=str(tmp_path), context=None)

    assert "plan[/bold][red]v2" in buf.getvalue()

    with patch.object(sim_mod, "CodeGraphTwin") as mock_twin:
        mock_twin.return_value.load_from_db.side_effect = RuntimeError("compare boom [/bold red]")
        sim_mod.simulate_compare(config_path=str(cfg_file), path=str(tmp_path), context=None)

    assert "compare boom [/bold red]" in buf.getvalue()


def test_simulate_timeline_escapes_path_hotspots_commits_and_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    console, buf = _make_console()
    monkeypatch.setattr(sim_mod, "console", console)
    monkeypatch.setattr(sim_mod, "load_cgc_credentials", lambda _ctx: None)
    db_manager = MagicMock()
    monkeypatch.setattr(sim_mod, "_initialize_services", lambda _ctx: (db_manager,))

    repo_dir = tmp_path / "repo[/bold cyan]dir"
    repo_dir.mkdir(parents=True)

    hotspots = [{"relative_path": "src/[id]/[/cyan]app.py", "churn": 5, "complexity": 12, "hotspot_score": 80}]
    growth = [
        {
            "hash": "abc1234",
            "date": "2026-12-27",
            "author": "dev[/red][bot]",
            "subject": "fix: handle [/red][tag] in parser",
            "files_changed": 2,
            "insertions": 10,
            "deletions": 3,
        }
    ]

    with (
        patch.object(sim_mod.EvolutionTimeline, "analyze_hotspots", return_value=hotspots),
        patch.object(sim_mod.EvolutionTimeline, "get_growth_trend", return_value=growth),
    ):
        sim_mod.simulate_timeline(path=str(repo_dir), commits=10, context=None)

    output = buf.getvalue()
    assert "repo[/bold cyan]dir" in output
    assert "src/[id]/[/cyan]app.py" in output
    assert "dev[/red][bot]" in output
    assert "fix: handle [/red][tag] in" in output

    with patch.object(
        sim_mod.EvolutionTimeline,
        "analyze_hotspots",
        side_effect=RuntimeError("timeline error [/bold red]"),
    ):
        sim_mod.simulate_timeline(path=str(repo_dir), commits=10, context=None)

    assert "timeline error [/bold red]" in buf.getvalue()
