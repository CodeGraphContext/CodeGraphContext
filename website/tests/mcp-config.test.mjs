import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

// Use the existing TypeScript dependency so these tests also run on Node 20.
const source = await readFile(new URL('../src/lib/mcp-config.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
});
const {
  BACKENDS, CLIENTS, OPERATING_SYSTEMS, PYTHON_VERSIONS, SERVER_NAME,
  generateMcpConfig, getDefaultBackend, getInstallCommand, getServerEnv, getUnavailableReason,
} = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

const ids = (list) => list.map(({ id }) => id);
const combinations = ids(CLIENTS).flatMap(client => ids(BACKENDS).flatMap(backend =>
  ids(OPERATING_SYSTEMS).flatMap(os => ids(PYTHON_VERSIONS).map(python => ({ client, backend, os, python })))));

/** Parses the TOML subset the generator emits: tables plus JSON-compatible values. */
function parseToml(text) {
  const root = {};
  let table = root;
  for (const line of text.split('\n').filter(Boolean)) {
    const header = line.match(/^\[([\w.-]+)\]$/);
    if (header) {
      table = header[1].split('.').reduce((node, key) => (node[key] ??= {}), root);
      continue;
    }
    const pair = line.match(/^(\w+) = (.+)$/);
    assert.ok(pair, `unexpected TOML line: ${line}`);
    table[pair[1]] = JSON.parse(pair[2]);
  }
  return root;
}

function readServer(file) {
  const parsed = file.language === 'toml' ? parseToml(file.content) : JSON.parse(file.content);
  const [key, ...rest] = Object.keys(parsed);
  assert.deepEqual(rest, []);
  assert.deepEqual(Object.keys(parsed[key]), [SERVER_NAME]);
  return { key, server: parsed[key][SERVER_NAME] };
}

function readDeeplink(url) {
  if (url.startsWith('vscode:mcp/install?')) {
    const { name, ...server } = JSON.parse(decodeURIComponent(url.slice('vscode:mcp/install?'.length)));
    return { name, server };
  }
  const { protocol, host, pathname, searchParams } = new URL(url);
  assert.equal(`${protocol}//${host}${pathname}`, 'cursor://anysphere.cursor-deeplink/mcp/install');
  return {
    name: searchParams.get('name'),
    server: JSON.parse(Buffer.from(searchParams.get('config'), 'base64').toString('utf8')),
  };
}

test('every combination yields parseable configuration for the chosen backend', () => {
  assert.equal(combinations.length, 8 * 7 * 3 * 3);
  for (const choice of combinations) {
    const config = generateMcpConfig(choice);
    assert.ok(config.files.length > 0);
    assert.doesNotMatch(JSON.stringify(config), /undefined|null|NaN|\[object/, JSON.stringify(choice));
    for (const file of config.files) {
      const { server } = readServer(file);
      assert.equal(server.command, 'cgc');
      assert.deepEqual(server.args, ['mcp', 'start']);
      assert.deepEqual(server.env, getServerEnv(choice.backend));
      assert.equal(server.env.DEFAULT_DATABASE, choice.backend);
      assert.equal(/%|\\/.test(file.path), choice.os === 'windows', file.path);
      assert.doesNotMatch(file.path, choice.os === 'windows' ? /\// : /\\/);
    }
  }
});

test('each client gets its own schema', () => {
  const keys = Object.fromEntries(ids(CLIENTS).map(client => [
    client,
    generateMcpConfig({ client, backend: 'relate', os: 'linux', python: '3.10' }).files.map(file => [file.path, readServer(file).key]),
  ]));
  assert.deepEqual(keys.vscode, [['~/.copilot/mcp-config.json', 'mcpServers'], ['.vscode/mcp.json', 'servers']]);
  assert.deepEqual(keys.codex, [['~/.codex/config.toml', 'mcp_servers']]);
  for (const client of ['claude-desktop', 'claude-code', 'cursor', 'windsurf', 'cline', 'gemini']) {
    assert.equal(keys[client][0][1], 'mcpServers');
  }
});

test('entries contain only fields the clients accept', () => {
  // Gemini CLI rejects its whole settings file when a server has unrecognized keys.
  const allowed = { gemini: ['command', 'args', 'env'], vscode: ['type', 'command', 'args', 'env', 'tools'] };
  for (const choice of combinations) {
    for (const file of generateMcpConfig(choice).files) {
      for (const key of Object.keys(readServer(file).server)) {
        assert.ok((allowed[choice.client] ?? ['type', 'command', 'args', 'env']).includes(key), `${choice.client}: ${key}`);
      }
    }
  }
});

test('default backends match the README table', () => {
  const table = Object.fromEntries(ids(OPERATING_SYSTEMS).map(os => [os, ids(PYTHON_VERSIONS).map(python => getDefaultBackend(os, python))]));
  assert.deepEqual(table, {
    macos: ['relate', 'falkordb', 'falkordb'],
    linux: ['relate', 'falkordb', 'falkordb'],
    windows: ['relate', 'relate', 'relate'],
  });
});

test('only backends without a driver for the platform are unavailable', () => {
  const unavailable = ids(BACKENDS).flatMap(backend => ids(OPERATING_SYSTEMS).flatMap(os =>
    ids(PYTHON_VERSIONS).filter(python => getUnavailableReason(backend, os, python)).map(python => `${backend} ${os} ${python}`)));
  assert.deepEqual(unavailable, [
    'falkordb macos 3.10', 'falkordb linux 3.10',
    'falkordb windows 3.10', 'falkordb windows 3.12', 'falkordb windows 3.14',
    'kuzudb macos 3.14', 'kuzudb windows 3.14',
  ]);
  for (const os of ids(OPERATING_SYSTEMS)) {
    for (const python of ids(PYTHON_VERSIONS)) {
      assert.equal(getUnavailableReason(getDefaultBackend(os, python), os, python), null);
    }
  }
});

test('the relate extra is requested only where the standard install omits it', () => {
  assert.equal(getInstallCommand('relate', 'linux', '3.12'), "pip install 'codegraphcontext[relate]'");
  assert.equal(getInstallCommand('relate', 'macos', '3.14'), "pip install 'codegraphcontext[relate]'");
  assert.equal(getInstallCommand('relate', 'linux', '3.10'), 'pip install codegraphcontext');
  assert.equal(getInstallCommand('relate', 'windows', '3.14'), 'pip install codegraphcontext');
  assert.equal(getInstallCommand('kuzudb', 'linux', '3.12'), 'pip install codegraphcontext');
});

test('deeplinks decode to the same server as the config file', () => {
  const paths = [undefined, '/Users/José/my envs/cgc', 'C:\\Users\\Ana\\venv\\Scripts\\cgc.exe'];
  for (const choice of combinations) {
    for (const commandPath of paths) {
      const { deeplink, files } = generateMcpConfig({ ...choice, commandPath });
      assert.equal(Boolean(deeplink), ['cursor', 'vscode'].includes(choice.client));
      if (!deeplink) continue;
      const { name, server } = readDeeplink(deeplink.url);
      assert.equal(name, SERVER_NAME);
      assert.deepEqual(server, readServer(files.at(-1)).server);
    }
  }
});

test('CLI commands match each client\'s documented syntax', () => {
  const choice = { backend: 'neo4j', os: 'linux', python: '3.12' };
  const env = (flag) => ['DEFAULT_DATABASE=neo4j', 'NEO4J_URI=neo4j://localhost:7687', 'NEO4J_USERNAME=neo4j', 'NEO4J_PASSWORD=YOUR_NEO4J_PASSWORD']
    .map(pair => `${flag} ${pair}`).join(' ');
  assert.equal(generateMcpConfig({ ...choice, client: 'codex' }).cli,
    `codex mcp add CodeGraphContext ${env('--env')} -- cgc mcp start`);
  assert.equal(generateMcpConfig({ ...choice, client: 'claude-code' }).cli,
    `claude mcp add --scope user ${env('--env')} --transport stdio CodeGraphContext -- cgc mcp start`);
  assert.equal(generateMcpConfig({ ...choice, client: 'gemini' }).cli,
    `gemini mcp add --scope user ${env('-e')} CodeGraphContext cgc mcp start`);
});

test('a custom cgc path is escaped for files and quoted for shells', () => {
  const windows = generateMcpConfig({
    client: 'codex', backend: 'relate', os: 'windows', python: '3.12',
    commandPath: ' "C:\\Program Files\\Python312\\Scripts\\cgc.exe" ',
  });
  assert.equal(readServer(windows.files[0]).server.command, 'C:\\Program Files\\Python312\\Scripts\\cgc.exe');
  assert.match(windows.cli, / -- "C:\\Program Files\\Python312\\Scripts\\cgc\.exe" mcp start$/);

  const mac = generateMcpConfig({
    client: 'gemini', backend: 'relate', os: 'macos', python: '3.10', commandPath: "/Users/o'neil/my env/bin/cgc",
  });
  assert.equal(readServer(mac.files[0]).server.command, "/Users/o'neil/my env/bin/cgc");
  assert.ok(mac.cli.endsWith(`'/Users/o'\\''neil/my env/bin/cgc' mcp start`));

  const blank = generateMcpConfig({ client: 'gemini', backend: 'relate', os: 'macos', python: '3.10', commandPath: '  ' });
  assert.equal(readServer(blank.files[0]).server.command, 'cgc');

  const tilde = generateMcpConfig({ client: 'cursor', backend: 'relate', os: 'macos', python: '3.10', commandPath: '~/bin/cgc' });
  assert.match(tilde.notes[0], /full home folder path/);
});

test('server backends use placeholders and warn about them', () => {
  for (const choice of combinations) {
    const { files, notes } = generateMcpConfig(choice);
    const isServer = ['falkordb-remote', 'neo4j', 'nornic'].includes(choice.backend);
    assert.equal(notes.some(note => note.includes('placeholders')), isServer);
    const passwords = Object.entries(readServer(files[0]).server.env).filter(([key]) => key.endsWith('PASSWORD'));
    assert.equal(passwords.length, isServer ? 1 : 0);
    for (const [, value] of passwords) assert.match(value, /^YOUR_/);
  }
});

test('Cline gets the settings file its extension and CLI share', () => {
  const paths = ids(OPERATING_SYSTEMS).map(os =>
    generateMcpConfig({ client: 'cline', backend: 'kuzudb', os, python: '3.12' }).files.map(file => file.path));
  for (const [path, ...others] of paths) {
    assert.deepEqual(others, []);
    assert.match(path.replaceAll('\\', '/'), /\/\.cline\/data\/settings\/cline_mcp_settings\.json$/);
  }
});
