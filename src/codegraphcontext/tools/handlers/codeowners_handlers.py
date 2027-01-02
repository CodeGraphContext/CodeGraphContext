"""MCP handlers for CODEOWNERS-based ownership lookup."""

from pathlib import Path
from typing import Any, Dict

from ...utils.codeowners import find_repo_root, resolve_code_owners


def get_code_owners(**args: Any) -> Dict[str, Any]:
    """Resolve CODEOWNERS ownership for a repository-relative path."""
    path = args.get("path")
    repo_path = args.get("repo_path")

    if not path or not isinstance(path, str):
        return {"error": "path is required and must be a string"}

    if repo_path:
        root = Path(repo_path).resolve()
        if not root.is_dir():
            return {"error": f"repository root does not exist: {root}"}
    else:
        found = find_repo_root(Path.cwd())
        if found is None:
            return {"error": "could not determine repository root; provide repo_path"}
        root = found

    try:
        return resolve_code_owners(root, path)
    except Exception as exc:  # pragma: no cover - defensive
        return {"error": f"ownership resolution failed: {exc}"}
