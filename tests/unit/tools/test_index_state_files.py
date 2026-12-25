"""An edit of any file that an index reads makes the graph outdated, also of one above the directory that is indexed."""

import json

import pytest

from codegraphcontext.tools.indexing.index_state import IndexState

FILES = {
    "tsconfig.json": '{"extends": "./tsconfig.base.json"}',
    "tsconfig.base.json": json.dumps({"compilerOptions": {"paths": {"@/api": ["./mobile/src/api"]}}}),
    "package.json": json.dumps({"name": "mono", "version": "1", "dependencies": {"kit": "*"}}),
    "go.mod": "module example.com/a\n",
    "foundry.toml": "[profile.default]\n",
    "mobile/remappings.txt": "@lib/=lib/a/\n",
    "mobile/src/app.ts": "import { load } from '@/api'\n",
    "mobile/src/main.go": "package main\n",
    "mobile/src/A.sol": "contract A {}\n",
}


@pytest.mark.parametrize(
    "name, text, is_changed",
    [
        ("tsconfig.base.json", json.dumps({"compilerOptions": {"paths": {"@/api": ["./mobile/src/other"]}}}), True),
        ("tsconfig.base.json", json.dumps({"compilerOptions": {"paths": {"@/api": ["./mobile/src/api"]}, "strict": True}}), False),
        ("tsconfig.json", "{}", True),
        ("package.json", json.dumps({"name": "mono", "version": "1", "dependencies": {}}), True),
        ("package.json", json.dumps({"name": "mono", "version": "2", "dependencies": {"kit": "*"}}), False),
        ("go.mod", "module example.com/b\n", True),
        ("foundry.toml", "[profile.default]\nremappings = ['@lib/=lib/b/']\n", True),
        ("mobile/remappings.txt", "@lib/=lib/b/\n", True),
        ("mobile/__init__.py", "", False),
        ("__init__.py", "", True),
        ("mobile/src/app.ts", "import { load } from '@/other'\n", True),
        ("README.md", "text", False),
    ],
)
def test_what_an_index_depends_on(tmp_path, name, text, is_changed):
    for file, content in FILES.items():
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text(content, encoding="utf-8")
    sources = [tmp_path / file for file in FILES if file.startswith("mobile/src/")]
    before = IndexState(tmp_path / "mobile", sources).whole
    assert IndexState(tmp_path / "mobile", sources).whole == before
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert (IndexState(tmp_path / "mobile", sources).whole != before) is is_changed
