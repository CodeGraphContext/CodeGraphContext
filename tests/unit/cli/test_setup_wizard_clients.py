"""`cgc mcp setup` must write the file each client reads, with keys it accepts.

The wizard used to write Codex and Cursor files that those clients never open, and
added `tools`, `disabled` and `alwaysAllow` to every entry. Gemini CLI refuses to
start on those keys, and Antigravity loads no servers at all.
"""

import json
import sys
from pathlib import Path

import pytest

from codegraphcontext.cli import mcp_clients, setup_wizard

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

SERVER = {
    "command": "/opt/bin/cgc",
    "args": ["mcp", "start"],
    "env": {"DEFAULT_DATABASE": "neo4j", "NEO4J_PASSWORD": 'p"a\\s é😀'},
}
# What earlier versions of the wizard wrote for every client.
OLD_ENTRY = {
    "command": "cgc",
    "args": ["mcp", "start"],
    "env": {"STALE": "1"},
    "tools": {"alwaysAllow": ["find_code"], "disabledTools": [], "disabled": False},
    "disabled": False,
    "alwaysAllow": [],
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(mcp_clients.platform, "system", lambda: "Linux")
    for name in ("APPDATA", "XDG_CONFIG_HOME", "CODEX_HOME", "COPILOT_HOME", "CLINE_MCP_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def configure(home, monkeypatch):
    def run(client, server=SERVER):
        answers = iter([{"configure_ide": True}, {"ide_choice": client}])
        monkeypatch.setattr(setup_wizard, "prompt", lambda _questions: next(answers))
        setup_wizard._configure_ide({"mcpServers": {"CodeGraphContext": server}})

    return run


def written_files(home):
    return sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file())


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ─── New files ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "client,path,key,extra",
    [
        ("Cursor", ".cursor/mcp.json", "mcpServers", {"type": "stdio"}),
        ("Gemini CLI", ".gemini/settings.json", "mcpServers", {}),
        ("VS Code", ".copilot/mcp-config.json", "mcpServers", {"type": "stdio", "tools": ["*"]}),
        ("Windsurf", ".config/devin/mcp_config.json", "mcpServers", {}),
        ("Zed", ".config/zed/settings.json", "context_servers", {}),
        ("Claude code", ".claude.json", "mcpServers", {"type": "stdio"}),
        ("Cline", ".cline/data/settings/cline_mcp_settings.json", "mcpServers", {}),
        (
            "RooCode",
            ".config/Code/User/globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json",
            "mcpServers",
            {},
        ),
        ("Kiro", ".kiro/settings/mcp.json", "mcpServers", {}),
        ("Antigravity", ".gemini/config/mcp_config.json", "mcpServers", {}),
    ],
)
def test_json_client_gets_its_documented_file_and_entry(home, configure, client, path, key, extra):
    configure(client)
    assert written_files(home) == [path]
    assert json.loads((home / path).read_text()) == {key: {"CodeGraphContext": {**extra, **SERVER}}}


def test_codex_gets_toml_tables(home, configure):
    configure("ChatGPT Codex")
    assert written_files(home) == [".codex/config.toml"]
    text = (home / ".codex/config.toml").read_text(encoding="utf-8")
    assert text.startswith('[mcp_servers.CodeGraphContext]\ncommand = "/opt/bin/cgc"\nargs = ["mcp", "start"]\n')
    assert "\n[mcp_servers.CodeGraphContext.env]\n" in text
    assert tomllib.loads(text) == {"mcp_servers": {"CodeGraphContext": SERVER}}


def test_aider_has_no_mcp_support_so_nothing_is_written(home, configure, capsys):
    configure("Aider")
    assert written_files(home) == []
    assert "does not document any MCP support" in " ".join(capsys.readouterr().out.split())


def test_every_offered_client_is_handled(home, configure, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    offered = []

    def capture(questions):
        offered.extend(questions[0].get("choices", []))
        return {"configure_ide": True}

    monkeypatch.setattr(setup_wizard, "prompt", capture)
    setup_wizard._configure_ide({"mcpServers": {"CodeGraphContext": SERVER}})
    assert set(mcp_clients.MCP_CLIENTS) < set(offered)
    for client in offered:
        configure(client)


# ─── Paths ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "system,client,path",
    [
        ("Windows", "Cursor", ".cursor/mcp.json"),
        ("Windows", "ChatGPT Codex", ".codex/config.toml"),
        ("Windows", "Zed", "AppData/Roaming/Zed/settings.json"),
        ("Windows", "Windsurf", "AppData/Roaming/devin/mcp_config.json"),
        ("Darwin", "Zed", ".config/zed/settings.json"),
        ("Darwin", "Windsurf", ".config/devin/mcp_config.json"),
        (
            "Darwin",
            "RooCode",
            "Library/Application Support/Code/User/globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json",
        ),
    ],
)
def test_default_paths_on_other_systems(home, monkeypatch, system, client, path):
    monkeypatch.setattr(mcp_clients.platform, "system", lambda: system)
    assert mcp_clients.find_config_path(mcp_clients.MCP_CLIENTS[client]) == home / path


@pytest.mark.parametrize(
    "variable,client,filename",
    [
        ("CODEX_HOME", "ChatGPT Codex", "config.toml"),
        ("COPILOT_HOME", "VS Code", "mcp-config.json"),
        ("XDG_CONFIG_HOME", "Zed", "zed/settings.json"),
    ],
)
def test_documented_environment_overrides(home, tmp_path, monkeypatch, variable, client, filename):
    monkeypatch.setenv(variable, str(tmp_path / "custom"))
    assert mcp_clients.find_config_path(mcp_clients.MCP_CLIENTS[client]) == tmp_path / "custom" / filename


def test_older_location_is_used_only_until_the_current_one_exists(home):
    client = mcp_clients.MCP_CLIENTS["Cline"]
    old = write(
        home / ".config/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json", "{}"
    )
    assert mcp_clients.find_config_path(client) == old
    current = home / ".cline/data/settings/cline_mcp_settings.json"
    current.parent.mkdir(parents=True)
    assert mcp_clients.find_config_path(client) == current


# ─── Merging and repair ──────────────────────────────────────────────────────

@pytest.mark.parametrize("client", ["Cursor", "Gemini CLI", "Antigravity", "VS Code", "Kiro"])
def test_rejected_keys_are_repaired_and_other_settings_kept(home, configure, client):
    path = mcp_clients.find_config_path(mcp_clients.MCP_CLIENTS[client])
    write(path, json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}, "CodeGraphContext": OLD_ENTRY}}))
    configure(client)
    settings = json.loads(path.read_text())
    assert settings["theme"] == "dark"
    assert settings["mcpServers"]["other"] == {"command": "x"}
    assert settings["mcpServers"]["CodeGraphContext"] == {**mcp_clients.MCP_CLIENTS[client].extra, **SERVER}
    assert json.loads(path.with_suffix(".json.cgc-backup").read_text())["mcpServers"]["CodeGraphContext"] == OLD_ENTRY


def test_gemini_keeps_the_users_own_accepted_settings(home, configure):
    entry = {**OLD_ENTRY, "trust": True, "timeout": 9000, "autoApprove": []}
    path = write(home / ".gemini/settings.json", json.dumps({"mcpServers": {"CodeGraphContext": entry}}))
    configure("Gemini CLI")
    assert json.loads(path.read_text())["mcpServers"]["CodeGraphContext"] == {**SERVER, "trust": True, "timeout": 9000}


def test_jsonc_comments_do_not_lose_settings(home, configure):
    path = write(home / ".gemini/settings.json", '{\n  // mine\n  "theme": "GitHub", /* x */\n}')
    configure("Gemini CLI")
    assert json.loads(path.read_text()) == {"theme": "GitHub", "mcpServers": {"CodeGraphContext": SERVER}}
    assert "// mine" in (home / ".gemini/settings.json.cgc-backup").read_text()


def test_empty_file_is_filled_in(home, configure):
    path = write(home / ".gemini/config/mcp_config.json", "")
    configure("Antigravity")
    assert json.loads(path.read_text()) == {"mcpServers": {"CodeGraphContext": SERVER}}


@pytest.mark.parametrize("raw", ['{"mcpServers": ', '{"mcpServers": []}', "[]"])
def test_unusable_json_is_left_untouched(home, configure, raw):
    path = write(home / ".cursor/mcp.json", raw)
    configure("Cursor")
    assert path.read_text() == raw
    assert written_files(home) == [".cursor/mcp.json"]


CODEX_CONFIG = """\
# my codex settings
model = "o3"  # keep this

[mcp_servers.CodeGraphContext] # old
command = "cgc"
disabled = false
enabled = false
startup_timeout_sec = 30

[mcp_servers.CodeGraphContext.env]
STALE = "1"

[mcp_servers.CodeGraphContext.tools.find_code]
approval_mode = "approve"

# another server
[mcp_servers.other]
command = "x"
args = [
  "a",  # first
]
"""


def test_codex_replaces_only_its_own_tables(home, configure):
    path = write(home / ".codex/config.toml", CODEX_CONFIG)
    configure("ChatGPT Codex")
    text = path.read_text(encoding="utf-8")
    assert text.startswith('# my codex settings\nmodel = "o3"  # keep this\n\n[mcp_servers.CodeGraphContext]\n')
    assert text.endswith(CODEX_CONFIG[CODEX_CONFIG.index("\n# another server"):])
    assert tomllib.loads(text)["mcp_servers"]["CodeGraphContext"] == {
        **SERVER,
        "startup_timeout_sec": 30,
        "tools": {"find_code": {"approval_mode": "approve"}},
    }
    assert (home / ".codex/config.toml.cgc-backup").read_text() == CODEX_CONFIG

    configure("ChatGPT Codex")
    assert path.read_text(encoding="utf-8") == text


def test_codex_appends_to_an_existing_config(home, configure):
    original = 'model = "o3"\n\n[mcp_servers.CodeGraphContextDev]\ncommand = "dev"'
    path = write(home / ".codex/config.toml", original)
    configure("ChatGPT Codex")
    text = path.read_text(encoding="utf-8")
    assert text.startswith(original + "\n\n[mcp_servers.CodeGraphContext]\n")
    assert set(tomllib.loads(text)["mcp_servers"]) == {"CodeGraphContextDev", "CodeGraphContext"}


@pytest.mark.parametrize(
    "raw",
    [
        "model = ",
        '[mcp_servers]\nCodeGraphContext = { command = "cgc" }\n',
        'mcp_servers.CodeGraphContext.command = "cgc"\n',
        # Looks like our table, but is text inside another setting.
        'notes = """\n[mcp_servers.CodeGraphContext]\nx\n"""\n',
        "mcp_servers = 1\n",
    ],
)
def test_codex_config_that_cannot_be_edited_safely_is_left_untouched(home, configure, capsys, raw):
    path = write(home / ".codex/config.toml", raw)
    configure("ChatGPT Codex")
    assert path.read_text() == raw
    assert written_files(home) == [".codex/config.toml"]
    out = capsys.readouterr().out
    assert "Leaving it untouched" in out
    assert "[mcp_servers.CodeGraphContext]" in out


# ─── Reference file ──────────────────────────────────────────────────────────

def test_generated_mcp_json_has_only_common_keys(home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(setup_wizard, "_configure_ide", lambda _config: None)
    setup_wizard.configure_mcp_client()
    entry = json.loads((tmp_path / "mcp.json").read_text())["mcpServers"]["CodeGraphContext"]
    assert set(entry) == {"command", "args", "env"}


@pytest.mark.parametrize(
    "previous,kept",
    [
        ({"mcpServers": {"CodeGraphContext": {"tools": {"disabledTools": ["delete_repository"]}}}}, ["delete_repository"]),
        ({"mcpServers": {"CodeGraphContext": OLD_ENTRY}}, None),
        ({"mcpServers": {"CodeGraphContext": {"tools": ["*"]}}}, None),
        ([], None),
        (None, None),
    ],
)
def test_rerunning_setup_keeps_disabled_tools_out_of_client_files_only(home, tmp_path, monkeypatch, previous, kept):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / "mcp.json", "not json" if previous is None else json.dumps(previous))
    passed_on = []
    monkeypatch.setattr(setup_wizard, "_configure_ide", passed_on.append)
    setup_wizard.configure_mcp_client()
    entry = json.loads((tmp_path / "mcp.json").read_text())["mcpServers"]["CodeGraphContext"]
    assert entry.get("tools") == ({"disabledTools": kept} if kept else None)
    assert "tools" not in passed_on[0]["mcpServers"]["CodeGraphContext"]
