/**
 * MCP Config Generator — turns a client, database backend, OS and Python version
 * into the install command and client configuration for CodeGraphContext.
 *
 * Pure functions with no imports, so tests/mcp-config.test.mjs can run them directly.
 *
 * Sources to keep in sync:
 *  - backend defaults: src/codegraphcontext/core/backend_defaults.py
 *  - driver availability and extras: pyproject.toml
 *  - connection settings: src/codegraphcontext/core/database*.py
 *  - client files and links: each client's own docs (see `docsUrl`)
 */

export const SERVER_NAME = 'CodeGraphContext';
const SERVER_ARGS = ['mcp', 'start'];

// ─── Choices ─────────────────────────────────────────────────────────────────

export type ClientId =
  | 'claude-desktop' | 'claude-code' | 'cursor' | 'windsurf' | 'vscode' | 'cline' | 'codex' | 'gemini';
export type BackendId =
  | 'relate' | 'falkordb' | 'kuzudb' | 'ladybugdb' | 'falkordb-remote' | 'neo4j' | 'nornic';
export type OsId = 'macos' | 'linux' | 'windows';
export type PythonId = '3.10' | '3.12' | '3.14';

export const CLIENTS: { id: ClientId; label: string; docsUrl: string }[] = [
  { id: 'claude-desktop', label: 'Claude Desktop', docsUrl: 'https://modelcontextprotocol.io/docs/develop/connect-local-servers' },
  { id: 'claude-code', label: 'Claude Code', docsUrl: 'https://code.claude.com/docs/en/mcp' },
  { id: 'cursor', label: 'Cursor', docsUrl: 'https://cursor.com/docs/context/mcp' },
  { id: 'windsurf', label: 'Windsurf (Devin Desktop)', docsUrl: 'https://docs.devin.ai/desktop/devin-local/customizations' },
  { id: 'vscode', label: 'VS Code', docsUrl: 'https://code.visualstudio.com/docs/agents/reference/mcp-configuration' },
  { id: 'cline', label: 'Cline', docsUrl: 'https://docs.cline.bot/mcp/mcp-overview' },
  { id: 'codex', label: 'Codex', docsUrl: 'https://developers.openai.com/codex/mcp' },
  { id: 'gemini', label: 'Gemini CLI', docsUrl: 'https://geminicli.com/docs/tools/mcp-server' },
];

export const BACKENDS: { id: BackendId; label: string }[] = [
  { id: 'relate', label: 'Relate' },
  { id: 'falkordb', label: 'FalkorDB Lite' },
  { id: 'kuzudb', label: 'KuzuDB' },
  { id: 'ladybugdb', label: 'LadybugDB' },
  { id: 'falkordb-remote', label: 'FalkorDB Remote' },
  { id: 'neo4j', label: 'Neo4j' },
  { id: 'nornic', label: 'Nornic DB' },
];

export const OPERATING_SYSTEMS: { id: OsId; label: string }[] = [
  { id: 'macos', label: 'macOS' },
  { id: 'linux', label: 'Linux' },
  { id: 'windows', label: 'Windows' },
];

export const PYTHON_VERSIONS: { id: PythonId; label: string }[] = [
  { id: '3.10', label: '3.10 or 3.11' },
  { id: '3.12', label: '3.12 or 3.13' },
  { id: '3.14', label: '3.14' },
];

// ─── Backend rules ───────────────────────────────────────────────────────────

export function getDefaultBackend(os: OsId, python: PythonId): BackendId {
  return os === 'windows' || python === '3.10' ? 'relate' : 'falkordb';
}

/** Why a backend cannot run on this platform, or null when it can. */
export function getUnavailableReason(backend: BackendId, os: OsId, python: PythonId): string | null {
  if (backend === 'falkordb') {
    if (os === 'windows') return 'not available on Windows';
    if (python === '3.10') return 'needs Python 3.12+';
  }
  if (backend === 'kuzudb' && os !== 'linux' && python === '3.14') {
    return `needs Python 3.13 or older on ${os === 'macos' ? 'macOS' : 'Windows'}`;
  }
  return null;
}

export function getInstallCommand(backend: BackendId, os: OsId, python: PythonId): string {
  // Relate ships with the standard install only where it is the default.
  const needsRelateExtra = backend === 'relate' && getDefaultBackend(os, python) !== 'relate';
  return needsRelateExtra
    ? `pip install ${quoteArg('codegraphcontext[relate]', os)}`
    : 'pip install codegraphcontext';
}

/** Server backends need connection settings. Credentials are always placeholders. */
export function getServerEnv(backend: BackendId): Record<string, string> {
  const env: Record<string, string> = { DEFAULT_DATABASE: backend };
  switch (backend) {
    case 'falkordb-remote':
      return { ...env, FALKORDB_HOST: 'localhost', FALKORDB_PORT: '6379', FALKORDB_PASSWORD: 'YOUR_FALKORDB_PASSWORD' };
    case 'neo4j':
      return { ...env, NEO4J_URI: 'neo4j://localhost:7687', NEO4J_USERNAME: 'neo4j', NEO4J_PASSWORD: 'YOUR_NEO4J_PASSWORD' };
    case 'nornic':
      return { ...env, NORNIC_URI: 'bolt://localhost:7687', NORNIC_USERNAME: 'nornic', NORNIC_PASSWORD: 'YOUR_NORNIC_PASSWORD' };
    default:
      return env;
  }
}

function isServerBackend(backend: BackendId): boolean {
  return backend === 'falkordb-remote' || backend === 'neo4j' || backend === 'nornic';
}

// ─── Formatting ──────────────────────────────────────────────────────────────

function quoteArg(arg: string, os: OsId): string {
  if (/^[\w./:=@\\-]+$/.test(arg) && (os === 'windows' || !arg.includes('\\'))) return arg;
  return os === 'windows' ? `"${arg}"` : `'${arg.replace(/'/g, `'\\''`)}'`;
}

function toBase64Utf8(text: string): string {
  let binary = '';
  new TextEncoder().encode(text).forEach(byte => { binary += String.fromCharCode(byte); });
  return btoa(binary);
}

interface ServerEntry {
  type?: 'stdio';
  command: string;
  args: string[];
  env: Record<string, string>;
  tools?: string[];
}

function toToml(entry: ServerEntry): string {
  // JSON strings and string arrays are also valid TOML.
  return [
    `[mcp_servers.${SERVER_NAME}]`,
    `command = ${JSON.stringify(entry.command)}`,
    `args = [${entry.args.map(arg => JSON.stringify(arg)).join(', ')}]`,
    '',
    `[mcp_servers.${SERVER_NAME}.env]`,
    ...Object.entries(entry.env).map(([key, value]) => `${key} = ${JSON.stringify(value)}`),
  ].join('\n');
}

/** Copied paths often arrive wrapped in quotes, for example from Windows "Copy as path". */
function cleanCommandPath(path: string | undefined): string {
  return (path ?? '').trim().replace(/^(["'])(.*)\1$/, '$2').trim() || 'cgc';
}

// ─── Generator ───────────────────────────────────────────────────────────────

export interface McpConfigChoice {
  client: ClientId;
  backend: BackendId;
  os: OsId;
  python: PythonId;
  /** Full path to the cgc executable. Defaults to `cgc`, resolved from PATH. */
  commandPath?: string;
}

export interface ConfigFile {
  /** Set when a client has more than one possible destination. */
  title?: string;
  path: string;
  language: 'json' | 'toml';
  content: string;
}

export interface McpConfig {
  install: string;
  /** Alternative destinations: the user needs only one of them. */
  files: ConfigFile[];
  cli?: string;
  deeplink?: { label: string; url: string };
  /** Short hints. Text in backticks is code. */
  notes: string[];
}

function pick(os: OsId, macos: string, linux: string, windows: string): string {
  return os === 'macos' ? macos : os === 'linux' ? linux : windows;
}

function homePath(os: OsId, ...parts: string[]): string {
  return os === 'windows' ? ['%USERPROFILE%', ...parts].join('\\') : ['~', ...parts].join('/');
}

export function generateMcpConfig({ client, backend, os, python, commandPath }: McpConfigChoice): McpConfig {
  const command = cleanCommandPath(commandPath);
  const env = getServerEnv(backend);
  const entry: ServerEntry = { command, args: SERVER_ARGS, env };
  const stdioEntry: ServerEntry = { type: 'stdio', ...entry };

  const jsonFile = (path: string, server: ServerEntry = entry, key = 'mcpServers', title?: string): ConfigFile => ({
    title, path, language: 'json', content: JSON.stringify({ [key]: { [SERVER_NAME]: server } }, null, 2),
  });
  const launch = [command, ...SERVER_ARGS].map(arg => quoteArg(arg, os)).join(' ');
  const envFlags = (flag: string) =>
    Object.entries(env).map(([key, value]) => `${flag} ${quoteArg(`${key}=${value}`, os)}`).join(' ');

  const config: McpConfig = { install: getInstallCommand(backend, os, python), files: [], notes: [] };

  switch (client) {
    case 'claude-desktop':
      config.files = [jsonFile(pick(os,
        '~/Library/Application Support/Claude/claude_desktop_config.json',
        '~/.config/Claude/claude_desktop_config.json',
        '%APPDATA%\\Claude\\claude_desktop_config.json'))];
      config.notes.push('Open this file from Settings → Developer → Edit Config, then restart Claude Desktop.');
      break;

    case 'claude-code':
      // An option must sit between --env and the server name, which --env would otherwise consume.
      config.cli = `claude mcp add --scope user ${envFlags('--env')} --transport stdio ${SERVER_NAME} -- ${launch}`;
      config.files = [jsonFile(homePath(os, '.claude.json'), stdioEntry)];
      break;

    case 'cursor':
      config.files = [jsonFile(homePath(os, '.cursor', 'mcp.json'), stdioEntry)];
      config.deeplink = {
        label: 'Add to Cursor',
        url: `cursor://anysphere.cursor-deeplink/mcp/install?name=${SERVER_NAME}&config=${encodeURIComponent(toBase64Utf8(JSON.stringify(stdioEntry)))}`,
      };
      config.notes.push('For one project only, use `.cursor/mcp.json` in that project.');
      break;

    case 'windsurf':
      config.files = [jsonFile(pick(os,
        '~/.config/devin/mcp_config.json',
        '~/.config/devin/mcp_config.json',
        '%APPDATA%\\devin\\mcp_config.json'))];
      config.notes.push('Windsurf is now Devin Desktop and reads this file. On an older version, open the MCP config from its settings and paste the same JSON.');
      break;

    case 'vscode':
      config.files = [
        jsonFile(homePath(os, '.copilot', 'mcp-config.json'), { ...stdioEntry, tools: ['*'] }, 'mcpServers', 'Copilot, all workspaces'),
        jsonFile(os === 'windows' ? '.vscode\\mcp.json' : '.vscode/mcp.json', stdioEntry, 'servers', 'Editor-managed, one workspace'),
      ];
      config.deeplink = {
        label: 'Add to VS Code',
        url: `vscode:mcp/install?${encodeURIComponent(JSON.stringify({ name: SERVER_NAME, ...stdioEntry }))}`,
      };
      config.notes.push('VS Code recommends the Copilot file for new setups. The button and `.vscode/mcp.json` use the older editor-managed format, which needs `servers` instead of `mcpServers`.');
      break;

    case 'cline':
      // The VS Code extension and the Cline CLI have shared this file since June 2026 (cline/cline#11818).
      config.files = [jsonFile(homePath(os, '.cline', 'data', 'settings', 'cline_mcp_settings.json'))];
      config.notes.push('The Cline extension and the Cline CLI both read this file. In older extension versions, open the right file from Cline → MCP Servers → Configure → Configure MCP Servers.');
      break;

    case 'codex':
      config.cli = `codex mcp add ${SERVER_NAME} ${envFlags('--env')} -- ${launch}`;
      config.files = [{ path: homePath(os, '.codex', 'config.toml'), language: 'toml', content: toToml(entry) }];
      break;

    case 'gemini':
      config.cli = `gemini mcp add --scope user ${envFlags('-e')} ${SERVER_NAME} ${launch}`;
      config.files = [jsonFile(homePath(os, '.gemini', 'settings.json'))];
      break;
  }

  if (command.startsWith('~')) {
    config.notes.unshift('Replace `~` with your full home folder path. MCP clients do not expand it.');
  }
  if (isServerBackend(backend)) {
    config.notes.push('Replace the connection placeholders with your own values, and keep this file out of source control.');
    if (backend === 'falkordb-remote') config.notes.push('Remove `FALKORDB_PASSWORD` if your server has no password.');
  } else if (backend !== getDefaultBackend(os, python)) {
    config.notes.push(`Also using CGC in a terminal? Run \`cgc config db ${backend}\` so both use the same graph.`);
  }
  return config;
}
