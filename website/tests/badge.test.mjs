import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

async function loadTsModule(relativePath) {
  try {
    return await import(relativePath);
  } catch {
    const { default: ts } = await import('typescript');
    const source = await readFile(new URL(relativePath, import.meta.url), 'utf8');
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
    });
    return await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
  }
}

const badgeLib = await loadTsModule('../src/lib/badge.ts');
const badgeApi = await loadTsModule('../api/badge.ts');

const {
  escapeXml,
  measureTextWidth,
  renderBadgeSvg,
  buildBadgeUrl,
  buildBadgeTargetUrl,
  buildBadgeSnippets,
} = badgeLib;

const { default: handler, __resetManifestCacheForTests } = badgeApi;

function createMockRes() {
  const headers = new Map();
  let statusCode = 200;
  let body = '';
  return {
    setHeader(name, value) {
      headers.set(name.toLowerCase(), value);
    },
    getHeader(name) {
      return headers.get(name.toLowerCase());
    },
    status(code) {
      statusCode = code;
      return this;
    },
    send(payload) {
      body = payload;
      return this;
    },
    end() {
      return this;
    },
    get statusCode() {
      return statusCode;
    },
    get body() {
      return body;
    },
  };
}

test('escapeXml escapes all XML special characters', () => {
  assert.equal(
    escapeXml('<script attr="x">&\'test\'</script>'),
    '&lt;script attr=&quot;x&quot;&gt;&amp;&apos;test&apos;&lt;/script&gt;',
  );
  assert.equal(escapeXml('plain text 123'), 'plain text 123');
});

test('measureTextWidth is deterministic and scales with text and uppercase mode', () => {
  assert.equal(measureTextWidth('', 11), 0);
  const shortWidth = measureTextWidth('hi', 11);
  const longWidth = measureTextWidth('Code Graph', 11);
  const upperWidth = measureTextWidth('Code Graph', 10, true);
  assert.ok(shortWidth > 0);
  assert.ok(longWidth > shortWidth);
  assert.ok(upperWidth > 0);
  assert.equal(measureTextWidth('Code Graph', 11), longWidth);
});

test('renderBadgeSvg renders valid SVGs for all styles and themes', () => {
  const styles = ['flat', 'flat-square', 'for-the-badge'];
  const themes = ['purple', 'dark', 'light', 'cyan'];

  for (const style of styles) {
    for (const theme of themes) {
      const svg = renderBadgeSvg({
        label: 'Code Graph',
        message: 'indexed · a1b2c3d',
        style,
        theme,
      });
      assert.ok(svg.startsWith('<svg '), `expected svg start for ${style}/${theme}`);
      assert.ok(svg.endsWith('</svg>'), `expected svg end for ${style}/${theme}`);
      assert.ok(svg.includes('role="img"'));
      assert.ok(svg.includes('<title>Code Graph: indexed · a1b2c3d</title>'));

      const expectedHeight = style === 'for-the-badge' ? 'height="28"' : 'height="20"';
      assert.ok(svg.includes(expectedHeight), `wrong height for ${style}`);

      if (style === 'for-the-badge') {
        assert.ok(svg.includes('CODE GRAPH'));
        assert.ok(svg.includes('INDEXED · A1B2C3D'));
      } else {
        assert.ok(svg.includes('Code Graph'));
        assert.ok(svg.includes('indexed · a1b2c3d'));
      }

      if (style === 'flat') {
        assert.ok(svg.includes('linearGradient'));
        assert.ok(svg.includes('clipPath'));
      }
      if (theme === 'light') {
        assert.ok(svg.includes('stroke="#d1d5db"'));
      }
    }
  }
});

test('renderBadgeSvg escapes XSS payloads and supports custom messageColor', () => {
  const svg = renderBadgeSvg({
    label: '<img src=x onerror="alert(1)">',
    message: "a & b <script>'x'</script>",
    style: 'flat-square',
    theme: 'purple',
    messageColor: '#b91c1c',
  });
  assert.ok(!svg.includes('<script>'));
  assert.ok(!svg.includes('<img '));
  assert.ok(svg.includes('&lt;img src=x onerror=&quot;alert(1)&quot;&gt;'));
  assert.ok(svg.includes('a &amp; b &lt;script&gt;&apos;x&apos;&lt;/script&gt;'));
  assert.ok(svg.includes('fill="#b91c1c"'));
});

test('buildBadgeUrl omits default query params and includes non-default options', () => {
  assert.equal(
    buildBadgeUrl({ owner: 'CodeGraphContext', repo: 'CodeGraphContext' }),
    'https://cgc.codes/badge/CodeGraphContext/CodeGraphContext.svg',
  );

  assert.equal(
    buildBadgeUrl(
      {
        owner: 'acme',
        repo: 'demo.svg',
        branch: 'main',
        style: 'for-the-badge',
        theme: 'cyan',
        label: 'Graph',
        metric: 'size',
      },
      'https://example.com///',
    ),
    'https://example.com/badge/acme/demo.svg?branch=main&style=for-the-badge&theme=cyan&label=Graph&metric=size',
  );
});

test('buildBadgeUrl and buildBadgeTargetUrl handle GitHub and GitLab repos', () => {
  assert.equal(
    buildBadgeTargetUrl({ owner: 'acme', repo: 'demo' }),
    'https://cgc.codes/acme/demo',
  );
  assert.equal(
    buildBadgeTargetUrl({ owner: 'gitlab-org', repo: 'gitlab', provider: 'gitlab' }),
    'https://cgc.codes/gitlab/gitlab-org/gitlab',
  );
  assert.equal(
    buildBadgeUrl({ owner: 'gitlab-org', repo: 'gitlab', provider: 'gitlab' }),
    'https://cgc.codes/badge/gitlab-org/gitlab.svg?provider=gitlab',
  );
  assert.equal(
    buildBadgeUrl({ owner: 'group/sub', repo: 'demo', provider: 'gitlab' }),
    'https://cgc.codes/api/badge?owner=group%2Fsub&repo=demo&provider=gitlab',
  );
  assert.equal(
    buildBadgeTargetUrl({ owner: 'group/sub', repo: 'demo', provider: 'gitlab' }),
    'https://cgc.codes/gitlab/group/sub/demo',
  );
});

test('buildBadgeSnippets generates Markdown, HTML, reST, AsciiDoc, and URL', () => {
  const snippets = buildBadgeSnippets({
    owner: 'acme',
    repo: 'demo',
    label: 'Code & Graph',
    theme: 'dark',
  });

  assert.equal(snippets.url, 'https://cgc.codes/badge/acme/demo.svg?theme=dark&label=Code+%26+Graph');
  assert.equal(
    snippets.markdown,
    `[![Code & Graph — acme/demo](${snippets.url})](https://cgc.codes/acme/demo)`,
  );
  assert.ok(snippets.html.includes('alt="Code &amp; Graph — acme/demo"'));
  assert.ok(snippets.html.includes('&amp;label=Code+%26+Graph'));
  assert.ok(snippets.rst.includes(`.. image:: ${snippets.url}`));
  assert.ok(snippets.rst.includes(':target: https://cgc.codes/acme/demo'));
  assert.ok(snippets.asciidoc.startsWith(`image:${snippets.url}[Code & Graph — acme/demo,link=https://cgc.codes/acme/demo]`));
});

test('api/badge returns 400 with valid SVG error badge for missing or invalid repo params', async () => {
  const cases = [
    {},
    { owner: 'acme' },
    { owner: 'bad owner', repo: 'demo' },
    { owner: '../secret', repo: 'demo' },
    { owner: 'acme', repo: 'demo\nnewline' },
    { owner: 'a'.repeat(101), repo: 'demo' },
  ];

  for (const query of cases) {
    const res = createMockRes();
    await handler({ method: 'GET', query }, res);
    assert.equal(res.statusCode, 400);
    assert.equal(res.getHeader('content-type'), 'image/svg+xml; charset=utf-8');
    assert.equal(res.getHeader('access-control-allow-origin'), '*');
    assert.ok(res.body.startsWith('<svg '));
    assert.ok(res.body.includes('invalid repo'));
  }
});

test('api/badge serves indexed metrics, shorthand repo.svg stripping, and escapes XSS', async () => {
  const originalFetch = globalThis.fetch;
  __resetManifestCacheForTests();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      bundles: [
        {
          repo: 'Acme/Demo',
          branch: 'main',
          commit: '1234567890abcdef',
          size: '42MB',
          generated_at: '2026-12-01T00:00:00Z',
        },
        {
          repo: 'Acme/Demo',
          branch: 'dev',
          commit: 'fedcba9876543210',
          size: '99MB',
          generated_at: '2026-12-10T00:00:00Z',
        },
      ],
    }),
  });

  try {
    // Auto metric with repo=owner/repo.svg shorthand and case-insensitive match
    const resAuto = createMockRes();
    await handler({ method: 'GET', query: { repo: 'acme/demo.svg', branch: 'main' } }, resAuto);
    assert.equal(resAuto.statusCode, 200);
    assert.equal(resAuto.getHeader('content-type'), 'image/svg+xml; charset=utf-8');
    assert.equal(resAuto.getHeader('access-control-allow-origin'), '*');
    assert.equal(
      resAuto.getHeader('cache-control'),
      'public, max-age=300, s-maxage=3600, stale-while-revalidate=86400',
    );
    assert.ok(resAuto.body.includes('indexed · 1234567'));

    // Size metric matching dev branch
    const resSize = createMockRes();
    await handler(
      { method: 'GET', query: { owner: 'acme', repo: 'demo.svg', branch: 'dev', metric: 'size' } },
      resSize,
    );
    assert.equal(resSize.statusCode, 200);
    assert.ok(resSize.body.includes('99MB'));

    // Commit metric + XSS label escaping
    const resCommit = createMockRes();
    await handler(
      {
        method: 'GET',
        query: {
          owner: 'acme',
          repo: 'demo',
          branch: 'main',
          metric: 'commit',
          label: '<script>alert(1)</script>',
        },
      },
      resCommit,
    );
    assert.equal(resCommit.statusCode, 200);
    assert.ok(resCommit.body.includes('1234567'));
    assert.ok(!resCommit.body.includes('<script>'));
    assert.ok(resCommit.body.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));

    // Explore metric
    const resExplore = createMockRes();
    await handler(
      { method: 'GET', query: { owner: 'acme', repo: 'demo', metric: 'explore' } },
      resExplore,
    );
    assert.equal(resExplore.statusCode, 200);
    assert.ok(resExplore.body.includes('explore graph'));

    // Missing repo in manifest falls back gracefully to explore graph
    const resMissing = createMockRes();
    await handler(
      { method: 'GET', query: { owner: 'unknown', repo: 'project' } },
      resMissing,
    );
    assert.equal(resMissing.statusCode, 200);
    assert.ok(resMissing.body.includes('explore graph'));
  } finally {
    globalThis.fetch = originalFetch;
    __resetManifestCacheForTests();
  }
});

test('api/badge gracefully falls back to explore graph when manifest fetch fails', async () => {
  const originalFetch = globalThis.fetch;
  __resetManifestCacheForTests();
  globalThis.fetch = async () => {
    throw new Error('network timeout');
  };

  try {
    const res = createMockRes();
    await handler({ method: 'GET', query: { owner: 'acme', repo: 'demo' } }, res);
    assert.equal(res.statusCode, 200);
    assert.equal(res.getHeader('content-type'), 'image/svg+xml; charset=utf-8');
    assert.ok(res.body.startsWith('<svg '));
    assert.ok(res.body.includes('explore graph'));
  } finally {
    globalThis.fetch = originalFetch;
    __resetManifestCacheForTests();
  }
});
