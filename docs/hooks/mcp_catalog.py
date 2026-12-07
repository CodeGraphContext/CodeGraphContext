"""Generate MCP schema documentation at build time from the actual registry."""
import json
from pathlib import Path
import re
import runpy
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]


def render_catalog(tools, version):
    lines = ["# Generated MCP tool catalog", "", f"Source package version: **{version}**. Registered tools: **{len(tools)}**.", "",
        "Generated during each documentation build from `tool_definitions.py`. "
        "The connected server's `tools/list` is authoritative for its installed version and disabled-tool configuration.", "",
        "See [workflows and limitations](mcp.md) before interpreting results. Schemas describe inputs; they do not certify backend feature parity.", ""]
    for name, tool in tools.items():
        schema = tool["inputSchema"]
        lines.extend([f"## {name}", "", tool["description"], "", "| Argument | Required | Type | Default | Description |", "| --- | --- | --- | --- | --- |"])
        for key, prop in schema.get("properties", {}).items():
            default = json.dumps(prop["default"], ensure_ascii=False) if "default" in prop else "-"
            values = [key, "yes" if key in schema.get("required", []) else "no", prop.get("type", "any"), default, prop.get("description", "")]
            lines.append("| " + " | ".join(str(x).replace("|", "\\|").replace("\n", " ") for x in values) + " |")
        lines.extend(["", "### Complete input schema", "", "Enums, nested mutation steps and other constraints are included below.", "", "```json", json.dumps(schema, indent=2, ensure_ascii=False), "```", ""])
    return "\n".join(lines)


def project_version():
    return re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.MULTILINE).group(1)


def on_config(config, **kwargs):
    config.setdefault("extra", {})["cgc_version"] = project_version()
    return config


def generate(docs_dir):
    tools = runpy.run_path(str(ROOT / "src/codegraphcontext/tool_definitions.py"))["TOOLS"]
    version = project_version()
    output = Path(docs_dir) / "reference/mcp-catalog.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_catalog(tools, version), encoding="utf-8")
    return output


def database_default_matrix():
    """Evaluate the source policy for each documented OS/Python combination."""
    policy = runpy.run_path(str(ROOT / "src/codegraphcontext/core/backend_defaults.py"))["default_database"]
    rows = []
    for label, system in (("Windows", "Windows"), ("Linux", "Linux"), ("macOS", "Darwin")):
        # Replace references only in this isolated function's globals, never in
        # the build process's real platform/sys modules.
        policy.__globals__["platform"] = SimpleNamespace(system=lambda: system)
        values = []
        for minor in (10, 11, 12, 13, 14):
            policy.__globals__["sys"] = SimpleNamespace(version_info=(3, minor))
            values.append(policy())
        # Do not silently hide a policy change behind the grouped column labels.
        if values[0] != values[1] or len(set(values[2:])) != 1:
            raise ValueError("Database default groups changed; update the documentation matrix columns")
        rows.append((label, values[0], values[2]))
    return rows


def generate_config_defaults(docs_dir):
    """Document declared settings without loading user configuration or drivers."""
    # config_manager imports the lightweight backend policy. Support a minimal
    # docs environment without installing the CGC package or native engines.
    sys.path.insert(0, str(ROOT / "src"))
    try:
        config = runpy.run_path(str(ROOT / "src/codegraphcontext/cli/config_manager.py"))
    finally:
        sys.path.pop(0)
    home = str(Path.home())
    lines = [
        "# Generated configuration defaults", "",
        f"Source package version: **{project_version()}**.", "",
        "Generated from `DEFAULT_CONFIG` and `CONFIG_VALIDATORS` in `cli/config_manager.py`. "
        "These are declared defaults, not your effective configuration. "
        "Run `cgc config show` to inspect overrides and see the "
        "[configuration guide](config.md) for backend fallback and runtime-only environment settings.", "",
        "## New installation and context defaults", "",
        "Generated from `core/backend_defaults.py` for each platform and supported Python group. "
        "`relate` is Relate; `falkordb` is FalkorDB Lite. Saved backend selections and existing "
        "contexts keep their engine. Changing a default does not migrate data.", "",
        "| Platform | Python 3.10 / 3.11 | Python 3.12+ |",
        "| --- | --- | --- |",
    ]
    lines.extend(f"| {system} | `{older}` | `{newer}` |" for system, older, newer in database_default_matrix())
    lines.extend([
        "", "Relate is included in a standard install wherever it is the default. "
        "On Linux/macOS with Python 3.12+, install `codegraphcontext[relate]` to opt in. "
        "See the [Relate guide](../guides/relate.md) for storage and concurrency.", "",
        "## Declared configuration keys", "",
        "| Key | Declared default | Enumerated values |",
        "| --- | --- | --- |",
    ])
    for key, value in config["DEFAULT_CONFIG"].items():
        default = "platform/Python dependent (see matrix above)" if key == "DEFAULT_DATABASE" else str(value).replace(home, "~")
        if default.startswith("~"):
            default = default.replace("\\", "/")
        choices = ", ".join(config["CONFIG_VALIDATORS"].get(key, []))
        cells = [key, default or "(empty)", choices or "—"]
        lines.append("| " + " | ".join("`" + cell.replace("|", "\\|") + "`" for cell in cells) + " |")
    output = Path(docs_dir) / "reference/config-defaults.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output


def on_pre_build(config, **kwargs):
    generate(config["docs_dir"])
    generate_config_defaults(config["docs_dir"])
    generate_cookbook(config["docs_dir"])


def generate_cookbook(docs_dir):
    """Use the website's reviewed examples for the published cookbook too."""
    examples = json.loads((ROOT / "website/src/data/mcp-examples.json").read_text(encoding="utf-8"))
    lines = [
        "# MCP Cookbook", "",
        "These examples share their source with the website cookbook. Replace source paths and "
        "symbol names with values from your indexed repository. Discover `tools/list`, index the "
        "repository, and wait for its indexing job to complete before querying.", "",
        "Each snippet contains a tool `name` and `arguments`. MCP clients supply the protocol "
        "envelope; the [HTTP tool bridge](reference/api.md) accepts this object as its request body. "
        "See [MCP workflows](reference/mcp.md) for result interpretation and "
        "[input schemas](reference/mcp-catalog.md) for the full contract.", "",
    ]
    titles = {"basic": "Navigation and discovery", "analysis": "Code analysis", "cypher": "Read-only Cypher"}
    for group, entries in examples.items():
        lines.extend([f"## {titles[group]}", ""])
        for entry in entries:
            payload = {"name": entry["tool"], "arguments": entry["args"]}
            lines.extend([f"### {entry['title']}", "", entry["description"], "", "```json",
                          json.dumps(payload, indent=2, ensure_ascii=False), "```", ""])
    output = Path(docs_dir) / "cookbook.md"
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


if __name__ == "__main__":
    print(generate(ROOT / "docs/docs"))
