# CodeGraphContext Website

Source for [cgc.codes](https://cgc.codes/), including the landing page, graph playground, bundle registry, contributing page, and PR viewer. The technical documentation is a separate MkDocs site at [codegraphcontext.github.io](https://codegraphcontext.github.io/).

## Development and build

Use a Node/npm environment compatible with the lockfile; the current Docker build uses Node 20.

```bash
cd website
npm ci
npm run dev
# Default development URL: http://localhost:8080
npm run build
npm run test:summary
```

Vite emits `dist/`. `scripts/sync_viz_dist.sh` at the repository root copies a built website into the Python package's visualization assets when preparing that bundle. See [updating docs and website](../docs/UPDATING_DOCS.md) for checks and deployment behavior.

## Netlify deployment

Import this repository into Netlify. The root `netlify.toml` sets the base
directory to `website`, build command to `npm run build`, publish directory to
`dist`, and Node version to 22. It also enables the Netlify attribution in the
footer through `VITE_HOSTING_PROVIDER=netlify`; builds on other hosts do not show
that attribution. The footer links the project's MIT license and Code of Conduct.

This is a staged **frontend** migration. `/api/*` is proxied to the existing
`https://codegraphcontext.vercel.app` deployment, which must remain available
with its current server environment variables. The Vercel alias is intentional:
proxying to `cgc.codes` would loop once that domain points to Netlify. The MCP SSE
GET endpoint instead uses a temporary 302 redirect to Vercel to
avoid Netlify's 26-second proxy timeout. Other API requests remain subject to
that timeout. Migrating the handlers in `api/` is separate work before retiring
Vercel.

Copy the existing **public browser configuration** (`VITE_SUPABASE_URL` and
`VITE_SUPABASE_ANON_KEY`) into Netlify's build environment to retain newsletter
availability and the same realtime service. Keep server secrets such as
`GITHUB_TOKEN` and `HF_ADMIN_WRITE_TOKEN` on the Vercel API deployment; do not put
them into `VITE_*` variables. If `BUNDLE_TRIGGER_ALLOWED_ORIGINS` is configured
on the API, add the Netlify site's exact origin there before testing triggers.

Verify the generated `*.netlify.app` URL before changing DNS: open `/`, refresh
`/explore` and `/contributing` directly, check a static asset, fetch
`/api/bundles`, and compare `/api/v1/query` validation with the existing site.
Check the MCP SSE redirect/stream and newsletter configuration separately. For
the Open Source plan review, provide this live Netlify URL and ensure the site
meets [Netlify's Open Source policy](https://www.netlify.com/legal/open-source-policy/).
Moving `cgc.codes` is optional for that initial review and should happen only
after the Netlify deployment is verified. Keep the Vercel API deployment active
after the DNS change.

## Content and indexing modes

- `src/pages/Index.tsx`: landing page composition.
- `src/components/InstallationSection.tsx`, `FeaturesSection.tsx`, `Footer.tsx`: setup, capabilities, and resource links.
- `src/data/mcp-examples.json`: cookbook examples shared with the generated documentation. Validate against the Python registry with `python scripts/check_documentation.py` after building MkDocs from the repository root.
- `src/lib/parser.worker.ts`: browser/WASM extraction. File-intake filters and grammars differ from the Python engine.
- `api/`: hosted serverless services, including public repository bundle requests; these are separate from `cgc api start`.

See the [playground guide](../docs/docs/guides/playground.md) for capability and data-flow differences. Development registry cards are sample data, not proof of public artifact availability.

## Optional AI providers

In **AI Knowledge Explorer → BYOK Settings**, choose Gemini, Mistral, or Anthropic and provide the corresponding key. Model IDs must be available to that account; defaults are defined in `src/lib/summary-engine.ts`.

The chosen configuration/key is stored in browser local storage. AI requests send selected graph context directly to the provider. Changing providers clears the key/custom model fields. Heuristic summaries do not require a provider. `npm run test:summary` uses mocked requests and needs no API key.

## Hosted service configuration

The on-demand trigger (`/api/trigger-bundle`) requires the host's `GITHUB_TOKEN` and dispatches the repository configured by `GITHUB_REPOSITORY` (default: `CodeGraphContext/CodeGraphContext`). Deployment configuration also controls the registry, Supabase features, and newsletter availability.

Optional trigger controls:

| Variable | Purpose / default |
| --- | --- |
| `BUNDLE_TRIGGER_API_KEY` | Require `x-bundle-trigger-key` when set |
| `BUNDLE_TRIGGER_ALLOWED_ORIGINS` | Comma-separated allowed origins, for example `https://cgc.codes` |
| `BUNDLE_TRIGGER_RATE_LIMIT_MAX` | `10` requests per IP per window |
| `BUNDLE_TRIGGER_RATE_LIMIT_WINDOW_MS` | `900000` (15 minutes) |
| `BUNDLE_TRIGGER_REPO_COOLDOWN_MS` | `300000` (5 minutes) |
| `BUNDLE_TRIGGER_ACTIVE_JOB_TTL_MS` | `2700000` (45 minutes) |

Do not commit private service credentials. Browser parsing, remote repository/proxy fetching, hosted indexing, optional AI calls, realtime tunnels, and newsletter/analytics have different data flows; the privacy page must reflect the features actually enabled.
