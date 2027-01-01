# Model Context Protocol Setup

CGC exposes graph search, analysis, indexing, and management tools through MCP. For local clients, use the stdio launch command `cgc mcp start`. For a network client, use the [HTTP gateway](../reference/api.md).

## Automated setup

Install CGC in the environment where the client will run it, then launch:

```bash
cgc mcp setup
```

The wizard generates a reference `mcp.json` in the current directory and offers client configuration for its supported integrations. Review the generated command, environment, database choice, and destination. Client formats change independently of CGC; if the installed client does not recognize the generated entry, use its current vendor instructions below.

The wizard adds CGC to the user-level file each client documents:

| Client | File written by the wizard |
| --- | --- |
| VS Code (Copilot) | `~/.copilot/mcp-config.json`, or `$COPILOT_HOME/mcp-config.json` |
| Cursor | `~/.cursor/mcp.json` |
| Windsurf (Devin Desktop) | `~/.config/devin/mcp_config.json`; `%APPDATA%\devin\mcp_config.json` on Windows |
| Zed | `~/.config/zed/settings.json`; `%APPDATA%\Zed\settings.json` on Windows |
| Claude Code | `~/.claude.json` |
| Gemini CLI | `~/.gemini/settings.json` |
| Codex | `~/.codex/config.toml`, or `$CODEX_HOME/config.toml` |
| Cline | `~/.cline/data/settings/cline_mcp_settings.json`, or `$CLINE_MCP_SETTINGS_PATH` |
| Roo Code | `mcp_settings.json` in the extension's VS Code storage |
| Kiro | `~/.kiro/settings/mcp.json` |
| Antigravity | `~/.gemini/config/mcp_config.json` |

If only an older Windsurf (`~/.codeium/windsurf/`) or Cline (VS Code storage) location exists, the wizard uses that one. Aider does not document MCP support, so the wizard writes nothing for it.

Other settings in the file are kept, and the previous version is saved next to it with a `.cgc-backup` suffix. An existing CodeGraphContext entry is rewritten with only the keys that client accepts. Comments survive in Codex's TOML file; JSON files lose them, except in the backup. A file that cannot be edited safely is left untouched.

The generated file can contain database credentials copied into its `env` object. Keep it out of source control when it contains private configuration. An embedded database does not require Neo4j credentials.

## Local launch configuration

For clients that use an `mcpServers` object, such as Cursor and Claude Desktop, merge this entry into the existing client configuration:

```json
{
  "mcpServers": {
    "CodeGraphContext": {
      "command": "cgc",
      "args": ["mcp", "start"]
    }
  }
}
```

Use the absolute path to `cgc` if the client does not inherit your shell's `PATH`. For a virtual environment, this is its `bin/cgc` on Unix or `Scripts/cgc.exe` on Windows. A `pipx` installation also exposes a `cgc` executable; it does not require adding a `pipx run` wrapper or unrelated server credentials.

For execution through uv, the server entry can instead use:

```json
{
  "mcpServers": {
    "CodeGraphContext": {
      "command": "uvx",
      "args": ["codegraphcontext", "mcp", "start"]
    }
  }
}
```

The client normally starts and owns the process. Running another `cgc mcp start` in a terminal starts a separate server; it does not connect that terminal to the client's session and can contend for the same embedded store.

## Client destinations

| Client | Configuration guidance |
| --- | --- |
| Cursor | Project `.cursor/mcp.json` or user `~/.cursor/mcp.json`; uses `mcpServers`. See [Cursor's MCP guide](https://cursor.com/guides/coding-agent-mcp). |
| Claude Desktop | Open the app's developer MCP configuration and add the local server entry. Use the app's configuration destination and restart/reload it after editing. |
| VS Code | Use **MCP: Add Server** and select a stdio command. Current Copilot and editor-managed configurations have different destinations and schemas; see the [configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration). |
| Codex | User `~/.codex/config.toml`; uses `[mcp_servers.<name>]` tables. `codex mcp add CodeGraphContext -- cgc mcp start` writes the same entry. See [Codex MCP](https://developers.openai.com/codex/mcp). |
| Gemini CLI | User `~/.gemini/settings.json`; uses `mcpServers`. It refuses to start when an entry has unknown keys such as `disabled` or `alwaysAllow`. See [Gemini CLI MCP servers](https://geminicli.com/docs/tools/mcp-server). |
| Antigravity | User `~/.gemini/config/mcp_config.json`; uses `mcpServers`. See [Antigravity MCP](https://antigravity.google/docs/mcp). |
| OpenCode | Add a local server with `opencode mcp add CodeGraphContext -- cgc mcp start`. Current configuration uses `mcp.servers` and a command array; see [OpenCode MCP servers](https://opencode.ai/docs/mcp-servers). |
| Other clients | Configure a local stdio server whose executable is `cgc` and arguments are `mcp`, `start`, using that client's schema. |

For VS Code's **editor-managed** `.vscode/mcp.json` format, the entry is:

```json
{
  "servers": {
    "CodeGraphContext": {
      "type": "stdio",
      "command": "cgc",
      "args": ["mcp", "start"]
    }
  }
}
```

Do not place this `servers` object into a client expecting `mcpServers`. VS Code's current portable Copilot configuration uses `mcpServers`; the vendor reference explains which file the active harness reads.

## Verify connectivity

Reload the client's MCP connection and inspect its tool list. The connected server's `tools/list` is authoritative. The [generated catalog](../reference/mcp-catalog.md) documents the source registry without relying on a manually maintained tool count.

A useful first session is:

1. Call `add_code_to_graph` with an absolute `repo_path` accessible to the server.
2. Poll `check_job_status` until the job completes or fails.
3. Call `find_code` for a known symbol in that repository.
4. Call `analyze_code_relationships` for a known caller or call chain, checking the returned source paths.

See [MCP workflows](../reference/mcp.md) and the [cookbook](../cookbook.md) for exact arguments. Repository filtering and database-context selection are different: `repo_path` filters the active store; `switch_context` changes stores.

## Troubleshooting

- **Executable missing:** run `command -v cgc` on Unix or `where cgc` in Windows Command Prompt, then use that absolute executable path.
- **Server exits:** run `cgc mcp start` manually to inspect startup errors. A healthy stdio server waits for protocol input; it does not open a chat interface.
- **No tools or wrong arguments:** inspect client logs, disabled-tool settings, and the installed server's `tools/list`.
- **No data:** check the selected backend/context and wait for indexing completion. See [configuration](../reference/config.md) and [process ownership](../reference/mcp-operating-notes.md#memory-response-limits-and-ownership).
