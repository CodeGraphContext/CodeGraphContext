"""Wails v2 bindings: generated JavaScript -> bound Go method CALLS edges, generated model -> Go struct MAPS_TO edges.

`wails generate module` writes `frontend/wailsjs/go/<package>/<Struct>.js`, and
every function there forwards to the bound Go method:

    export function Login(arg1, arg2) {
      return window['go']['auth']['Auth']['Login'](arg1, arg2);
    }

Wails registers each bound struct under its Go package name and type name, so a
binding names its Go method exactly unless two indexed packages share that
package name. The packages of the Wails app (the directory holding wails.json) go
first, then those they import, directly or not. Its own `main` package and the
packages that one imports narrow the candidates further; a remaining tie emits
nothing rather than a guess. A method the bound struct has from an embedded one is
the target as well, if it is indexed.

`wailsjs/go/models.ts` declares a class (an interface, if wails.json says so) for every
struct the bound methods exchange, in a namespace of the name of the Go package:

    export namespace auth {
        export class User { ... }
    }
"""

import bisect
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from ....utils.tree_sitter_manager import get_tree_sitter_manager
from ...languages.js_module_scope import inner_expression
from ...languages.packed import unpack
from .go_packages import GoPackages, receiver_type
from .go_types import GoTypes
from .javascript_import_targets import JS_FAMILY, JavascriptImportTargets
from .python_import_targets import _resolved_posix

# `.auth`, `?.auth`, `!.auth` or `["auth"]`
_MEMBER = r"""\s*!?\s*(?:\??\.\s*%s|(?:\?\.\s*)?\[\s*['"]%s['"]\s*\])"""
# TypeScript does not know `window.go`: `(window as any).go`
_WINDOW = r"(?:\(\s*(?:<[^<>()]*>\s*)?window(?:\s+as\s+[^()]*)?\s*\)|\bwindow\b)" + _MEMBER % ("go", "go")
_PART = _MEMBER % (r"([\w$]+)", r"([\w$]+)")
BINDING = re.compile(_WINDOW + _PART * 3 + r"\s*!?\s*(?:\?\.\s*)?\(")
# of `const app = window.go.main.App` and `const { Login, Quit: leave } = window.go.main.App`
_STRUCT = re.compile(_WINDOW + _PART * 2 + r"\s*!?")
_ALIAS = re.compile(r"=\s*" + _STRUCT.pattern + r"\s*(?=[;\n]|$)")
_GLOBALS = ("window", "globalThis", "self", "top", "parent")
_NAMESPACE = re.compile(r"^export namespace (\w+) \{", re.MULTILINE)


class WailsBridge:
    """Exported Go methods and structs by the name of their package, and which of them an app binds."""

    def __init__(self, all_file_data: Iterable[Dict[str, Any]], go_types: Optional[GoTypes] = None):
        self.files, self.types = all_file_data, go_types
        self.keys: Dict[tuple, tuple] = {}  # (path, line) of a method -> its key in `methods`
        self.methods: Dict[tuple, List[tuple]] = defaultdict(list)
        self.structs: Dict[tuple, List[tuple]] = defaultdict(list)
        self.generics: Dict[str, set] = defaultdict(set)
        self.main_files: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.app_roots: Dict[Path, Optional[Path]] = {}
        self.imports: Dict[Path, set] = defaultdict(set)  # directory of a package -> what it imports
        self._built: Dict[Path, set] = {}
        self.packages = GoPackages()
        for fd in all_file_data:
            if fd.get("lang") != "go" or str(fd.get("path", "")).endswith("_test.go"):
                continue
            path = _resolved_posix(fd["path"])
            package = fd.get("package_name")
            self.imports[Path(path).parent].update(imp.get("source") for imp in fd.get("imports") or ())
            if package == "main":
                self.main_files[Path(path).parent.as_posix()].append(fd)
            for fn in fd.get("functions") or ():
                name, receiver = fn.get("name"), receiver_type(fn)
                if package and receiver and name and name[0].isupper():
                    self.methods[(package, receiver, name)].append((path, fn))
                    self.keys[(path, fn.get("line_number"))] = package, receiver, name
            types = unpack(fd["go_types"]["declared"])["types"] if fd.get("go_types") and fd.get("structs") else {}
            for struct in fd.get("structs") or ():
                self.structs[(package, struct["name"])].append((path, struct))
                if struct["name"] in types and types[struct["name"]][0]:
                    self.generics[package].add(struct["name"])

    def app_root(self, directory: Path) -> Optional[Path]:
        """The closest directory at or above *directory* that holds a wails.json, beside Go code if there is such."""
        if directory not in self.app_roots:
            # `wails build` builds the package beside its wails.json: one in `frontend` is a mere copy
            roots = [d for d in (directory, *directory.parents) if (d / "wails.json").is_file()]
            beside_go = (d for d in roots if d in self.imports)
            self.app_roots[directory] = next(beside_go, roots[0] if roots else None)
        return self.app_roots[directory]

    def targets(self, binding_file: str, package: str, struct: str, method: str) -> List[tuple]:
        """[(path, function record)] of the Go method a binding names; empty when none or a tie is left."""
        methods = self.methods.get((package, struct, method), [])
        structs = self._of_app(binding_file, package, self.structs.get((package, struct), []))
        if not structs:
            return self._of_app(binding_file, package, methods)
        directory = Path(structs[0][0]).parent
        own = [(path, fn) for path, fn in methods if Path(path).parent == directory]
        if own:
            return own
        # a method the struct has from an embedded one
        for path, _struct in structs:
            self.types = self.types or GoTypes(self.files)
            promoted = self.types.method_of(path, struct, method)
            if promoted in self.keys:
                directory = Path(promoted[0]).parent
                return [(p, fn) for p, fn in self.methods[self.keys[promoted]] if Path(p).parent == directory]
        return []

    def model_targets(self, models_file: str, package: str, model: str) -> List[tuple]:
        """[(path, struct record)] of the Go struct a generated model mirrors; empty when none or a tie is left."""
        name = model
        if (package, name) not in self.structs:
            # `Page[example.com/app/auth.User]` is written as `Page_example_com_app_auth_User_`
            generic = [g for g in self.generics[package] if model.startswith(g + "_") and model.endswith("_")]
            name = max(generic, key=len, default=model)
        return self._of_app(models_file, package, self.structs.get((package, name), []))

    def _of_app(self, binding_file: str, package: str, candidates: List[tuple]) -> List[tuple]:
        """The *candidates* of the one package of that name the app of *binding_file* binds."""
        by_dir = defaultdict(list)
        for path, fn in candidates:
            by_dir[Path(path).parent].append((path, fn))
        root = self.app_root(Path(binding_file).parent) if by_dir else None
        if root is not None:
            inside = {d: v for d, v in by_dir.items() if d == root or root in d.parents}
            by_dir = inside or {d: v for d, v in by_dir.items() if d in self._packages_of_app(root)}
            if len(by_dir) > 1:
                imported = {
                    imp.get("source")
                    for fd in self.main_files.get(root.as_posix(), ())
                    for imp in fd.get("imports") or ()
                }
                located = {source: self.packages.locate(root, source) for source in imported if source}
                elsewhere = {source for source, directory in located.items() if directory is None}
                hit = {
                    d: v
                    for d, v in by_dir.items()
                    if (
                        d == root
                        if package == "main"
                        else d in located.values() or self.packages.import_path(d) in elsewhere
                    )
                }
                by_dir = hit or by_dir
        # Build-tagged twins (`x_windows.go`, `x_linux.go`) share one directory.
        return next(iter(by_dir.values())) if len(by_dir) == 1 else []

    def _packages_of_app(self, root: Path) -> set:
        """The directories of the indexed packages the app in *root* consists of or imports, directly or not."""
        if root in self._built:
            return self._built[root]
        by_import_path = defaultdict(list)
        for directory in self.imports:
            by_import_path[self.packages.import_path(directory)].append(directory)
        found = {directory for directory in self.imports if directory == root or root in directory.parents}
        queue = list(found)
        while queue:
            directory = queue.pop()
            for source in filter(None, self.imports[directory]):
                located = self.packages.locate(directory, source)
                for imported in [located] if located else by_import_path.get(source, ()):
                    if imported in self.imports and imported not in found:
                        found.add(imported)
                        queue.append(imported)
        self._built[root] = found
        return found


def model_affixes(config: Path) -> tuple:
    """(prefix, suffix) a wails.json gives the names of the models."""
    try:
        generation = json.loads(config.read_text(encoding="utf-8"))["bindings"]["ts_generation"]
        return generation.get("prefix") or "", generation.get("suffix") or ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "", ""


def build_wails_model_links(all_file_data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """MAPS_TO edges from the models Wails generates for the frontend to the Go structs they mirror."""
    bridge = None
    links: List[Dict[str, Any]] = []
    for fd in all_file_data:
        path = _resolved_posix(fd["path"])
        if not path.endswith("/wailsjs/go/models.ts"):
            continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        namespaces = [(text.count("\n", 0, m.start()) + 1, m.group(1)) for m in _NAMESPACE.finditer(text)]
        if bridge is None:
            bridge = WailsBridge(all_file_data)
        root = bridge.app_root(Path(path).parent)
        prefix, suffix = model_affixes(root / "wails.json") if root else ("", "")
        for label, key in (("Class", "classes"), ("Interface", "interfaces")):
            for model in fd.get(key) or ():
                name, line = model["name"], model["line_number"]
                above = bisect.bisect_right(namespaces, (line, ""))
                if not above or not (name.startswith(prefix) and name.endswith(suffix)):
                    continue
                go_name = name[len(prefix) : len(name) - len(suffix)]
                links.extend(
                    {
                        "label": label,
                        "name": name,
                        "path": path,
                        "line_number": line,
                        "struct_name": struct["name"],
                        "struct_path": struct_path,
                        "struct_line_number": struct["line_number"],
                    }
                    for struct_path, struct in bridge.model_targets(path, namespaces[above - 1][1], go_name)
                )
    return links


def _root_of(node) -> Optional[Any]:
    """The `window` of `(window as any).go.main.App`, or whatever else a member is reached from."""
    while node is not None and (inner := inner_expression(node)) is not None:
        if inner.type == "type_assertion":  # `<any>window`
            node = inner.named_children[-1]
        elif inner.type in ("member_expression", "subscript_expression"):
            node = inner.child_by_field_name("object")
        else:
            return inner
    return None


def _is_of_browser(path: str, root: Optional[Any], targets: JavascriptImportTargets) -> bool:
    """Whether a `window.go` that is reached from *root* is the one Wails makes, and not that of a mock: `dom.window`, or
    a `window` that the file declares or imports itself."""
    name = root.text.decode("utf-8", errors="ignore") if root is not None and root.type == "identifier" else ""
    if name not in _GLOBALS:
        return False
    declaration = targets.declarations(path).of(root)
    if declaration is None:
        imports = targets.files[path].get("imports") or ()
        return all((imp.get("alias") or imp.get("name")) != name for imp in imports)
    if declaration.type == "variable_declarator":  # `const window = globalThis.window as any`
        value = _root_of(declaration.child_by_field_name("value"))
        return value is not None and value.type == "identifier" and value.text.decode("utf-8", errors="ignore") in _GLOBALS
    # `(function (window) {...})(window)`
    function = declaration
    while function.parent is not None and function.parent.type == "parenthesized_expression":
        function = function.parent
    call = function.parent if function.parent is not None and function.parent.type == "call_expression" else None
    arguments = call.child_by_field_name("arguments") if call and call.child_by_field_name("function") == function else None
    return arguments is not None and re.search(rb"\b(?:window|globalThis|self)\b", arguments.text) is not None


def _calls_of_aliases(path: str, targets: JavascriptImportTargets) -> List[tuple]:
    """[(line, call as written, package, struct, method)] of the calls through a constant that holds a bound struct or
    its methods."""
    found, names = [], targets.declarations(path)
    queue = [(root, frozenset()) for root in targets.trees(path)] + targets.markup_with_script(path)
    while queue:
        node, hidden = queue.pop()
        queue.extend((child, hidden) for child in node.named_children)
        callee = inner_expression(node.child_by_field_name("function")) if node.type == "call_expression" else None
        is_member = callee is not None and callee.type == "member_expression"
        holder = inner_expression(callee.child_by_field_name("object")) if is_member else callee
        is_name = holder is not None and holder.type == "identifier" and holder.text.decode("utf-8", "ignore") not in hidden
        declaration = names.of(holder) if is_name else None
        if declaration is None or declaration.type != "variable_declarator" or not declaration.parent.text.startswith(b"const"):
            continue
        value = declaration.child_by_field_name("value")
        bound = _STRUCT.fullmatch(value.text.decode("utf-8", errors="ignore")) if value else None
        name = callee.child_by_field_name("property") if is_member else holder
        pattern, method = declaration.child_by_field_name("name"), name.text
        if pattern.type == "object_pattern" and not is_member:  # `const { Login, Quit: leave } = ...`
            keys = {
                (entry.child_by_field_name("value") or entry).text: (entry.child_by_field_name("key") or entry).text
                for entry in pattern.named_children
            }
            method = keys.get(name.text)
        elif pattern.type != "identifier" or not is_member:
            continue
        if bound and method and _is_of_browser(path, _root_of(value), targets):
            parts = (part for part in bound.groups() if part)
            found.append((name.start_point[0] + 1, callee.text.decode("utf-8", errors="ignore") + "(", *parts, method.decode()))
    return found


def _call_at(root, start, end) -> Optional[Any]:
    """The call of which the arguments begin with the `(` between two places of a tree, None if it opens none there: the
    text of a call may stand in a string or a comment."""
    node = root.descendant_for_point_range(start, end)
    arguments = node.parent if node is not None and node.type == "(" else None
    call = arguments.parent if arguments is not None and arguments.type == "arguments" else None
    return call if call is not None and call.type == "call_expression" else None


class _Calls:
    """The calls in the scripts of a file and in the markup of a component."""

    def __init__(self, path: str, lang: str, text: str, line_starts: List[int], targets: JavascriptImportTargets):
        self.path, self.text, self.line_starts, self.targets = path, text, line_starts, targets
        self.lang = lang

    def at(self, offset: int) -> Optional[Any]:
        """The call of which the `(` stands at *offset* of the text."""
        row = bisect.bisect_right(self.line_starts, offset) - 1
        column = len(self.text[self.line_starts[row] : offset].encode("utf-8"))
        for root in self.targets.trees(self.path):
            if call := _call_at(root, (row, column), (row, column + 1)):
                return call
        return self._in_markup((row, column), (row, column + 1)) if self.lang in ("vue", "svelte") else None

    def _in_markup(self, start, end) -> Optional[Any]:
        """The same for the code in the markup."""
        for code in self.targets.markup(self.path):
            if call := _call_at(code.root, start, end):
                root = _root_of(call.child_by_field_name("function"))
                return None if root is not None and root.text.decode("utf-8", errors="ignore") in code.hidden else call
        return None


def wails_bridge_calls(
    all_file_data: List[Dict[str, Any]],
    emitted: Optional[set] = None,
    diagnostics: Optional[List[Dict[str, Any]]] = None,
    go_types: Optional[GoTypes] = None,
) -> List[Dict[str, Any]]:
    """CALLS edges from the functions that call `window.go` bindings to the bound Go methods."""
    bridge = modules = None
    edges: List[Dict[str, Any]] = []
    if not any(fd.get("lang") == "go" for fd in all_file_data):
        return edges

    def imports() -> JavascriptImportTargets:
        nonlocal modules
        modules = modules or JavascriptImportTargets(all_file_data)
        return modules

    for fd in all_file_data:
        if fd.get("lang") not in JS_FAMILY:
            continue
        path = _resolved_posix(fd["path"])
        if emitted is not None and path not in emitted:
            continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        matches = list(BINDING.finditer(text))
        through = _calls_of_aliases(path, imports()) if _ALIAS.search(text) else []
        if not matches and not through:
            continue
        if bridge is None:
            bridge = WailsBridge(all_file_data, go_types)
        line_starts = [0] + [m.end() for m in re.finditer("\n", text)]
        functions = [fn for fn in fd.get("functions") or () if fn.get("line_number") and fn.get("end_line")]
        calls = _Calls(path, fd["lang"], text, line_starts, imports())

        def caller_at(line: int) -> Optional[Dict[str, Any]]:
            enclosing = [fn for fn in functions if fn["line_number"] <= line <= fn["end_line"]]
            return max(enclosing, key=lambda fn: fn["line_number"], default=None)

        # [(line, call as written, package, struct, method)]
        found = list(through)
        for match in matches:
            package, struct, method = (g for g in match.groups() if g)
            line = bisect.bisect_right(line_starts, match.start())
            call = calls.at(match.end() - 1)
            if call is None or not _is_of_browser(path, _root_of(call.child_by_field_name("function")), calls.targets):
                continue
            found.append((line, match.group(0), package, struct, method))
        for line, written, *bound in found:
            caller, targets = caller_at(line), bridge.targets(path, *bound)
            if not targets and diagnostics is not None:
                diagnostics.append(
                    {
                        "reason": "wails_binding_unresolved",
                        "caller_name": caller and caller["name"],
                        "caller_file_path": path,
                        "line_number": line,
                        "full_call_name": written,
                        "call_kind": "wails_binding",
                        "candidates": len(bridge.methods.get(tuple(bound), ())),
                    }
                )
            # outside of any function, as in the `onMounted(() => ...)` of a component, the call belongs to the file
            source = {"type": "file"}
            if caller:
                source = {"type": "function", "caller_name": caller["name"], "caller_line_number": caller["line_number"]}
            for target_path, fn in targets:
                edges.append(
                    {
                        **source,
                        "caller_file_path": path,
                        "called_name": fn["name"],
                        "called_file_path": target_path,
                        "called_line_number": fn.get("line_number"),
                        "called_context": fn.get("class_context") or "",
                        "line_number": line,
                        "args": [],
                        "full_call_name": written,
                        "resolution_tier": 5,
                        "resolution_method": "wails_binding",
                    }
                )
    return edges
