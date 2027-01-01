"""A bare Python call to a from-imported name resolves through the imported module.

``from app.util_a import helper; helper()`` used to take ``imports_map["helper"][0]``:
the first file, in pre-scan order, defining anything named ``helper`` (a nested
``def``, a method of an unrelated class, a namesake in another module), even when
``app.util_a`` defines no such name (#1921). The binding's module is now followed to
its file (``resolution/python_import_targets.py``); a name the file rebinds keeps
resolving locally.

The parsed records are written out in the shape ``PythonTreeSitterParser`` emits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.inheritance import build_inheritance_and_csharp_files


def _fn(name, line, end, context=None, class_context=None, args=()):
    return {
        "name": name, "line_number": line, "end_line": end, "args": list(args),
        "context": context, "class_context": class_context, "lang": "python",
    }


def _cls(name, line, end):
    return {"name": name, "line_number": line, "end_line": end, "bases": [], "context": None, "lang": "python"}


def _var(name, line, context=None, value="1"):
    return {"name": name, "line_number": line, "value": value, "context": context, "class_context": None,
            "lang": "python"}


def _from_import(module, name, line=1):
    return {
        "name": name, "source": module, "imported_name": name, "full_import_name": f"{module}.{name}",
        "line_number": line, "alias": None, "context": (None, None), "lang": "python",
    }


def _call(name, line, caller, caller_line):
    return {
        "name": name, "full_name": name, "line_number": line, "args": [], "inferred_obj_type": None,
        "context": (caller, "function_definition", caller_line), "class_context": (None, None),
        "lang": "python",
    }


# rel path -> (functions, classes, variables, imports, calls)
FILES: Dict[str, Tuple[list, list, list, list, list]] = {
    "app/__init__.py": ([], [], [], [], []),
    "app/util_a.py": ([_fn("helper", 1, 2)], [], [], [], []),
    "app/aaa_first.py": ([_fn("helper", 1, 2), _fn("nothing_here", 5, 6)], [], [], [], []),
    "app/calls_helper.py": (
        [_fn("go", 4, 5)], [], [], [_from_import("app.util_a", "helper")], [_call("helper", 5, "go", 4)]),
    "app/actions.py": ([_fn("choose", 1, 2)], [], [], [], []),
    "app/aaa_views.py": ([_fn("outer", 1, 4), _fn("choose", 2, 3, context="outer")], [], [], [], []),
    "app/use_choose.py": (
        [_fn("run", 4, 5)], [], [], [_from_import("app.actions", "choose")], [_call("choose", 5, "run", 4)]),
    "app/rules.py": ([_fn("allow", 1, 2)], [], [], [], []),
    "app/aaa_log.py": ([_fn("allow", 2, 3, context="Log", class_context="Log")], [_cls("Log", 1, 3)], [], [], []),
    "app/use_allow.py": (
        [_fn("check", 4, 5)], [], [], [_from_import("app.rules", "allow")], [_call("allow", 5, "check", 4)]),
    "app/use_missing.py": (
        [_fn("missing", 4, 5)], [], [], [_from_import("app.util_a", "nothing_here")],
        [_call("nothing_here", 5, "missing", 4)]),
    # a relative import, and a class re-exported by a package __init__
    "app/models/__init__.py": ([], [], [], [_from_import(".user", "User")], []),
    "app/models/user.py": ([], [_cls("User", 1, 2)], [], [], []),
    "app/aaa_user.py": ([], [_cls("User", 1, 2)], [], [], []),
    "app/models/rel.py": (
        [_fn("rel", 4, 5)], [], [], [_from_import(".user", "User")], [_call("User", 5, "rel", 4)]),
    "app/use_pkg.py": (
        [_fn("make", 4, 5)], [], [], [_from_import("app.models", "User")], [_call("User", 5, "make", 4)]),
    # the file rebinds the imported name (one app.util_a does not define, so the import
    # rule would drop the call): a parameter of an enclosing function, a nested def, a
    # function-scoped assignment
    "app/shadow.py": (
        [
            _fn("outer", 4, 7, args=["nothing_here"]), _fn("inner", 5, 6, context="outer"),
            _fn("nested", 9, 12), _fn("nothing_here", 10, 11, context="nested"),
            _fn("assigned", 14, 16),
        ],
        [], [_var("nothing_here", 15, context="assigned")], [_from_import("app.util_a", "nothing_here")],
        [
            _call("nothing_here", 6, "inner", 5), _call("nothing_here", 12, "nested", 9),
            _call("nothing_here", 16, "assigned", 14),
        ],
    ),
    # a module outside the repository keeps the general resolution
    "app/use_ext.py": (
        [_fn("ext", 4, 5)], [], [], [_from_import("thirdparty.tools", "nothing_here")],
        [_call("nothing_here", 5, "ext", 4)]),
    # the imported name is rebound at module level (`wrapped = deco(wrapped)`): the
    # import names a Variable, the call reaches the def / class it wraps
    "app/wrapped.py": ([_fn("wrapped", 3, 4)], [_cls("Wrapped", 6, 7)],
                       [_var("wrapped", 9, value="deco(wrapped)"),
                        _var("Wrapped", 10, value="register(kind=1)(Wrapped)")], [], []),
    "app/aaa_wrapped.py": ([_fn("wrapped", 1, 2)], [_cls("Wrapped", 3, 4)], [], [], []),
    "app/use_wrapped.py": (
        [_fn("deco_fn", 4, 5), _fn("deco_cls", 7, 8)], [dict(_cls("SubWrapped", 10, 11), bases=["Wrapped"])], [],
        [_from_import("app.wrapped", "wrapped"), _from_import("app.wrapped", "Wrapped", 2)],
        [_call("wrapped", 5, "deco_fn", 4), _call("Wrapped", 8, "deco_cls", 7)]),
    # a decorator call written over several lines (the parser records the whole value)
    "app/wrapped_ml.py": ([_fn("multi", 1, 2)], [], [_var("multi", 4, value="deco(\n    multi,\n    flag=True,\n)")],
                          [], []),
    "app/use_wrapped_ml.py": (
        [_fn("deco_ml", 4, 5)], [], [], [_from_import("app.wrapped_ml", "multi")],
        [_call("multi", 5, "deco_ml", 4)]),
    # a module-level assignment that replaces the def with something else
    # (`replaced = other`, or the name only in a string: `named = registry("named")`):
    # the def is stale, no edge to it (as INHERITS for `Base = Other`)
    "app/replaced.py": ([_fn("other", 1, 2), _fn("replaced", 3, 4), _fn("named", 6, 7)], [],
                        [_var("replaced", 5, value="other"), _var("named", 8, value='registry("named")')],
                        [], []),
    "app/use_replaced.py": (
        [_fn("stale", 4, 5), _fn("stale_str", 7, 8)], [], [],
        [_from_import("app.replaced", "replaced"), _from_import("app.replaced", "named", 2)],
        [_call("replaced", 5, "stale", 4), _call("named", 8, "stale_str", 7)]),
    # names brought in by `from m import *` (absolute, relative), and a module-level
    # def that shadows the star-imported name
    "app/use_star.py": (
        [_fn("star", 4, 5)], [], [], [], [_call("helper", 5, "star", 4)]),
    "app/models/use_star_rel.py": (
        [_fn("star_rel", 4, 5)], [], [], [], [_call("User", 5, "star_rel", 4)]),
    "app/star_shadow.py": (
        [_fn("helper", 3, 4), _fn("shadowed", 6, 7)], [], [], [], [_call("helper", 7, "shadowed", 6)]),
    # ... and a module-level assignment that rebinds it (`helper = make()`)
    "app/star_rebound.py": (
        [_fn("rebound", 4, 5)], [], [_var("helper", 2, value="make()")], [], [_call("helper", 5, "rebound", 4)]),
    # `from app.models import *`: the package __init__ re-exports User from .user
    "app/use_star_pkg.py": (
        [_fn("star_pkg", 4, 5)], [], [], [], [_call("User", 5, "star_pkg", 4)]),
    # star imports that supply no single def / class keep the general resolution:
    # two `*` modules define the name, one `*` module is outside the repository, the
    # `*` module binds it only as a variable, or only as a nested def / a method
    "app/use_star_two.py": (
        [_fn("star_two", 4, 5)], [], [], [], [_call("helper", 5, "star_two", 4)]),
    "app/use_star_ext.py": (
        [_fn("star_ext", 4, 5)], [], [], [], [_call("helper", 5, "star_ext", 4)]),
    "app/star_var.py": ([], [], [_var("vhelper", 1, value="make_helper()")], [], []),
    "app/aaa_vhelper.py": ([_fn("vhelper", 1, 2)], [], [], [], []),
    "app/use_star_var.py": (
        [_fn("star_var", 4, 5)], [], [], [], [_call("vhelper", 5, "star_var", 4)]),
    "app/use_star_nested.py": (
        [_fn("star_nested", 4, 6)], [], [], [],
        [_call("choose", 5, "star_nested", 4), _call("allow", 6, "star_nested", 4)]),
}

# rel path -> the modules of its `from m import *` statements (``py_star_imports``)
STARS: Dict[str, List[str]] = {
    "app/use_star.py": ["app.util_a"],
    "app/models/use_star_rel.py": [".user"],
    "app/star_shadow.py": ["app.util_a"],
    "app/star_rebound.py": ["app.util_a"],
    "app/use_star_pkg.py": ["app.models"],
    "app/use_star_two.py": ["app.util_a", "app.aaa_first"],
    "app/use_star_ext.py": ["thirdparty.tools"],
    "app/use_star_var.py": ["app.star_var"],
    "app/use_star_nested.py": ["app.aaa_views", "app.aaa_log"],
}


def _file_data(root: Path, order: List[str]) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    data = []
    imports_map: Dict[str, List[str]] = {}
    for rel in order:
        functions, classes, variables, imports, calls = FILES[rel]
        path = (root / rel).resolve().as_posix()
        data.append({
            "path": path, "repo_path": str(root), "lang": "python",
            "functions": functions, "classes": classes, "variables": variables,
            "imports": imports, "function_calls": calls, "py_star_imports": STARS.get(rel, []),
        })
        # as pre_scan_python: every class / def of the file, nested ones and methods too
        for item in classes + functions:
            imports_map.setdefault(item["name"], []).append(path)
    return data, imports_map


def _edges(root: Path, order: List[str]):
    data, imports_map = _file_data(root, order)
    diagnostics: List[Dict[str, Any]] = []
    groups = build_function_call_groups(data, imports_map, None, diagnostics=diagnostics)
    out: Dict[Tuple[str, int], List[Tuple[str, str, Optional[int], int]]] = {}
    for group in groups:
        for r in group:
            if r.get("type") == "parameter":
                target = "<param>"
            else:
                target = Path(r["called_file_path"]).resolve().relative_to(root.resolve()).as_posix()
            out.setdefault((r["caller_name"], r["line_number"]), []).append(
                (r["called_name"], target, r.get("called_line_number"), r["resolution_tier"]))
    return out, diagnostics


@pytest.fixture(params=["sorted", "reversed"])
def resolved(request, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    order = sorted(FILES)
    if request.param == "reversed":
        order.reverse()
    return _edges(root, order)


def test_imported_function_resolves_to_the_imported_module(resolved):
    edges, _ = resolved
    assert edges[("go", 5)] == [("helper", "app/util_a.py", 1, 6)]


def test_nested_namesake_is_not_the_target(resolved):
    edges, _ = resolved
    assert edges[("run", 5)] == [("choose", "app/actions.py", 1, 6)]


def test_method_namesake_is_not_the_target(resolved):
    edges, _ = resolved
    assert edges[("check", 5)] == [("allow", "app/rules.py", 1, 6)]


def test_in_repo_module_without_the_name_makes_no_edge(resolved):
    edges, diagnostics = resolved
    assert ("missing", 5) not in edges
    assert any(
        d["reason"] == "python_import_target_unresolved" and d["caller_name"] == "missing"
        for d in diagnostics
    )


def test_relative_import_and_package_reexport_reach_the_class(resolved):
    edges, _ = resolved
    assert edges[("rel", 5)] == [("User", "app/models/user.py", 1, 6)]
    assert edges[("make", 5)] == [("User", "app/models/user.py", 1, 6)]


def test_local_rebinding_is_not_resolved_through_the_import(resolved):
    edges, diagnostics = resolved
    skipped = {d["caller_name"] for d in diagnostics if d["reason"] == "python_import_target_unresolved"}
    for caller, line in (("inner", 6), ("nested", 12), ("assigned", 16)):
        assert caller not in skipped
        assert edges.get((caller, line))


def test_name_imported_from_outside_links_to_no_namesake(resolved):
    # `from thirdparty.tools import nothing_here`: the repository's own `nothing_here` is not it
    edges, diagnostics = resolved
    assert "ext" in {d["caller_name"] for d in diagnostics if d["reason"] == "python_import_target_unresolved"}
    assert not edges.get(("ext", 5))


def test_module_level_rebind_resolves_to_the_wrapped_definition(resolved):
    edges, diagnostics = resolved
    assert edges[("deco_fn", 5)] == [("wrapped", "app/wrapped.py", 3, 6)]
    assert edges[("deco_cls", 8)] == [("Wrapped", "app/wrapped.py", 6, 6)]
    assert not {"deco_fn", "deco_cls"} & {
        d["caller_name"] for d in diagnostics if d["reason"] == "python_import_target_unresolved"}


def test_multi_line_wrapping_rebind_resolves_to_the_wrapped_definition(resolved):
    edges, _ = resolved
    assert edges[("deco_ml", 5)] == [("multi", "app/wrapped_ml.py", 1, 6)]


def test_wrapping_rebind_is_an_inherits_parent_too(tmp_path):
    # `Wrapped = register(kind=1)(Wrapped)`: INHERITS follows the same rule as CALLS
    root = tmp_path / "proj"
    root.mkdir()
    data, imports_map = _file_data(root, sorted(FILES))
    rows, _cs = build_inheritance_and_csharp_files(data, imports_map)
    row = next(r for r in rows if r["child_name"] == "SubWrapped")
    assert Path(row["resolved_parent_file_path"]).relative_to(root.resolve()).as_posix() == "app/wrapped.py"
    assert (row["parent_name"], row.get("parent_label"), row.get("parent_line")) == ("Wrapped", "Class", 6)


def test_star_import_resolves_through_the_star_module(resolved):
    edges, _ = resolved
    assert edges[("star", 5)] == [("helper", "app/util_a.py", 1, 6)]
    assert edges[("star_rel", 5)] == [("User", "app/models/user.py", 1, 6)]


def test_module_level_definition_shadows_a_star_import(resolved):
    edges, _ = resolved
    assert edges[("shadowed", 7)] == [("helper", "app/star_shadow.py", 3, 2)]


@pytest.mark.parametrize("caller,line", [("stale", 5), ("stale_str", 8)])
def test_module_level_replacement_does_not_reach_the_stale_def(resolved, caller, line):
    edges, diagnostics = resolved
    assert (caller, line) not in edges
    assert caller in {d["caller_name"] for d in diagnostics if d["reason"] == "python_import_target_unresolved"}


def test_module_level_rebind_of_a_star_imported_name_keeps_general_resolution(resolved):
    # `from app.util_a import *` then `helper = make()`: the star target is not the binding
    edges, diagnostics = resolved
    assert "rebound" not in {d["caller_name"] for d in diagnostics if d["reason"] == "python_import_target_unresolved"}
    assert ("helper", "app/util_a.py", 1, 6) not in edges.get(("rebound", 5), [])


def test_star_import_of_a_package_reexport_reaches_the_class(resolved):
    edges, _ = resolved
    assert edges[("star_pkg", 5)] == [("User", "app/models/user.py", 1, 6)]


@pytest.mark.parametrize("caller,line", [
    ("star_two", 5),     # two `*` modules define the name
    ("star_ext", 5),     # the `*` module is outside the repository
    ("star_var", 5),     # the `*` module binds the name only as a variable
    ("star_nested", 5),  # ... only as a nested def
    ("star_nested", 6),  # ... only as a method
])
def test_star_import_without_one_definition_keeps_general_resolution(resolved, caller, line):
    edges, diagnostics = resolved
    assert caller not in {d["caller_name"] for d in diagnostics if d["reason"] == "python_import_target_unresolved"}
    assert edges.get((caller, line))
    assert all(tier != 6 for _name, _target, _line, tier in edges[(caller, line)])
