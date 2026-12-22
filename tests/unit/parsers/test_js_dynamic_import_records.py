import pytest

from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser
from codegraphcontext.tools.indexing.persistence.writer import build_import_rows
from codegraphcontext.tools.languages.js_reexports import binding_imports


@pytest.mark.parametrize('language,suffix', [('javascript', 'js'), ('typescript', 'ts'), ('tsx', 'tsx')])
def test_literal_dynamic_imports_are_dependencies_without_bindings(tmp_path, language, suffix):
    path = tmp_path / f'module.{suffix}'
    path.write_text("import { helper } from './static';\n"
                    "export async function load(name) {\n"
                    "  await import(/* chunk */ './lazy');\n"
                    "  await import(name);\n"
                    "}\n", encoding='utf-8')
    parsed = TreeSitterParser(language).parse(path)
    dynamic = [i for i in parsed['imports'] if i.get('kind') == 'dynamic']
    assert [(i['source'], i['line_number']) for i in dynamic] == [('./lazy', 3)]
    assert all(i.get('kind') != 'dynamic' for i in binding_imports(parsed))
    assert any(r['name'] == './lazy' for r in build_import_rows(parsed['imports'], parsed['lang']))


def test_typescript_type_import_is_not_dynamic_or_binding(tmp_path):
    path = tmp_path / 'types.ts'
    path.write_text("type T = typeof import('./types');\n", encoding='utf-8')
    parsed = TreeSitterParser('typescript').parse(path)
    assert [(i['source'], i['kind']) for i in parsed['imports']] == [('./types', 'type')]
    assert list(binding_imports(parsed)) == []
    assert not any(c.get('call_kind') == 'dynamic_import' for c in parsed['function_calls'])




def test_dynamic_import_on_static_import_line_preserves_binding(tmp_path):
    path = tmp_path / "compact.js"
    path.write_text("import * as lib from './lib'; import('./lib');\n", encoding="utf-8")
    parsed = TreeSitterParser("javascript").parse(path)
    rows = build_import_rows(parsed["imports"], parsed["lang"])
    assert [(r["name"], r["imported_name"], r["alias"]) for r in rows] == [("./lib", "*", "lib")]
