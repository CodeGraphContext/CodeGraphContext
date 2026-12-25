import pytest
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.inheritance import (
    build_inheritance_and_csharp_files,
)

FILES = {
    "base.js": "export default class Base {}\nexport class Named {}\nclass Hidden {}",
    "assigned.js": "class Assigned {} export default Assigned;",
    "ambiguous1.js": "export class Collision {}",
    "ambiguous2.js": "export class Collision {}",
    "ambiguous.js": "export * from './ambiguous1.js'; export * from './ambiguous2.js';",
    "extra.js": "import A from './assigned'; import {Collision} from './ambiguous'; class AssignedChild extends A {} class AmbiguousChild extends Collision {}",
    "barrel/index.js": "export { default as Renamed, Named as Public } from '../base.js';",
    "star.js": "export * from './base.js';",
    "child.js": """import B from './base.js';
import {Named as N} from './base.js';
import * as ns from './base.js';
import {Renamed, Public} from './barrel';
import {Named as Star} from './star.js';
import {Hidden} from './base.js';
import {Component as C} from 'react';
class A extends B {}
class D extends N {}
class E extends ns.Named {}
class F extends Renamed {}
class G extends Public {}
class H extends Star {}
class I extends Hidden {}
class J extends C {}
class UsageError extends Error {}
class Local {}
class K extends Local {}
""",
    "decoy.py": "class Error: pass\nclass Named: pass",
    "typed.ts": "export class Typed {}",
    "typed-child.ts": "import {Typed as T} from './typed.js'; class TC extends T {}",
    "cycle1.js": "export * from './cycle2.js'",
    "cycle2.js": "export * from './cycle1.js'",
    "cycle-child.js": "import {Unknown} from './cycle1'; class Cyclic extends Unknown {}",
}


FILES.update(
    {
        "interface.ts": "export interface Parent {}",
        "interface-child.ts": "import {Parent as P} from './interface'; export interface Child extends P {}",
        "expression.js": "export const Expression = class {};",
        "expression-child.js": "import {Expression as E} from './expression'; class ExpressionChild extends E {}",
    }
)


@pytest.fixture
def resolved(tmp_path):
    files = FILES
    data = []
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf8")
        lang = (
            "python"
            if rel.endswith(".py")
            else "typescript" if rel.endswith(".ts") else "javascript"
        )
        fd = TreeSitterParser(lang).parse(path)
        fd["repo_path"] = str(tmp_path)
        data.append(fd)
    imports_map = {}
    for fd in data:
        for cls in fd.get("classes", []):
            imports_map.setdefault(cls["name"], []).append(fd["path"])
    rows, _ = build_inheritance_and_csharp_files(data, imports_map)
    return tmp_path, {r["child_name"]: r for r in rows}


@pytest.mark.parametrize(
    "child,parent,file",
    [
        ("A", "Base", "base.js"),
        ("D", "Named", "base.js"),
        ("E", "Named", "base.js"),
        ("F", "Base", "base.js"),
        ("G", "Named", "base.js"),
        ("H", "Named", "base.js"),
        ("K", "Local", "child.js"),
        ("TC", "Typed", "typed.ts"),
        ("AssignedChild", "Assigned", "assigned.js"),
    ],
)
def test_imported_base(resolved, child, parent, file):
    root, rows = resolved
    row = rows[child]
    assert row["parent_name"] == parent
    assert row["resolved_parent_file_path"] == (root / file).as_posix()
    assert row["parent_line"] > 0


@pytest.mark.parametrize(
    "child,parent",
    [
        ("I", "Hidden"),
        ("J", "Component"),
        ("UsageError", "Error"),
        ("Cyclic", "Unknown"),
        ("AmbiguousChild", "Collision"),
    ],
)
def test_unresolved_stays_external(resolved, child, parent):
    _, rows = resolved
    assert rows[child]["parent_name"] == parent
    assert rows[child]["resolved_parent_file_path"] == "__external__"


@pytest.mark.parametrize(
    "child,parent,file,label",
    [
        ("ExpressionChild", "Expression", "expression.js", "Class"),
    ],
)
def test_other_class_bindings(resolved, child, parent, file, label):
    root, rows = resolved
    assert rows[child]["parent_name"] == parent
    assert rows[child]["resolved_parent_file_path"] == (root / file).as_posix()
    assert rows[child]["parent_label"] == label


NESTED = {
    "ns.ts": "namespace Geo { export interface P2 {} export class V implements P2 {} }",
    "fn.js": "function make() { class Inner {} class Outer extends Inner {} return Outer; }",
    "base.js": "export class CjsBase {}",
    "cjs.js": "const CjsBase = require('./base'); class CjsChild extends CjsBase {}",
    "base.service.ts": "export class BaseService {}",
    "user.service.ts": "import {BaseService} from './base.service'; class UserService extends BaseService {}",
}


def test_nested_same_file_and_commonjs_bases(tmp_path):
    data = []
    for rel, source in NESTED.items():
        path = tmp_path / rel
        path.write_text(source, encoding="utf8")
        lang = "typescript" if rel.endswith(".ts") else "javascript"
        fd = TreeSitterParser(lang).parse(path)
        fd["repo_path"] = str(tmp_path)
        data.append(fd)
    rows, _ = build_inheritance_and_csharp_files(data, {})
    rows = {r["child_name"]: r for r in rows}
    # declarations below the top level still resolve in their own file
    assert rows["V"]["resolved_parent_file_path"] == (tmp_path / "ns.ts").as_posix()
    assert rows["Outer"]["resolved_parent_file_path"] == (tmp_path / "fn.js").as_posix()
    # a dotted module stem still gets its extension
    assert (
        rows["UserService"]["resolved_parent_file_path"]
        == (tmp_path / "base.service.ts").as_posix()
    )
    # a `require` binding is not resolved, and keeps its declared name
    assert rows["CjsChild"]["parent_name"] == "CjsBase"
    assert rows["CjsChild"]["resolved_parent_file_path"] == "__external__"


def test_base_imported_through_a_tsconfig_alias(tmp_path):
    files = {
        "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}',
        "src/base.ts": "export class Base {}",
        "legacy/src/base.ts": "export class Base {}",
        "src/child.ts": "import {Base} from '@/base'; class Child extends Base {}",
    }
    data = []
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf8")
        if rel.endswith(".ts"):
            fd = TreeSitterParser("typescript").parse(path)
            fd["repo_path"] = str(tmp_path)
            data.append(fd)
    rows, _ = build_inheritance_and_csharp_files(data, {})
    assert [r["resolved_parent_file_path"] for r in rows if r["child_name"] == "Child"] == [
        (tmp_path / "src/base.ts").resolve().as_posix()
    ]
