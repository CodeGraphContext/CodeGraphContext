import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

async function loadEmbedLib() {
  try {
    return await import('../src/lib/embed.ts');
  } catch {
    const { default: ts } = await import('typescript');
    const source = await readFile(new URL('../src/lib/embed.ts', import.meta.url), 'utf8');
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
    });
    return await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
  }
}

const {
  EMBED_PRESETS,
  DEFAULT_EMBED_MAX_NODES,
  MIN_EMBED_MAX_NODES,
  MAX_EMBED_MAX_NODES,
  validateSafeUrl,
  parseEmbedParams,
  buildEmbedPath,
  buildEmbedUrl,
  buildFullExploreUrl,
  buildEmbedSnippets,
} = await loadEmbedLib();

test('EMBED_PRESETS exposes compact, standard, wide, and tall sizes', () => {
  const ids = EMBED_PRESETS.map((p) => p.id);
  assert.deepEqual(ids, ['compact', 'standard', 'wide', 'tall']);
  const byId = Object.fromEntries(EMBED_PRESETS.map((p) => [p.id, p]));
  assert.equal(byId.compact.width, '640');
  assert.equal(byId.compact.height, '400');
  assert.equal(byId.standard.width, '800');
  assert.equal(byId.standard.height, '500');
  assert.equal(byId.wide.width, '100%');
  assert.equal(byId.wide.height, '540');
  assert.equal(byId.tall.width, '100%');
  assert.equal(byId.tall.height, '680');
});

test('validateSafeUrl accepts http(s) and relative paths and rejects dangerous schemes', () => {
  assert.equal(validateSafeUrl('https://example.com/graph.json'), 'https://example.com/graph.json');
  assert.equal(validateSafeUrl('http://localhost:8080/bundle.cgc'), 'http://localhost:8080/bundle.cgc');
  assert.equal(validateSafeUrl('/bundles/demo.json'), '/bundles/demo.json');
  assert.equal(validateSafeUrl('./demo.json'), './demo.json');
  assert.equal(validateSafeUrl('../demo.json'), '../demo.json');

  assert.equal(validateSafeUrl('javascript:alert(1)'), undefined);
  assert.equal(validateSafeUrl('  JaVaScRiPt:alert(1)'), undefined);
  assert.equal(validateSafeUrl('data:text/html,<script>alert(1)</script>'), undefined);
  assert.equal(validateSafeUrl('vbscript:msgbox(1)'), undefined);
  assert.equal(validateSafeUrl('file:///etc/passwd'), undefined);
  assert.equal(validateSafeUrl('//evil.com/bundle.json'), undefined);
  assert.equal(validateSafeUrl('https://example.com/a\nb.json'), undefined);
  assert.equal(validateSafeUrl(''), undefined);
  assert.equal(validateSafeUrl(null), undefined);
});

test('parseEmbedParams returns defaults and safely parses overrides', () => {
  const defaults = parseEmbedParams('');
  assert.deepEqual(defaults, {
    theme: 'dark',
    layout: '2d',
    hideHeader: false,
    showLabels: false,
    maxNodes: DEFAULT_EMBED_MAX_NODES,
  });

  const parsed = parseEmbedParams(
    new URLSearchParams({
      theme: 'light',
      layout: '3D',
      branch: 'feature/embed',
      bundle_url: 'https://cdn.example.com/graph.json',
      hideHeader: '1',
      showLabels: 'true',
      maxNodes: '1200',
    }),
  );
  assert.deepEqual(parsed, {
    theme: 'light',
    layout: '3d',
    branch: 'feature/embed',
    bundleUrl: 'https://cdn.example.com/graph.json',
    hideHeader: true,
    showLabels: true,
    maxNodes: 1200,
  });

  const sanitized = parseEmbedParams({
    theme: 'sepia',
    layout: 'hex',
    bundle_url: 'javascript:alert(1)',
    hideHeader: 'yes',
    showLabels: '0',
    maxNodes: '999999',
  });
  assert.equal(sanitized.theme, 'dark');
  assert.equal(sanitized.layout, '2d');
  assert.equal(sanitized.bundleUrl, undefined);
  assert.equal(sanitized.hideHeader, true);
  assert.equal(sanitized.showLabels, false);
  assert.equal(sanitized.maxNodes, MAX_EMBED_MAX_NODES);

  assert.equal(parseEmbedParams('maxNodes=5').maxNodes, MIN_EMBED_MAX_NODES);
});

test('buildEmbedPath and buildEmbedUrl emit only non-default query params', () => {
  assert.equal(
    buildEmbedPath({ owner: 'facebook', repo: 'react', theme: 'dark', layout: '2d' }),
    '/embed/facebook/react',
  );
  assert.equal(
    buildEmbedUrl({ owner: 'facebook', repo: 'react', theme: 'dark', layout: '2d' }),
    'https://cgc.codes/embed/facebook/react',
  );

  const customUrl = buildEmbedUrl(
    {
      owner: 'group/sub',
      repo: 'demo',
      provider: 'gitlab',
      theme: 'light',
      layout: '3d',
      branch: 'develop',
      bundleUrl: 'https://example.com/demo.cgc',
      hideHeader: true,
      showLabels: true,
      maxNodes: 900,
    },
    'https://preview.cgc.codes///',
  );
  assert.equal(
    customUrl,
    'https://preview.cgc.codes/embed/gitlab/group/sub/demo?theme=light&layout=3d&branch=develop&bundle_url=https%3A%2F%2Fexample.com%2Fdemo.cgc&hideHeader=1&showLabels=1&maxNodes=900',
  );

  // Dangerous bundle URLs are dropped
  assert.equal(
    buildEmbedUrl({ owner: 'acme', repo: 'app', bundleUrl: 'data:text/html,hi' }),
    'https://cgc.codes/embed/acme/app',
  );
});

test('buildFullExploreUrl builds GitHub and GitLab explorer links', () => {
  assert.equal(
    buildFullExploreUrl({ owner: 'CodeGraphContext', repo: 'CodeGraphContext' }),
    'https://cgc.codes/CodeGraphContext/CodeGraphContext',
  );
  assert.equal(
    buildFullExploreUrl({ owner: 'org/team', repo: 'svc', provider: 'gitlab' }),
    'https://cgc.codes/gitlab/org/team/svc',
  );
});

test('buildEmbedSnippets produces iframe, markdown, mdx, htmlCard, and direct url', () => {
  const snippets = buildEmbedSnippets({
    owner: 'acme',
    repo: 'widget',
    theme: 'light',
    layout: '3d',
    width: '100%',
    height: '540',
    showLabels: true,
  });

  assert.equal(snippets.url, 'https://cgc.codes/embed/acme/widget?theme=light&layout=3d&showLabels=1');

  assert.match(snippets.iframe, /<iframe[\s\S]*title="acme\/widget — Interactive Code Graph"[\s\S]*loading="lazy"[\s\S]*allow="fullscreen"/);
  assert.match(snippets.iframe, /width="100%"/);
  assert.match(snippets.iframe, /height="540"/);
  assert.match(snippets.iframe, /border-radius:\s*12px/);

  assert.match(snippets.markdown, /GitHub strips <iframe> tags/);
  assert.match(snippets.markdown, /https:\/\/cgc\.codes\/acme\/widget/);

  assert.match(snippets.mdx, /allowFullScreen/);
  assert.match(snippets.mdx, /height: "540px"/);
  assert.match(snippets.mdx, /borderRadius: "12px"/);

  assert.match(snippets.htmlCard, /<figure[\s\S]*<figcaption[\s\S]*Explore full graph/);
  assert.match(snippets.htmlCard, /target="_blank" rel="noopener noreferrer"/);
});

test('buildEmbedSnippets escapes HTML attribute special characters', () => {
  const snippets = buildEmbedSnippets({
    owner: 'acme',
    repo: 'app" onclick="alert(1)',
    branch: 'v1"><script>',
  });
  assert.doesNotMatch(snippets.iframe, /" onclick="alert\(1\)/);
  assert.doesNotMatch(snippets.iframe, /<script>/);
  assert.match(snippets.iframe, /&quot;/);
});
