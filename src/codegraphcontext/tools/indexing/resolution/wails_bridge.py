"""Wails bindings: generated JavaScript -> bound Go method CALLS edges, generated model -> Go struct MAPS_TO edges.

Wails v2: `wails generate module` writes `frontend/wailsjs/go/<package>/<Struct>.js`, and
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

Wails v3: `wails3 generate bindings` writes a directory for every Go package, named by its import
path, `frontend/bindings/example.com/app/auth`, with a file for every service and one for the models:

    export function Login(name: string): $CancellablePromise<User> {
        return $Call.ByID(11507596, name);
    }

The id is a hash of `example.com/app/auth.Auth.Login`, or what `//wails:id` above the method says; with
`-names` it is `$Call.ByName("example.com/app/auth.Auth.Login", name)`. So the directory, the file and the
function name the method, and the id proves it.

Code written by hand calls by name as well, and often puts the name together: `Call.ByName(SERVICE + "Login")`.
`js_constants.py` tells the name if it is made of constants.
"""

import bisect
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from ....utils.tree_sitter_manager import get_tree_sitter_manager
from ...languages.js_module_scope import inner_expression
from ...languages.packed import unpack
from .go_packages import GoPackages, receiver_type
from .go_types import GoTypes
from .javascript_import_targets import JS_FAMILY, JavascriptImportTargets
from .js_constants import JsConstants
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
CALL_V3 = re.compile(r"\bCall\s*\.\s*ByID\s*\((?=\s*(\d+))")
_BY_NAME = re.compile(r"(?:await\s+)?(?:[\w$]+\s*\??\.\s*)*?([\w$]+)\s*\??\.\s*ByName\b")
_LITERAL = re.compile(r"""(['"`])([^'"`\s\\$]+)\1""")
_GENERATED_V3 = "Cynhyrchwyd y ffeil hon yn awtomatig"  # the first line of every file v3 writes
_HOST = re.compile(r"\w[\w-]*(?:\.\w[\w-]*)+")  # the first element of an import path from outside, `github.com`
_OWN_ID = re.compile(r"//wails:id\s+(\d+)\s*$")


def _binding_id(name: str) -> int:
    """The id Wails v3 gives the method of this full name: FNV-1a, 32 bits."""
    value = 0x811C9DC5
    for byte in name.encode():
        value = (value ^ byte) * 0x01000193 & 0xFFFFFFFF
    return value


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
        self.names: Dict[Path, set] = defaultdict(set)  # directory -> the name of the package there
        self.receivers: Dict[Path, set] = defaultdict(set)  # directory of a package -> types with a method
        self._import_paths: Optional[Dict[str, List[Path]]] = None
        self._bound: Dict[Path, Optional[tuple]] = {}
        self.packages = GoPackages()
        for fd in all_file_data:
            if fd.get("lang") != "go" or str(fd.get("path", "")).endswith("_test.go"):
                continue
            path = _resolved_posix(fd["path"])
            package = fd.get("package_name")
            self.names[Path(path).parent].add(package)
            self.imports[Path(path).parent].update(imp.get("source") for imp in fd.get("imports") or ())
            if package == "main":
                self.main_files[Path(path).parent.as_posix()].append(fd)
            for fn in fd.get("functions") or ():
                name, receiver = fn.get("name"), receiver_type(fn)
                if package and receiver and name and name[0].isupper():
                    self.methods[(package, receiver, name)].append((path, fn))
                    self.keys[(path, fn.get("line_number"))] = package, receiver, name
                    self.receivers[Path(path).parent].add(receiver)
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
        return self._methods_in(Path(structs[0][0]).parent, package, struct, method)

    def _methods_in(self, directory: Path, package: str, struct: str, method: str) -> List[tuple]:
        """[(path, function record)] of the *method* of a type of the package in *directory*."""
        methods = self.methods.get((package, struct, method), ())
        own = [(path, fn) for path, fn in methods if Path(path).parent == directory]
        if own:
            return own
        # a method the struct has from an embedded one
        for path, _struct in self.structs.get((package, struct), ()):
            if Path(path).parent != directory:
                continue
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

    def targets_v3(self, binding_file: str, function: str, number: str, full_name: str) -> List[tuple]:
        """[(path, function record)] of the Go method that Wails v3 calls by *number* or by *full_name*."""
        if full_name:
            if full_name.count(".") < 2:
                return []
            import_path, struct, method = full_name.rsplit(".", 2)
            directory = self.package_of_bindings(binding_file)
            if import_path != "main":
                directory = self._directory(binding_file, import_path)
            elif "main" not in self.names.get(directory, ()):  # code written by hand, which does not tell the program
                programs = (Path(d) for d in self.main_files)
                directory = self._closest(binding_file, [d for d in programs if self._methods_in(d, "main", struct, method)])
            packages = sorted(self.names.get(directory, ()), key=str)
            found = (self._methods_in(directory, package, struct, method) for package in packages)
            return next(filter(None, found), [])
        directory = self.package_of_bindings(binding_file)
        stem = Path(binding_file).name.partition(".")[0]
        for package in sorted(self.names.get(directory, ()), key=str):
            import_path = "main" if package == "main" else self._bound[Path(binding_file).parent][1]
            structs = {name for of, name in self.structs if of == package} | self.receivers[directory]
            for struct in (name for name in structs if name.lower() == stem):
                found = self._methods_in(directory, package, struct, function)
                expected = _binding_id(f"{import_path}.{struct}.{function}")
                if found and (int(number) == expected or int(number) == self._own_id(*found[0])):
                    return found
        return []

    def package_of_bindings(self, binding_file: str) -> Optional[Path]:
        """The directory of the Go package whose import path ends the path to *binding_file*, None if there is none."""
        parent = Path(binding_file).parent
        if parent not in self._bound:
            parts = parent.parts[1:]
            found = ((self._directory(binding_file, path), path) for path in ("/".join(parts[i:]) for i in range(len(parts))))
            self._bound[parent] = next((pair for pair in found if pair[0]), None)
        return self._bound[parent][0] if self._bound[parent] else None

    def _directory(self, binding_file: str, import_path: str) -> Optional[Path]:
        """The directory of the indexed package *import_path*, as the frontend that has *binding_file* sees it."""
        located = self.packages.locate(Path(binding_file).parent, import_path)
        if located in self.names:
            return located
        if self._import_paths is None:
            self._import_paths = defaultdict(list)
            for directory in self.names:
                self._import_paths[self.packages.import_path(directory)].append(directory)
        return self._closest(binding_file, self._import_paths.get(import_path, ()))

    @staticmethod
    def _closest(binding_file: str, directories: Iterable[Path]) -> Optional[Path]:
        """The one that shares the longest path with *binding_file*, None if several do."""
        above = Path(binding_file).parents
        shared = {d: next(-i for i, parent in enumerate(above) if parent == d or parent in d.parents) for d in directories}
        best = [d for d, rank in shared.items() if rank == max(shared.values())]
        return best[0] if len(best) == 1 else None

    def _own_id(self, path: str, fn: Dict[str, Any]) -> Optional[int]:
        """The id a `//wails:id` in the comment above the method gives it."""
        try:
            above = Path(path).read_text(encoding="utf-8", errors="ignore").split("\n")[: fn["line_number"] - 1]
        except OSError:
            return None
        for line in reversed(above):
            if not line.startswith("//"):
                return None
            if match := _OWN_ID.match(line):
                return int(match.group(1))
        return None

    def model_targets_v3(self, models_file: str, model: str) -> List[tuple]:
        """[(path, struct record)] of the Go struct a model of Wails v3 mirrors."""
        directory = self.package_of_bindings(models_file)
        if directory:
            # no id proves it: `bindings/github.com/a/log` is not the package `log` of the repository
            parent = Path(models_file).parent
            import_path = self._bound[parent][1]
            above = parent.parents[import_path.count("/")]
            parts = above.relative_to(os.path.commonpath((above, directory))).parts
            start = max((i for i, part in enumerate(parts, 1) if part.startswith("bindings")), default=0)
            if not _HOST.fullmatch(import_path.split("/")[0]) and any(map(_HOST.fullmatch, parts[start:])):
                return []
        structs = (found for package in self.names.get(directory, ()) for found in self.structs.get((package, model), ()))
        return [(path, struct) for path, struct in structs if Path(path).parent == directory]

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
    if not any(fd.get("lang") == "go" for fd in all_file_data):
        return links
    for fd in all_file_data:
        if fd.get("lang") not in JS_FAMILY or not (fd.get("classes") or fd.get("interfaces")):
            continue
        path = _resolved_posix(fd["path"])
        v2 = path.endswith("/wailsjs/go/models.ts")
        try:
            with open(path, encoding="utf-8", errors="ignore") as file:
                text = file.read() if v2 else file.readline() + file.readline()
        except OSError:
            continue
        if not v2 and _GENERATED_V3 not in text:
            continue
        namespaces = [(text.count("\n", 0, m.start()) + 1, m.group(1)) for m in _NAMESPACE.finditer(text)]
        if bridge is None:
            bridge = WailsBridge(all_file_data)
        root = bridge.app_root(Path(path).parent) if v2 else None
        prefix, suffix = model_affixes(root / "wails.json") if root else ("", "")
        for label, key in (("Class", "classes"), ("Interface", "interfaces")):
            for model in fd.get(key) or ():
                name, line = model["name"], model["line_number"]
                if v2:
                    above = bisect.bisect_right(namespaces, (line, ""))
                    if not above or not (name.startswith(prefix) and name.endswith(suffix)):
                        continue
                    go_name = name[len(prefix) : len(name) - len(suffix)]
                    structs = bridge.model_targets(path, namespaces[above - 1][1], go_name)
                else:
                    structs = bridge.model_targets_v3(path, name)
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
                    for struct_path, struct in structs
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

    def is_of_runtime(self, call, constants: JsConstants) -> bool:
        """Whether the `Call` of `Call.ByName(...)` may be that of Wails, and no parameter or other object of the name."""
        receiver = inner_expression(call.child_by_field_name("function").child_by_field_name("object"))
        while receiver is not None and receiver.type == "member_expression":
            receiver = inner_expression(receiver.child_by_field_name("object"))
        declaration = constants.origin(self.path, receiver) if receiver is not None and receiver.type == "identifier" else None
        if declaration is None:
            return True
        value = declaration.child_by_field_name("value") if declaration.type == "variable_declarator" else None
        return value is not None and value.type != "object" and b"wails" in value.text  # `const { Call } = window.wails`


def _calls_by_name(path: str, fd: Dict[str, Any], text: str, constants: Callable[[], JsConstants]) -> List[tuple]:
    """[(line, name as written, the full name of a Go method, call or None if it is not found)] of the calls
    `Call.ByName(name, ...)` of Wails v3."""
    runtime = {"Call", *(imp.get("alias") for imp in fd.get("imports") or () if imp.get("name") == "Call")}
    found, told = [], None
    for call in fd.get("function_calls") or ():
        called = _BY_NAME.match(call["full_name"]) if call.get("name") == "ByName" and call.get("args") else None
        if not called or called.group(1) not in runtime:
            continue
        line, written = call["line_number"], call["args"][0]
        told = constants().first_arguments(path, "ByName") if told is None else told
        node, name = told.get((line, written), (None, None))
        literal = _LITERAL.fullmatch(written)
        found.append((line, written, literal.group(2) if literal else name, node))
    if fd.get("lang") in ("vue", "svelte") and "ByName" in text:  # the parser records the calls of the scripts only
        for (line, written), (node, name) in constants().first_arguments(path, "ByName", in_markup=True).items():
            called = _BY_NAME.match(node.text.decode("utf-8", errors="ignore"))
            if called and called.group(1) in runtime:
                found.append((line, written, name, node))
    return found


def wails_bridge_calls(
    all_file_data: List[Dict[str, Any]],
    emitted: Optional[set] = None,
    diagnostics: Optional[List[Dict[str, Any]]] = None,
    go_types: Optional[GoTypes] = None,
) -> List[Dict[str, Any]]:
    """CALLS edges from the functions that call a binding, `window.go` or `Call.ByID`, to the bound Go methods."""
    bridge = constants = None
    edges: List[Dict[str, Any]] = []
    if not any(fd.get("lang") == "go" for fd in all_file_data):
        return edges

    def js_constants() -> JsConstants:
        nonlocal constants
        constants = constants or JsConstants([fd for fd in all_file_data if fd.get("lang") in JS_FAMILY])
        return constants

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
        matches = [*BINDING.finditer(text), *CALL_V3.finditer(text)]
        named = _calls_by_name(path, fd, text, js_constants)
        through = _calls_of_aliases(path, js_constants().targets) if _ALIAS.search(text) else []
        if not matches and not named and not through:
            continue
        if bridge is None:
            bridge = WailsBridge(all_file_data, go_types)
        line_starts = [0] + [m.end() for m in re.finditer("\n", text)]
        functions = [fn for fn in fd.get("functions") or () if fn.get("line_number") and fn.get("end_line")]
        calls = _Calls(path, fd["lang"], text, line_starts, js_constants().targets)

        def caller_at(line: int) -> Optional[Dict[str, Any]]:
            enclosing = [fn for fn in functions if fn["line_number"] <= line <= fn["end_line"]]
            return max(enclosing, key=lambda fn: fn["line_number"], default=None)

        found = [  # (line, what is called, the function around it, [(path, function record)], candidates)
            (line, f"Call.ByName({written})", caller_at(line), bridge.targets_v3(path, "", "", name) if name else [], 0)
            for line, written, name, call in named
            if call is None or calls.is_of_runtime(call, js_constants())
        ]
        found += [
            (line, written, caller_at(line), bridge.targets(path, *bound), len(bridge.methods.get(tuple(bound), ())))
            for line, written, *bound in through
        ]
        for match in matches:
            v3 = match.re is CALL_V3
            package, struct, method = (None,) * 3 if v3 else (g for g in match.groups() if g)
            line = bisect.bisect_right(line_starts, match.start())
            call = calls.at(match.end() - 1)
            if call is None or v3 and not calls.is_of_runtime(call, js_constants()):
                continue
            if not v3 and not _is_of_browser(path, _root_of(call.child_by_field_name("function")), calls.targets):
                continue
            caller = caller_at(line)
            if v3:
                targets = bridge.targets_v3(path, caller["name"], match.group(1), "") if caller else []
            else:
                targets = bridge.targets(path, package, struct, method)
            candidates = 0 if v3 else len(bridge.methods.get((package, struct, method), []))
            found.append((line, match.group(0), caller, targets, candidates))
        for line, written, caller, targets, candidates in found:
            if not targets and diagnostics is not None:
                diagnostics.append(
                    {
                        "reason": "wails_binding_unresolved",
                        "caller_name": caller and caller["name"],
                        "caller_file_path": path,
                        "line_number": line,
                        "full_call_name": written,
                        "call_kind": "wails_binding",
                        "candidates": candidates,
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
