# Website Playground

The [website](https://cgc.codes/) and [graph explorer](https://cgc.codes/explore) provide browser inspection and a hosted bundle workflow. They are separate from the installed Python CLI and local visualization server.

## Choose an indexing mode

| Mode | Where extraction runs | Inputs and limits |
| --- | --- | --- |
| Client indexer | Browser Web Worker with Tree-sitter WASM | Folder/ZIP intake and repository fetching use the browser's supported file filters and grammars. No external SCIP tools or Python resolver. |
| Server indexer | Hosted bundle-generation workflow | Submits a supported public repository to Python indexing, then provides a downloadable `.cgc` artifact. Requires the hosted service to be configured. |
| CGC bundle | Reads a precomputed graph | Displays graph data already extracted by its producer; inspect the source commit, package version, and bundle metadata. |
| Local Python viewer | `cgc visualize` process | Queries the locally configured CGC backend and serves the packaged viewer. |

The browser worker includes grammars for Python, JavaScript/JSX, TypeScript, TSX, C/C++, C#, Java, Go, Rust, Ruby, PHP, Swift, Kotlin, Dart, and Perl. Folder, ZIP and repository intake accept the same extensions. Perl has a grammar but is not accepted yet. The Python engine's broader [language registry](../contributing_languages.md#supported-languages-and-formats) also includes other languages and formats.

Java calls are matched by declared types, with the same rules as the Python engine's default mode. Other languages use syntax and the browser's own reference heuristics, which match calls by name. It does not promise the same node/edge coverage as Python indexing or compiler-backed SCIP. Use a server-generated or locally exported bundle when inspecting Python-engine output in the browser.

## Registry and hosted requests

Browse the [bundle registry](https://cgc.codes/#bundle-registry), inspect a bundle's metadata, and download or open it in the explorer. CLI users can run `cgc registry list` and load a returned name with `cgc bundle load`.

Server generation depends on network access, repository eligibility, service configuration, rate limits, and build completion. A queued request is not a finished graph. Development builds can display explicitly labeled sample registry data; those cards do not establish that a public artifact exists.

## Graph exploration and AI summaries

The viewer offers graph layouts, node details, search, filtering, and exports. Node and relationship coverage reflects the selected input path. Graph size and layout affect browser resource use.

Heuristic summaries run locally. Optional **BYOK Settings** select Gemini, Mistral, Anthropic, Requesty, a local Ollama server, or another OpenAI-compatible endpoint for AI queries and save the chosen configuration/key in this browser's local storage. AI requests send graph context to that provider or endpoint. Ollama must allow the site first: `OLLAMA_ORIGINS=https://cgc.codes ollama serve`. This is separate from environment-based provider settings in the [local Python visualizer](visualization.md).

## Data flow and caching

- Local folder/ZIP parsing uses the browser worker. Repository fetching also contacts the repository host and can use website proxy routes or fallback proxies.
- Repository graph caches use IndexedDB where a cache identity is available; preferences and BYOK configuration use local storage.
- Hosted server indexing sends repository information to the bundle-generation service and workflow.
- Browser tunnel integrations transmit queries and results through Supabase realtime channels.
- The website includes analytics; newsletter submission sends the entered email to the configured subscriber service.

Clearing site data removes browser storage; it does not remove downloaded/exported files, generated release artifacts, or records already sent to an external service. See the website's [privacy page](https://cgc.codes/privacy).

For website development and hosted configuration, see the [website README](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/website/README.md).
