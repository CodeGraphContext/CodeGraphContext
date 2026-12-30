"""Show file discovery before any graph or project initialization."""

from pathlib import Path
from typing import Optional

import typer

from ..tools.graph_builder import GraphBuilder
from ..tools.indexing.discovery import discover_files_to_index, safe_walk
from .config_manager import resolve_context


def _sensitive(path: Path) -> bool:
    return (
        path.name.lower().startswith(".env")
        or path.suffix.lower() in {
            ".key", ".pem", ".p12", ".pfx", ".log", ".db", ".sqlite", ".sqlite3",
            ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv",
        }
        or any(p.lower() in {"client-data", "client_data", "exports", "secrets"} for p in path.parts)
    )


def preview_index(path: Path, context: Optional[str]) -> None:
    path = path.resolve(strict=True)
    root = path if path.is_dir() else path.parent
    ctx = resolve_context(context, cwd=root, require_valid_config=True, create_local=False)
    selected, _ = discover_files_to_index(
        path, ctx.cgcignore_path, set(GraphBuilder.parser_languages()), preview=True,
    )
    # Discovery prunes ignored directories. Walk their names separately, without
    # following directory symlinks or opening any of the listed files.
    skipped = set(safe_walk(path)).difference(selected)
    for label, files in (("Index", selected), ("Skip", sorted(skipped))):
        typer.echo(f"{label} ({len(files)})")
        for file in files:
            display = file.relative_to(root) if file.is_relative_to(root) else file
            warning = " [review sensitive path]" if _sensitive(display) else ""
            typer.echo(f"  {display.as_posix()!r}{warning}")
