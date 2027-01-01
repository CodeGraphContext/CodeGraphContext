"""`await f<T>(x)`: tree-sitter-typescript nests the await inside the call's function."""

import pytest

from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

SOURCE = """async function run(client: Client) {
  const rows = await load<Row[]>('naïve', 1);
  await client.call<Reply>('Users.List', rows);
  await plain(rows);
}
"""


@pytest.mark.parametrize(
    "name, lang, text",
    [
        ("a.ts", "typescript", SOURCE),
        ("a.tsx", "tsx", SOURCE),
        ("A.vue", "vue", f'<script setup lang="ts">\n{SOURCE}</script>\n'),
    ],
)
def test_awaited_calls_with_type_arguments_are_recorded_once(tmp_path, name, lang, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    calls = TreeSitterParser(lang).parse(path, False, index_source=False)["function_calls"]
    assert [(c["name"], c["full_name"], c["args"]) for c in calls] == [
        ("load", "load<Row[]>('naïve', 1)", ["'naïve'", "1"]),
        ("call", "client.call<Reply>('Users.List', rows)", ["'Users.List'", "rows"]),
        ("plain", "plain(rows)", ["rows"]),
    ]
