# src/codegraphcontext/cli/mcp_clients.py
"""Where each MCP client keeps its servers, and which entry it accepts.

Every path and key here comes from the client's own documentation (`docs_url`), or
from its source code where noted. Clients differ in what they tolerate: Gemini CLI
refuses to start on an unknown key, and Antigravity then loads no servers at all.
So an entry only ever contains keys its client documents.
"""
import json
import os
import platform
import re
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Tuple

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

SERVER_NAME = "CodeGraphContext"


@dataclass(frozen=True)
class McpClient:
    docs_url: str
    # Current location first, then locations that only older versions read.
    paths: Callable[[], List[Path]]
    servers_key: str = "mcpServers"
    # Fields this client documents for a stdio server besides command, args and env.
    extra: Dict[str, Any] = field(default_factory=dict)
    # Optional user settings that survive a rewrite of the entry. Switches such as
    # `disabled` are left out on purpose: running setup turns the server on.
    keep: FrozenSet[str] = frozenset()
    note: str = ""


def _app_config_dir() -> Path:
    """The per-user application settings folder of this operating system."""
    system = platform.system()
    if system == "Windows":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _vscode_extension_settings(extension_id: str, filename: str, product: str = "Code") -> Path:
    return _app_config_dir() / product / "User" / "globalStorage" / extension_id / "settings" / filename


def _vscode_paths() -> List[Path]:
    copilot_home = os.environ.get("COPILOT_HOME") or Path.home() / ".copilot"
    return [Path(copilot_home) / "mcp-config.json"]


def _windsurf_paths() -> List[Path]:
    # Windsurf is now Devin Desktop. Only the first path is in its own docs; the second
    # is where VS Code's docs say Windsurf keeps its servers.
    base = _app_config_dir() if platform.system() == "Windows" else Path.home() / ".config"
    return [
        base / "devin" / "mcp_config.json",
        Path.home() / ".codeium" / "windsurf" / "mcp_config.json",
    ]


def _zed_paths() -> List[Path]:
    system = platform.system()
    if system == "Darwin":
        return [Path.home() / ".config" / "zed" / "settings.json"]
    return [_app_config_dir() / ("Zed" if system == "Windows" else "zed") / "settings.json"]


def _codex_paths() -> List[Path]:
    return [Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"]


def _cline_paths() -> List[Path]:
    override = os.environ.get("CLINE_MCP_SETTINGS_PATH")
    if override:
        return [Path(override)]
    # The extension and the CLI share the first file. Extension versions before
    # June 2026 used VS Code's storage and import it once when they are updated.
    filename = "cline_mcp_settings.json"
    return [
        Path.home() / ".cline" / "data" / "settings" / filename,
        _vscode_extension_settings("saoudrizwan.claude-dev", filename),
        _vscode_extension_settings("saoudrizwan.claude-dev", filename, product="Code - OSS"),
    ]


MCP_CLIENTS: Dict[str, McpClient] = {
    "VS Code": McpClient(
        docs_url="https://code.visualstudio.com/docs/agents/reference/mcp-configuration",
        paths=_vscode_paths,
        extra={"type": "stdio", "tools": ["*"]},
        keep=frozenset({"cwd", "tools"}),
        note="Copilot reads this file in all workspaces. If your VS Code version does not list "
             "the server, run 'MCP: Add Server' from the Command Palette instead.",
    ),
    "Cursor": McpClient(
        docs_url="https://cursor.com/docs/context/mcp",
        paths=lambda: [Path.home() / ".cursor" / "mcp.json"],
        extra={"type": "stdio"},
        keep=frozenset({"envFile"}),
    ),
    "Windsurf": McpClient(
        docs_url="https://docs.devin.ai/cli/extensibility/mcp/configuration",
        paths=_windsurf_paths,
        keep=frozenset({"disabledTools"}),
        note="Windsurf is now Devin Desktop. If your version does not list the server, open the MCP "
             "configuration from its settings and paste the generated mcp.json.",
    ),
    "Zed": McpClient(
        docs_url="https://zed.dev/docs/ai/mcp",
        paths=_zed_paths,
        servers_key="context_servers",
        keep=frozenset({"timeout"}),
    ),
    "Claude code": McpClient(
        docs_url="https://code.claude.com/docs/en/mcp",
        paths=lambda: [Path.home() / ".claude.json"],
        extra={"type": "stdio"},
        keep=frozenset({"timeout", "alwaysLoad"}),
    ),
    "Gemini CLI": McpClient(
        docs_url="https://geminicli.com/docs/tools/mcp-server",
        paths=lambda: [Path.home() / ".gemini" / "settings.json"],
        keep=frozenset({"cwd", "timeout", "trust", "description", "includeTools", "excludeTools"}),
    ),
    "ChatGPT Codex": McpClient(
        docs_url="https://developers.openai.com/codex/mcp",
        paths=_codex_paths,
        servers_key="mcp_servers",
        keep=frozenset({
            "cwd", "env_vars", "environment_id", "required", "startup_readiness",
            "startup_timeout_sec", "startup_timeout_ms", "tool_timeout_sec",
            "tool_input_schema_max_bytes", "supports_parallel_tool_calls", "omit_tools_from",
            "enabled_tools", "disabled_tools", "default_tools_approval_mode", "tools",
        }),
    ),
    "Cline": McpClient(
        docs_url="https://docs.cline.bot/mcp/mcp-overview",
        paths=_cline_paths,
        keep=frozenset({"autoApprove", "cwd", "timeout"}),
    ),
    "RooCode": McpClient(
        docs_url="https://roocodeinc.github.io/Roo-Code/features/mcp/using-mcp-in-roo",
        # The docs name the file; its folder comes from the extension's source code.
        paths=lambda: [_vscode_extension_settings("rooveterinaryinc.roo-cline", "mcp_settings.json")],
        keep=frozenset({"alwaysAllow", "cwd", "disabledTools", "timeout", "watchPaths"}),
    ),
    "Kiro": McpClient(
        docs_url="https://kiro.dev/docs/mcp/configuration/",
        paths=lambda: [Path.home() / ".kiro" / "settings" / "mcp.json"],
        keep=frozenset({"autoApprove", "disabledTools", "requestTimeout", "timeout", "timeoutMs"}),
    ),
    "Antigravity": McpClient(
        docs_url="https://antigravity.google/docs/mcp",
        paths=lambda: [Path.home() / ".gemini" / "config" / "mcp_config.json"],
        keep=frozenset({"cwd", "disabledTools", "enabledTools", "timeoutSeconds", "tools"}),
    ),
}


def find_config_path(client: McpClient) -> Path:
    """The file this client reads: the newest location in use, or the current default."""
    paths = client.paths()
    for path in paths:
        if path.exists() or path.parent.exists():
            return path
    return paths[0]


def _is_old_wizard_tools(key: str, value: Any) -> bool:
    """Earlier wizard versions wrote a `tools` object of their own invention."""
    return key == "tools" and isinstance(value, dict) and bool({"alwaysAllow", "disabledTools"} & value.keys())


def build_entry(client: McpClient, server: Dict[str, Any], existing: Any = None) -> Tuple[Dict[str, Any], List[str]]:
    """Build the client's entry, and list the keys dropped from the existing one."""
    entry = {
        **deepcopy(client.extra),
        "command": server["command"],
        "args": list(server.get("args") or []),
    }
    env = {key: str(value) for key, value in (server.get("env") or {}).items() if value is not None}
    if env:
        entry["env"] = env

    dropped = []
    for key, value in (existing if isinstance(existing, dict) else {}).items():
        if key in client.keep and not _is_old_wizard_tools(key, value):
            entry[key] = value
        elif key not in entry and key != "env":
            dropped.append(key)
    return entry, dropped


def update_settings(client: McpClient, settings: Dict[str, Any], server: Dict[str, Any]) -> List[str]:
    """Add or repair the entry in parsed JSON settings. Returns the dropped keys."""
    servers = settings.setdefault(client.servers_key, {})
    if not isinstance(servers, dict):
        raise ValueError(f"'{client.servers_key}' is not an object")
    servers[SERVER_NAME], dropped = build_entry(client, server, servers.get(SERVER_NAME))
    return dropped


# ─── Codex TOML ──────────────────────────────────────────────────────────────

def _toml_string(text: str) -> str:
    # A JSON string is also a TOML string, unless non-ASCII text is escaped as surrogates.
    return json.dumps(text, ensure_ascii=False)


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else _toml_string(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items()) + " }"
    raise ValueError(f"Cannot write {type(value).__name__} as TOML")


def _toml_tables(path: List[str], table: Dict[str, Any]) -> List[str]:
    """Render a table and its sub-tables, one string each."""
    values = {key: value for key, value in table.items() if not isinstance(value, dict)}
    blocks = []
    if values or not table:
        header = "[" + ".".join(_toml_key(part) for part in path) + "]\n"
        blocks.append(header + "".join(f"{_toml_key(k)} = {_toml_value(v)}\n" for k, v in values.items()))
    for key, value in table.items():
        if isinstance(value, dict):
            blocks += _toml_tables([*path, key], value)
    return blocks


def render_codex_toml(entry: Dict[str, Any]) -> str:
    return "\n".join(_toml_tables(["mcp_servers", SERVER_NAME], entry))


_OWN_TABLE = re.compile(
    rf"""\s*\[\s*(["']?)mcp_servers\1\s*\.\s*(["']?){SERVER_NAME}\2\s*(?:\..*)?\]"""
)


def update_codex_toml(text: str, server: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Add or replace the server's tables, leaving every other line as it was.

    Raises ValueError when the file is invalid, or defines the server in a form that
    cannot be replaced by whole tables, such as an inline table.
    """
    client = MCP_CLIENTS["ChatGPT Codex"]
    before = tomllib.loads(text)
    servers = before.get(client.servers_key, {})
    if not isinstance(servers, dict):
        raise ValueError(f"'{client.servers_key}' is not a table")
    entry, dropped = build_entry(client, server, servers.get(SERVER_NAME))
    block = render_codex_toml(entry)

    kept: List[str] = []
    pending: List[str] = []  # blank lines and comments that may belong to the next table
    position = None
    own = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("["):
            was_own, own = own, bool(_OWN_TABLE.match(line))
            if was_own and not own:
                kept += pending
            pending = []
            if own and position is None:
                position = len(kept)
        if not own:
            kept.append(line)
        elif not line.strip() or line.lstrip().startswith("#"):
            pending.append(line)
        else:
            pending = []
    if own:
        kept += pending

    if position is not None:
        updated = "".join(kept[:position]) + block + "".join(kept[position:])
    elif text.strip():
        updated = text.rstrip("\n") + "\n\n" + block
    else:
        updated = block

    # The edit works on lines, so prove that it changed this server and nothing else.
    expected = deepcopy(before)
    expected.setdefault(client.servers_key, {})[SERVER_NAME] = entry
    if tomllib.loads(updated) != expected:
        raise ValueError(f"The existing {SERVER_NAME} entry cannot be replaced safely")
    return updated, dropped
