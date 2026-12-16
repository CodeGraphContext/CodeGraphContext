from pathlib import Path
import runpy

from codegraphcontext.tool_definitions import TOOLS


def test_documentation_build_emits_every_current_tool_and_full_schema(tmp_path):
    root = Path(__file__).resolve().parents[3]
    hook = runpy.run_path(str(root / "docs/hooks/mcp_catalog.py"))
    output = hook["generate"](tmp_path)
    text = output.read_text()
    assert {line.removeprefix("## ") for line in text.splitlines() if line.startswith("## ")} == set(TOOLS)
    for tool in TOOLS.values():
        for prop in tool["inputSchema"].get("properties", {}):
            assert f'"{prop}"' in text
    assert "nested mutation" in text
    assert "0.4.16" not in text


def test_schema_generator_preserves_nested_constraints_and_markdown_cells():
    root = Path(__file__).resolve().parents[3]
    render = runpy.run_path(str(root / "docs/hooks/mcp_catalog.py"))["render_catalog"]
    schema = {"type": "object", "required": ["value"], "properties": {"value": {"type": "string", "enum": ["a", "b"], "description": "a | b"}}}
    text = render({"example": {"description": "example tool", "inputSchema": schema}}, "test")
    assert "| value | yes | string |" in text
    assert "a \\| b" in text
    assert '"enum": [' in text and '"required": [' in text


def test_configuration_catalog_covers_declared_defaults_without_host_paths(tmp_path):
    from codegraphcontext.cli.config_manager import DEFAULT_CONFIG, CONFIG_VALIDATORS

    root = Path(__file__).resolve().parents[3]
    hook = runpy.run_path(str(root / "docs/hooks/mcp_catalog.py"))
    text = hook["generate_config_defaults"](tmp_path).read_text()
    rows = [line for line in text.splitlines() if line.startswith("| `")]
    assert {line.split("`")[1] for line in rows} == set(DEFAULT_CONFIG)
    assert str(Path.home()) not in text
    assert "~/.codegraphcontext/global/db/falkordb" in text
    assert "~/.codegraphcontext/global/db/relate" in text
    assert ", ".join(CONFIG_VALIDATORS["DEFAULT_DATABASE"]) in text
    assert "| Windows | `relate` | `relate` |" in text
    assert "| Linux | `relate` | `falkordb` |" in text
    assert "| macOS | `relate` | `falkordb` |" in text
    assert "| `DEFAULT_DATABASE` | `platform/Python dependent (see matrix above)` |" in text


def test_documented_database_matrix_uses_source_policy(tmp_path):
    """A source policy change must change the generated table too."""
    root = Path(__file__).resolve().parents[3]
    hook = runpy.run_path(str(root / "docs/hooks/mcp_catalog.py"))
    policy = tmp_path / "src/codegraphcontext/core/backend_defaults.py"
    policy.parent.mkdir(parents=True)
    policy.write_text('import platform\nimport sys\n'
                      'def default_database():\n'
                      '    return "neo4j" if platform.system() == "Linux" else "relate"\n')
    hook["database_default_matrix"].__globals__["ROOT"] = tmp_path
    assert hook["database_default_matrix"]() == [
        ("Windows", "relate", "relate"),
        ("Linux", "neo4j", "neo4j"),
        ("macOS", "relate", "relate"),
    ]
