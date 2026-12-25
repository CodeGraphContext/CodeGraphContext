"""The markup of a component calls a bound Go method by a name that the script declares, `const { Load } = window.go.main.App`."""

import pytest

from codegraphcontext.tools.indexing.resolution.wails_bridge import wails_bridge_calls
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

GO = {
    "go.mod": "module example.com/desk\n",
    "wails.json": "{}\n",
    "main.go": "package main\n\ntype App struct{}\n\nfunc (a *App) Quit() {}\n",
}
LANGS = {".go": "go", ".vue": "vue", ".svelte": "svelte"}


def _calls(root, files):
    """The lines of the calls of `Quit`."""
    base, data = root.resolve(), []
    for rel, text in {**GO, **files}.items():
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_text(text, encoding="utf-8")
        if (base / rel).suffix in LANGS:
            parsed = TreeSitterParser(LANGS[(base / rel).suffix]).parse(base / rel, False, index_source=False)
            data.append({**parsed, "repo_path": str(base)})
    edges = wails_bridge_calls(data)
    assert all((edge["called_name"], edge["called_line_number"], edge["type"]) == ("Quit", 5, "file") for edge in edges)
    return [edge["line_number"] for edge in edges]


SETUP = "<script setup>\nconst { Quit, Quit: leave } = window.go.main.App\nconst app = window.go.main.App\n</script>\n"


@pytest.mark.parametrize(
    "markup, calls",
    [
        ('<button @click="Quit()">x</button>', 1),
        ('<button @click="leave()">x</button>', 1),
        ('<button @click="app.Quit()">x</button>', 1),
        ('<button v-on:click="() => { ask(); Quit() }">x</button>', 1),
        ('<p :style="{ color: Quit() }">{{ Quit() }}</p>', 2),
        # the markup declares the name itself
        ('<li v-for="Quit in actions" @click="Quit()">x</li>', 0),
        ('<li v-for="({ Quit }, i) of actions" :key="i"><b @click="Quit()">x</b></li><i @click="Quit()"/>', 1),
        ('<Menu v-slot="{ Quit }"><b @click="Quit()">x</b></Menu>', 0),
        ('<Menu><template #item="{ app }"><b @click="app.Quit()">x</b></template></Menu>', 0),
        ('<b @click="(Quit) => Quit()">x</b>', 0),
        # no code
        ("<p>Quit()</p>", 0),
        ("<p v-pre>{{ Quit() }}</p>", 0),
    ],
)
def test_the_markup_of_vue_has_the_names_of_script_setup(tmp_path, markup, calls):
    source = f"{SETUP}<template>\n<div>\n{markup}\n</div>\n</template>\n"
    assert _calls(tmp_path, {"frontend/src/A.vue": source}) == [7] * calls


def test_without_setup_the_markup_has_only_what_the_component_has(tmp_path):
    source = SETUP.replace(" setup", "").replace("</script>", "export default {}\n</script>")
    assert _calls(tmp_path, {"frontend/src/A.vue": source + '<template><b @click="Quit()">x</b></template>\n'}) == []


@pytest.mark.parametrize(
    "markup, calls",
    [
        ("<button on:click={() => Quit()}>x</button>", 1),
        ("<button onclick={Quit()}>x</button>", 1),
        ("{#if Quit()}x{:else if leave()}y{/if}", 2),
        ("{#each actions as Quit, i (i)}{Quit()}{/each}", 0),
        ("{#each actions as action}{Quit()}{:else}{Quit()}{/each}", 2),
        ("{#each actions as Quit}{Quit()}{:else}{Quit()}{/each}", 1),
        ("{#await Quit()}...{:then Quit}{Quit()}{/await}", 1),
        ("{#await load then Quit}{Quit()}{/await}", 0),
        ("{#snippet row(Quit)}{Quit()}{/snippet}{Quit()}", 1),
        ("<Menu let:Quit>{Quit()}</Menu>", 0),
        ("{@const total = Quit()}{total}", 1),
        ("{@const Quit = pick()}{Quit()}", 0),
    ],
)
def test_the_markup_of_svelte_has_the_names_of_the_script(tmp_path, markup, calls):
    source = SETUP.replace(" setup", "") + markup + "\n"
    assert _calls(tmp_path, {"frontend/src/A.svelte": source}) == [5] * calls
