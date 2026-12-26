"""String-dispatched Go RPC (`net/rpc` and API-compatible frameworks): call sites -> service methods.

A service is registered with `Register(&T{})`, `RegisterService(x)` or
`RegisterName("N", x)`; each exported method in the method set of what is
registered, `*T` or `T` (promoted methods of embedded structs included, as Go
defines them), of the shape `func (t *T) M(args A, reply *R, ...) error` is then
callable by the string "T.M" (or "N.M"). `net/rpc` itself takes only methods with
these two parameters, of exported or predeclared types; frameworks with its API
may pass more. A client passes that string to an invoker,
`client.Call("T.M", &args, &reply)`, directly or through a wrapper whose
string parameter reaches such an invoker. A name may be a constant or be put
together of constants, `ServiceName + ".M"`.

The registration may stand in a function of the repository that is given the
service, `func Serve(name string, service any) { s.RegisterName(name, service) }`:
then the calls of that function register. It may be given several, `services ...any`,
and a loop may go over them or over a literal, `[]any{&Users{}, &Orders{}}` or a map
with the names. Where the value registered comes from a
function value, `for _, build := range builders { s.Register(build(server)) }`,
the function literals of the package that return `any` tell the services.

A registration in a `_test.go` file belongs to that package's test binary:
it serves only the `_test.go` call sites of the same directory.

A call site is a Go call argument that is exactly the string "T.M" of a
registered method, when the callee is an invoker: a function or function value
taking `(string, any, any)` at that position, a repository function forwarding
that parameter to an invoker, or an unresolved `Call`, `CallWithCodec` and the
like, `Go` or `RPC` with the name in its place.
Logging, permission checks and other plain uses of the string are not calls.

Call sites are also checked by what travels on the wire: the fields of the
client's args / reply type against the server's, matched as the codecs do (gob
by name, json and msgpack by tag or name, ignoring case).

* every client field has a server field of a compatible type: `rpc_wire_match`;
* the types cannot be read or compared, the codec decides whether they fit
  (`int` and `uint`, `[]byte` and `string`), or the client has fields the
  server does not: `rpc_name`, only the name of the call is evidence;
* one field has incompatible types on the two sides, so decoding fails: no edge.

Of several services with one name the one that fits best is taken, and for a call
of the invoker itself the one registered closest to it in the directory tree.
"""

import os.path
import re
from collections import defaultdict
from functools import partial
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .go_build import GoBuild
from .go_calls import GoCalls
from .go_packages import GoPackages, receiver_type
from .go_stdlib import STANDARD_PACKAGES
from .python_import_targets import _resolved_posix

_NAME = re.compile(r"""^(["`])([^"`\\]+\.[A-Z]\w*)\1$""")
_REGISTRARS = frozenset({"Register", "RegisterService", "RegisterName"})
_INVOKER_NAME = re.compile(r"[Cc]all(?![a-z])|(?:[Gg]o|GO|CALL|RPC)$")
_PART_OF_STRING = re.compile(r'''"[^"\\]*"|`[^`]*`|[\w.]+|\S''')
_IDENTIFIER = re.compile(r"[^\W\d]\w*")
_NAME_OF_CONSTANTS = re.compile(r"""\w\s*\+\s*["`][\w.]*\.[A-Z]\w*["`]$""")
_ANY = frozenset({"any", "interface{}"})
_COMPOSITE = re.compile(r"[\w.]+(?:\[[^{}]*\])?\s*\{")
_PREDECLARED = frozenset(
    "any bool byte comparable complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string uint"
    " uint8 uint16 uint32 uint64 uintptr".split()
)
_GO_SIG = re.compile(r"\s*func\s*(?:\([^)]*\)\s*)?(\w+)\s*")
_NUMBERS = {
    **dict.fromkeys("int int8 int16 int32 int64 rune".split(), "signed"),
    **dict.fromkeys("uint uint8 uint16 uint32 uint64 uintptr byte".split(), "unsigned"),
    **dict.fromkeys("float32 float64".split(), "float"),
}
_BASIC = {"string": "string", "bool": "bool", **_NUMBERS}
# From the weakest evidence to the strongest; the weakest one found decides for a pair of types.
_SHAPES = ("conflict", "unknown", "extra_fields", "same_fields")
_MARSHALERS = frozenset(
    "GobEncode GobDecode MarshalBinary UnmarshalBinary MarshalText UnmarshalText MarshalJSON UnmarshalJSON"
    " MarshalMsgpack UnmarshalMsgpack EncodeMsgpack DecodeMsgpack".split()
)
# `[T any, K comparable]`, unlike the array length of `[N]T` or a slice's `[]T`
_TYPE_PARAMS = re.compile(r"\[\s*\w+(?:\s*,\s*\w+)*\s+[A-Za-z_~\[(]")

_GO_LITERAL = r'"(?:\\.|[^"\\\n])*"|`[^`]*`|\'(?:\\.|[^\'\\\n])+\''
_GO_COMMENT_OR_LITERAL = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)|" + _GO_LITERAL, re.DOTALL)
_GO_LITERAL_OR_BRACKET = re.compile(_GO_LITERAL + r"|[()\[\]{}]", re.DOTALL)
_GO_LITERAL_OR_DELIMITER = re.compile(_GO_LITERAL + r"|[()\[\]{},;\n]", re.DOTALL)
_GO_LITERAL_OR_CLAUSE = re.compile(_GO_LITERAL + r"|[()\[\]{}]|\bcase\b|\bdefault\s*:", re.DOTALL)
# the rest of `a, x, b := `, and what may stand before x there; bounded, as x may be in a table of values
_ASSIGNED_AFTER = re.compile(r"[ \t]*(?:,[ \t]*\w+[ \t]*){0,20}:=\s*")
_VAR_AFTER = re.compile(r"(?:[ \t]*,[ \t]*\w+){0,20}[ \t]*(=(?!=)\s*)?")
_NAMES_BEFORE = re.compile(r"(?:\b(var|const|if|for|switch|select)[ \t]+)?((?:\w+[ \t]*,[ \t]*)*)$")
_CLOSING = {"(": ")", "[": "]", "{": "}"}
_GO_LITERAL_OR_DECLARATION = re.compile(_GO_LITERAL + r"|^(?:type|const|var)\b", re.DOTALL | re.MULTILINE)
_GO_LITERAL_FUNC_OR_RETURN = re.compile(_GO_LITERAL + r"|\bfunc[ \t]*\(|\breturn\b", re.DOTALL)
_VARIABLES = re.compile(r"\s*(\w+(?:\s*,\s*\w+)*)\s*")
_RANGED = re.compile(r"range\b\s*")
_INDEXED = re.compile(r"([^\W\d][\w.]*)\[")
_CONTAINER = re.compile(r"\[|map\[|\.\.\.")  # the type of a slice, an array, a map, or of `values ...T`
_KEYED = re.compile(r"(" + _GO_LITERAL + r"|[\w.]+)\s*:\s*")  # an element of a map
_FIELD_NEW = re.compile(r"\bNew:[ \t]*$")  # `sync.Pool{New: `
_GROUP = re.compile(r"\b(?:var|const)\s*\(")
_CONSTANTS = re.compile(r"\s*(\w+(?:\s*,\s*\w+)*)[^=]*=\s*")
_TYPE_NAME = re.compile(r"[^\W\d][\w.]*")
_BUILT_BY_HAND = re.compile(r"^//\s*(?:go:|\+)build\s+(?:ignore|tools)\b", re.MULTILINE)
_RECEIVER = re.compile(r"func\s*\(\s*(\w+)\s+\*?\s*([^\W\d]\w*)")
_FUNC_TYPE = re.compile(r"func\s*\(")
_FUNC_LITERAL = re.compile(r"(?<!^)\bfunc[ \t]*\(")  # not the receiver of the method the text begins with
_STRUCT_TYPE = re.compile(r"struct\s*\{")
_INTERFACE_TYPE = re.compile(r"interface\s*\{")
_OPAQUE_TYPE = re.compile(r"(?:func\s*\(|chan\b|<-)")

TypeRef = Tuple[str, str]  # (Go type text, path of the file it is written in)


def _blank_comments(source: str) -> str:
    """Go source with its comments replaced by a space, line numbers kept."""
    return _GO_COMMENT_OR_LITERAL.sub(
        lambda m: (" " + "\n" * m.group(0).count("\n")) if m.group(0).startswith(("//", "/*")) else m.group(0), source
    )


def _balanced(text: str, i: int) -> int:
    """Index just past the bracket group opening at text[i]; brackets in literals do not count."""
    stack = []
    for m in _GO_LITERAL_OR_BRACKET.finditer(text, i):
        token = m.group(0)
        if token in _CLOSING:
            stack.append(_CLOSING[token])
        elif stack and token == stack[-1]:
            stack.pop()
            if not stack:
                return m.end()
    return len(text)


def _type_expr(text: str, i: int = 0) -> Tuple[str, int]:
    """The Go type expression starting at text[i] and the index past it."""
    n = len(text)
    while i < n and text[i] in " \t":
        i += 1
    start = i
    while i < n and text[i] == "*":
        i += 1
    if text.startswith("[]", i):
        _, end = _type_expr(text, i + 2)
        return text[start:end], end
    if text.startswith("map[", i):
        end = _balanced(text, i + 3)
        _, end = _type_expr(text, end)
        return text[start:end], end
    if text.startswith("[", i):  # array
        end = _balanced(text, i)
        _, end = _type_expr(text, end)
        return text[start:end], end
    if _FUNC_TYPE.match(text, i):
        end = _balanced(text, text.index("(", i))
        result = end
        while result < n and text[result] in " \t":
            result += 1
        if text.startswith("(", result):
            return text[start : _balanced(text, result)], _balanced(text, result)
        _, after = _type_expr(text, result)
        return (text[start:after], after) if after > result else (text[start:end], end)
    for word in ("struct", "interface"):
        if re.match(word + r"\s*\{", text[i : i + 40]):
            brace = text.index("{", i)
            end = _balanced(text, brace)
            return text[start:end], end
    m = re.compile(r"[^\W\d][\w.]*").match(text, i)
    if not m:
        return "", start
    end = m.end()
    if end < n and text[end] == "[" and m.group(0) not in ("map",):  # generic instance
        end = _balanced(text, end)
    return text[start:end], end


def _top_level(text: str, separators: str, start: int = 0) -> Iterator[int]:
    """Indexes of the *separators* outside brackets and literals; the last one is the end of the group *start* is in."""
    depth = 0
    for m in _GO_LITERAL_OR_DELIMITER.finditer(text, start):
        token = m.group(0)
        if token in _CLOSING:
            depth += 1
        elif token in _CLOSING.values():
            depth -= 1
            if depth < 0:
                yield m.start()
                return
        elif depth == 0 and token in separators:
            yield m.start()


def _split_top(text: str, separators: str = ",") -> List[str]:
    """The non-empty parts of *text* between top-level separators."""
    parts, start = [], 0
    for end in _top_level(text, separators):
        parts.append(text[start:end])
        start = end + 1
    return [part.strip() for part in (*parts, text[start:]) if part.strip()]


def _entries(literal: str) -> List[Tuple[Optional[str], str]]:
    """[(key or None, value)] of the elements of `[]any{&A{}}` or `map[string]any{"A": &A{}}`."""
    type_text, end = _type_expr(literal)
    if not _CONTAINER.match(type_text) or not literal[end:].lstrip().startswith("{"):
        return []
    start = literal.index("{", end)
    entries = []
    for element in _split_top(literal[start + 1 : _balanced(literal, start) - 1], ",\n"):
        keyed = _KEYED.match(element) if type_text.startswith("map") else None
        entries.append((keyed[1], element[keyed.end() :]) if keyed else (None, element))
    return entries


def _split_fields(body: str) -> List[str]:
    """The field lines of a struct body, or the specs of a `type (...)` group."""
    return _split_top(body, "\n;")


def _untagged(line: str) -> Tuple[str, str]:
    """A field of a struct without its tag, and the tag."""
    m = re.search(r"`([^`]*)`\s*$", line) or re.search(r'"((?:[^"\\]|\\.)*)"\s*$', line)
    return (line[: m.start()].strip(), m.group(1)) if m else (line, "")


def _field(line: str, is_sent: bool = True) -> List[Tuple[str, str, str, bool]]:
    """(wire key, Go name, type text, embedded) of one struct field line; unsent fields are left out if *is_sent*."""
    line, tag = _untagged(line)
    keys = [m.group(1) for m in (re.search(rf'{codec}:"([^",]+)', tag) for codec in ("msgpack", "json")) if m]
    key = keys[0] if keys else None
    if key == "-" and is_sent:
        return []
    names_m = re.match(r"^([^\W\d]\w*(?:\s*,\s*[^\W\d]\w*)*)\s+(?=\S)", line)
    if not names_m:
        # embedded: flattened into the outer struct unless a tag names it
        name = line.lstrip("*").split("[", 1)[0].rpartition(".")[2]
        return [(key or name, name, line.strip(), key is None)]
    type_text = line[names_m.end() :].strip()
    names = [n.strip() for n in names_m.group(1).split(",")]
    return [(key or n, n, type_text, False) for n in names if n[:1].isupper() or not is_sent]


def _go_params(text: str) -> List[Tuple[Optional[str], str]]:
    """`a, b *T, c string` -> [(a, *T), (b, *T), (c, string)]; unnamed -> (None, type)."""
    items = _split_top(text)
    if not items:
        return []

    def named(item):
        m = re.match(r"^[^\W\d]\w*\s+(\S.*)$", item)
        return bool(m) and item.split(None, 1)[0] not in ("map", "chan", "func", "struct", "interface")

    if not any(named(item) for item in items):
        return [(None, item) for item in items]
    out, pending = [], []
    for item in items:
        if named(item):
            name, type_text = item.split(None, 1)
            for n in pending + [name]:
                out.append((n, type_text.strip()))
            pending = []
        else:
            pending.append(item)
    return out


class _GoSource:
    """Signatures, type declarations and package directories read from Go source text."""

    def __init__(self, all_file_data):
        self.texts: Dict[str, str] = {}
        self.line_lists: Dict[str, List[str]] = {}
        self.bodies: Dict[Tuple[str, int], Tuple[str, List[int]]] = {}
        self.files: Dict[str, Dict[str, Any]] = {}
        self.package_files: Dict[str, List[str]] = defaultdict(list)
        self.import_dirs: Dict[str, str] = {}
        self.package_names: Dict[str, str] = {}
        self.types: Dict[Tuple[str, str], Tuple[str, str, str]] = {}
        self._scanned: set = set()
        self._constants: Dict[str, Dict[str, List[Tuple[str, str]]]] = {}
        self._variables: Dict[str, Dict[str, List[Tuple[str, str, str]]]] = {}
        self.packages = GoPackages()
        names: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
        for fd in all_file_data:
            if fd.get("lang") != "go":
                continue
            path = _resolved_posix(fd["path"])
            self.files[path] = fd
            directory = Path(path).parent
            if fd.get("package_name") and not path.endswith("_test.go"):
                names[directory.as_posix()][fd["package_name"]].append(path)
            import_path = self.packages.import_path(directory)
            if import_path:
                self.import_dirs.setdefault(import_path, directory.as_posix())
        for directory, paths in names.items():
            # a program built by hand, `//go:build ignore` and mostly `package main`, may lie beside the package
            self.package_names[directory] = max(
                sorted(paths),
                key=lambda name: (
                    len(paths) == 1 or not all(map(_built_by_hand, paths[name])),
                    name != "main",
                    len(paths[name]),
                ),
            )
        for path in self.files:
            self.package_files[self.package_of(path)].append(path)

    def package_of(self, path: str) -> str:
        """Key of the package a file belongs to: its directory, or for a second package there (`x_test`,
        the `main` of a generator) the directory and the name."""
        directory = path.rpartition("/")[0]
        name, imported = self.files.get(path, {}).get("package_name"), self.package_names.get(directory)
        return directory if not name or not imported or name == imported else f"{directory}:{name}"

    def directory_of(self, source: str, importer: str) -> Optional[str]:
        """The indexed directory of the package that import path *source* names in file *importer*."""
        located = self.packages.locate(Path(importer).parent, source)
        if located:  # and if it is not indexed, no other copy of the module stands for it
            return located.as_posix() if located.as_posix() in self.package_names else None
        return self.import_dirs.get(source)

    def text(self, path: str) -> str:
        if path not in self.texts:
            try:
                self.texts[path] = _blank_comments(Path(path).read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                self.texts[path] = ""
        return self.texts[path]

    def lines(self, path: str, lo: int, hi: int) -> str:
        if path not in self.line_lists:
            self.line_lists[path] = self.text(path).split("\n")
        return "\n".join(self.line_lists[path][max(0, lo - 1) : hi])

    def body(self, path: str, fn: Dict[str, Any]) -> Tuple[str, List[int]]:
        """The text of a function and the offsets its lines start at."""
        start = fn.get("line_number") or 1
        if (path, start) not in self.bodies:
            text = self.lines(path, start, fn.get("end_line") or start)
            self.bodies[(path, start)] = text, [0, *(m.end() for m in re.finditer("\n", text))]
        return self.bodies[(path, start)]

    def import_of(self, path: str, qualifier: str) -> Optional[str]:
        """Import path a package qualifier names in *path*: its alias, else the package clause name."""
        imports = self.files.get(path, {}).get("imports") or ()
        for imp in imports:
            if imp.get("alias") == qualifier:
                return imp.get("source")
        for imp in imports:
            if imp.get("alias") in (None, ""):
                source = imp.get("source") or ""
                directory = self.directory_of(source, path)
                name = self.package_names.get(directory) if directory else None
                if (name or imp.get("name") or source.rsplit("/", 1)[-1]) == qualifier:
                    return source
        return None

    def import_dir(self, path: str, qualifier: str) -> Optional[str]:
        source = self.import_of(path, qualifier)
        return self.directory_of(source, path) if source else None

    def signature(self, path: str, fn: Dict[str, Any]) -> Optional[Tuple[list, list]]:
        """(params, results) of a declared Go function; None for a closure bound to a name."""
        line = fn.get("line_number") or 0
        if line <= 0:
            return None
        text = self.lines(path, line, fn.get("end_line") or line)
        match = _GO_SIG.match(text)
        if not match or match.group(1) != fn.get("name"):
            return None
        start = _balanced(text, match.end()) if text.startswith("[", match.end()) else match.end()
        if not text.startswith("(", start):
            return None
        end = _balanced(text, start)
        params = _go_params(text[start + 1 : end - 1])
        rest = text[end:].lstrip(" \t")
        if rest.startswith("("):
            return params, _go_params(rest[1 : _balanced(rest, 0) - 1])
        result = _type_expr(rest)[0]
        return params, [(None, result)] if result else []

    def is_of_pointer(self, path: str, fn: Dict[str, Any]) -> bool:
        """Whether a method is declared on `*T`."""
        line = fn.get("line_number") or 1
        receiver = re.match(r"\s*func\s*\(([^)]*)\)", self.lines(path, line, fn.get("end_line") or line))
        return bool(receiver) and "*" in receiver[1]

    def resolve(self, type_text: str, path: str) -> Optional[Tuple[str, str]]:
        """(package key, name) of a named type spelled in *path*; ("@import", name) outside the repository."""
        t = type_text.strip().lstrip("*").split("[", 1)[0]
        if not re.match(r"^[^\W\d][\w.]*$", t):
            return None
        if "." in t:
            qualifier, name = t.split(".", 1)
            source = self.import_of(path, qualifier)
            if not source:
                return None
            return self.directory_of(source, path) or f"@{source}", name
        return self.package_of(path), t

    def declaration(self, ref: Tuple[str, str]) -> Optional[Tuple[str, str, str]]:
        """(kind, payload, path) of a type declared in a package: struct body, alias or defined type."""
        package = ref[0]
        if package not in self._scanned:
            self._scanned.add(package)
            # the last one with a name stays: of twins for several platforms that for linux/amd64
            build = GoBuild("", None)
            for path in sorted(
                self.package_files.get(package, ()),
                key=lambda path: (
                    not path.endswith("_test.go"),
                    GoBuild(path, (self.files[path].get("go_types") or {}).get("build")).included(build.tags),
                ),
            ):
                self._scan_types(path, package)
        return self.types.get(ref)

    def _scan_types(self, path: str, package: str):
        text = self.text(path)
        for m in _GO_LITERAL_OR_DECLARATION.finditer(text):
            if m.group(0) != "type":
                continue
            i = m.end()
            while i < len(text) and text[i] in " \t":
                i += 1
            if i < len(text) and text[i] == "(":
                group_end = _balanced(text, i)
                for spec in _split_fields(text[i + 1 : group_end - 1]):
                    self._spec(spec, path, package)
            else:
                spec, _ = self._spec_extent(text, i)
                self._spec(spec, path, package)

    def constants(self, package: str) -> Dict[str, List[Tuple[str, str]]]:
        """name -> [(expression, path)] of the constants a package declares outside of functions."""
        if package not in self._constants:
            found = self._constants[package] = defaultdict(list)
            for spec, path in self._declared("const", package):
                names = _CONSTANTS.match(spec)
                for name, value in zip(names[1].split(","), _split_top(spec[names.end() :])) if names else ():
                    found[name.strip()].append((value.strip(), path))
        return self._constants[package]

    def variables(self, package: str) -> Dict[str, List[Tuple[str, str, str]]]:
        """name -> [(type or "", value or "", path)] of the variables a package declares outside of functions."""
        if package not in self._variables:
            found = self._variables[package] = defaultdict(list)
            for spec, path in self._declared("var", package):
                names = _VARIABLES.match(spec)
                if not names:
                    continue
                type_text, end = _type_expr(spec, names.end())
                value = spec[end:].strip()
                values = _split_top(value[1:]) if value.startswith("=") else []
                names = names[1].split(",")
                for at, name in enumerate(names):
                    found[name.strip()].append((type_text, values[at] if len(values) == len(names) else "", path))
        return self._variables[package]

    def _declared(self, keyword: str, package: str) -> Iterator[Tuple[str, str]]:
        """(`a, b T = 1, 2`, path) of each `const` or `var` outside of functions."""
        for path in self.package_files.get(package, ()):
            text = re.sub(r"\+[ \t]*\n\s*", "+ ", self.text(path))
            for m in _GO_LITERAL_OR_DECLARATION.finditer(text):
                if m.group(0) != keyword:
                    continue
                group = re.compile(r"\s*\(").match(text, m.end())
                inside = text[group.end() : _balanced(text, group.end() - 1) - 1] if group else _statement(text, m.end())
                yield from ((spec, path) for spec in _split_top(inside, "\n;"))

    @staticmethod
    def _spec_extent(text: str, i: int) -> Tuple[str, int]:
        name = re.compile(r"[^\W\d]\w*").match(text, i)
        if not name:
            return "", i
        j = name.end()
        if _TYPE_PARAMS.match(text, j):
            j = _balanced(text, j)
        rest = re.compile(r"\s*=?\s*").match(text, j).end()
        _, end = _type_expr(text, rest)
        return text[i:end], end

    def _spec(self, spec: str, path: str, package: str):
        name_m = re.match(r"[^\W\d]\w*", spec)
        if not name_m:
            return
        name, end = name_m.group(0), name_m.end()
        if _TYPE_PARAMS.match(spec, end):
            end = _balanced(spec, end)
        rest = spec[end:].strip()
        alias = rest.startswith("=")
        rest = rest.lstrip("=").strip()
        if _STRUCT_TYPE.match(rest):
            body = rest[rest.index("{") + 1 : _balanced(rest, rest.index("{")) - 1]
            self.types[(package, name)] = ("struct", body, path)
        elif _INTERFACE_TYPE.match(rest):
            self.types[(package, name)] = ("interface", "", path)
        else:
            self.types[(package, name)] = ("alias" if alias else "defined", _type_expr(rest)[0], path)


class RpcBridge:
    def __init__(self, all_file_data, go_calls: Optional[GoCalls] = None):
        self.go, self.go_calls = _GoSource(all_file_data), go_calls
        self.functions_at: Dict[Optional[Tuple[str, int]], Dict[str, Any]] = {}
        self.functions: Dict[Tuple[str, str], List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
        self.methods: Dict[Tuple[str, str], List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
        self.methods_by_name: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
        for path, fd in self.go.files.items():
            package = self.go.package_of(path)
            for fn in fd.get("functions") or ():
                self.functions_at[(path, fn.get("line_number"))] = fn
                receiver = receiver_type(fn)
                if receiver:
                    self.methods[(package, receiver)].append((path, fn))
                    self.methods_by_name[fn["name"]].append((path, fn))
                else:
                    self.functions[(package, fn["name"])].append((path, fn))
        self._forwarding: Dict[Tuple[str, int, str], List[tuple]] = {}
        self._of_literals: Dict[Tuple[str, bool], List[Tuple[Optional[int], List[Tuple[str, str]]]]] = {}
        self._calls_by_name: Optional[Dict[str, List[Tuple[str, Dict[str, Any]]]]] = None
        self._shapes: Dict[Tuple[TypeRef, TypeRef], str] = {}
        self._locals: Dict[Tuple[str, int, str], List[Tuple[int, int, Optional[TypeRef]]]] = {}
        self.services = self._services()

    # --- server side -------------------------------------------------------
    def _registrations(self) -> List[Tuple[Tuple[str, str], str, Optional[str], str, bool, bool]]:
        """[((package dir, type), service name, test scope dir or None, path, whether a pointer to the type is
        registered, whether with `net/rpc`)] from registration calls."""
        found, wrappers, seen = [], set(), set()
        # (path, call, expression of the name or None, that of the value, test scope of a wrapper, is it `net/rpc`)
        sites = []
        for path, fd in self.go.files.items():
            for call in fd.get("function_calls") or ():
                name, args = call.get("name"), call.get("args") or []
                if name not in _REGISTRARS or len(args) != 1 + (name == "RegisterName"):
                    continue
                registrar = self._registrar(call, path)
                if registrar in (None, "net/rpc"):  # not `gob.Register`
                    sites.append((path, call, args[0] if len(args) == 2 else None, args[-1], None, registrar is not None))
        while sites:
            path, call, name, value, scope, is_standard = sites.pop()
            if (site := (path, call.get("line_number"), name, value)) in seen:
                continue
            seen.add(site)
            scope = Path(path).parent.as_posix() if path.endswith("_test.go") else scope
            fn = self._function_around(call, path)
            params = [param for param, _type in (self.go.signature(path, fn) or ([],))[0]] if fn else []
            service = self._string(name, path, call) if name else None
            registered = self._expression_type(value, call, path)
            ref = self._told_type(value, call, path) or registered and self.go.resolve(*registered)
            kind = (self.go.declaration(ref) or ("",))[0] if ref else ""
            if kind == "interface" or not ref or registered and registered[0] in _ANY:
                each = self._values_of(value.strip(), call, path, fn, params) if fn else []
                if each:  # `for name, value := range ...`, or `var value any = ...`
                    keyed = not service and any(key and loop_key == (name or "").strip() for loop_key, key, *_ in each)
                    sites += [
                        (p, c, key if keyed else name, item, scope, is_standard)
                        for _, key, item, p, c in each
                        if key or not keyed
                    ]
                    continue
            if name and not service and (name.strip() not in params or self._is_changed(name.strip(), call, path, fn)):
                continue
            built = [] if ref else self._built(value, call, path, scope is not None)
            if value.strip() in params and (kind == "interface" or registered and registered[0] in _ANY):
                at = params.index(value.strip()), None if service or not name else params.index(name.strip())
                wrapper = path, fn["line_number"], at, service, scope, is_standard
                if wrapper not in wrappers and not self._is_changed(value.strip(), call, path, fn):
                    wrappers.add(wrapper)
                    for caller, outer in self._calls_of(path, fn):
                        args = outer.get("args") or []
                        if len(args) > max(at[0], at[1] or 0):
                            given = service and f'"{service}"' if at[1] is None else args[at[1]]
                            sites.append((caller, outer, given, args[at[0]], scope, is_standard))
            elif name and not service:
                continue
            elif built:
                found += [(type_, service or type_[1], scope, path, True, is_standard) for type_ in built]
            elif ref and not ref[0].startswith("@") and kind != "interface":
                if is_standard and not service and not ref[1][:1].isupper():
                    continue  # "rpc.Register: type users is not exported"
                found.append((ref, service or ref[1], scope, path, self._is_pointer(value, call, path), is_standard))
        return found

    def _registrar(self, call, path) -> Optional[str]:
        """The standard package whose function or method *call* names, None if it is another or not known."""
        expression = self.go_calls.expression(path, call) if self.go_calls else None
        told = self.go_calls.types.standard_package(path, expression[1]) if expression else None
        qualifier = (call.get("full_name") or "").rpartition(".")[0]
        if told or not _IDENTIFIER.fullmatch(qualifier) or self._binding(qualifier, call, path)[0]:
            return told
        source = self.go.import_of(path, qualifier)
        return source if source in STANDARD_PACKAGES else None

    def _argument(self, value: str, call, path) -> Optional[tuple]:
        """The expression of the argument *value* of *call*, for the types of the program."""
        expression = self.go_calls.expression(path, call) if self.go_calls else None
        arguments = call.get("args") or []
        if not expression or value not in arguments or len(expression[2]) != len(arguments):
            return None
        return expression[2][arguments.index(value)]

    def _is_pointer(self, value: str, call, path) -> bool:
        """Whether *value* is a pointer, which has the methods of `*T` too; so it is if nothing tells of it."""
        argument = self._argument(value, call, path)
        told = self.go_calls.types.is_pointer(path, argument) if argument else None
        return not _COMPOSITE.match(value.strip()) if told is None else told

    def _told_type(self, value: str, call, path) -> Optional[Tuple[str, str]]:
        """The declared type of the argument *value* of *call*, as the types of the program tell it."""
        argument = self._argument(value, call, path)
        declared = self.go_calls.types.type_of(path, argument) if argument else None
        return declared and (self.go.package_of(declared.file.path), declared.name)

    def _values_of(self, value: str, call, path, fn, params) -> List[Tuple[str, Optional[str], str, str, Dict[str, Any]]]:
        """[(variable of the key, key, value, path, call)] of what the loop variable *value* takes in turn, or the one
        that `var value any = ...` has."""
        text, at = self.go.body(path, fn)[0], self._offset(call, path, fn)
        if not _IDENTIFIER.fullmatch(value) or at is None:
            return []
        for loop in reversed([m for m in re.finditer(rf"\bfor\s+(\w+)\s*,\s*{value}\s*:=\s*range\s+", text) if m.end() < at]):
            container, end = _type_expr(text, loop.end())
            is_literal = text[end:].startswith("{") and (_CONTAINER.match(container) or text[_balanced(text, end) :].lstrip()[:1] == "{")
            body = _balanced(text, end) if is_literal else end
            opening = text.find("{", body)
            if opening < 0 or _balanced(text, opening) < at:
                continue  # a loop before the call
            if is_literal:
                return [(loop[1], *entry, path, call) for entry in _entries(text[loop.end() : body])]
            if container in params:
                index, type_text = params.index(container), self.go.signature(path, fn)[0][params.index(container)][1]
                given = ((caller, outer, outer.get("args") or []) for caller, outer in self._calls_of(path, fn))
                return [
                    (loop[1], *entry, caller, outer)
                    for caller, outer, args in given
                    for argument in (args[index:] if type_text.startswith("...") else args[index : index + 1])
                    for entry in ([(None, argument)] if type_text.startswith("...") else _entries(argument))
                ]
            if not _IDENTIFIER.fullmatch(container):  # `list[i-1]` or `[]any(list)`
                return []
            local = [m for m in re.finditer(rf"(?<![\w.]){container}\s*:?=(?!=)\s*", text[: loop.start()])]
            declared = _statement(text, local[-1].end()) if local else next(
                (spelled for _type, spelled, _path in self.go.variables(self.go.package_of(path)).get(container, ())), ""
            )
            return [(loop[1], *entry, path, call) for entry in _entries(declared)]
        single = [m for m in re.finditer(rf"\bvar\s+{value}\s+[\w.{{}}]+\s*=\s*", text[:at])]
        return [("", None, _statement(text, single[-1].end()).strip(), path, call)] if single else []

    def _is_changed(self, param: str, call, path, fn) -> bool:
        """Whether a function gives its *param* another value before *call*, other than a default for an empty one."""
        before = _without_literals(self.go.body(path, fn)[0][: self._offset(call, path, fn)])
        at = 0
        while m := _FUNC_LITERAL.search(before, at):  # with a parameter of the same name
            literal, at = _literal_body(before, m.end() - 1), m.end()
            if literal and any(name == param for name, _type in _go_params(before[at : _balanced(before, at - 1) - 1])):
                before = f"{before[: m.start()]}{before[literal[2] :]}"
                at = m.start()
        before = re.sub(rf'\bif\s+(?:{param}\s*==\s*""|len\({param}\)\s*==\s*0)\s*{{[^{{}}]*}}', "", before)
        return re.search(rf"(?<![\w.]){param}[ \t]*(?:,[\w \t,.]*)?(?:\+|:)?=(?!=)", before) is not None

    def _function_around(self, call, path) -> Optional[Dict[str, Any]]:
        context = call.get("context") or (None, None, None)
        for fn in self.go.files.get(path, {}).get("functions") or ():
            if fn.get("name") == context[0] and fn.get("line_number") == context[2]:
                return fn
        return None

    def _calls_of(self, path: str, fn: Dict[str, Any]) -> Iterator[Tuple[str, Dict[str, Any]]]:
        if self._calls_by_name is None:
            self._calls_by_name = defaultdict(list)
            for caller, fd in self.go.files.items():
                for call in fd.get("function_calls") or ():
                    self._calls_by_name[call.get("name")].append((caller, call))
        for caller, call in self._calls_by_name.get(fn["name"], ()):
            if any(p == path and f is fn for p, f in self._callee_go(call, caller)[0]):
                yield caller, call

    def _built(self, value: str, call, path: str, test_ok: bool) -> List[Tuple[str, str]]:
        """The types *value*, `build(server)`, may have, where `build` is a function value and not a function."""
        called = re.match(r"([^\W\d]\w*)[ \t]*\(", value := value.strip())
        if not called or _balanced(value, called.end() - 1) != len(value):
            return []
        name, package = called.group(1), self.go.package_of(path)
        is_local = self._binding(name, call, path)[0]
        function = self._function_type(name, call, path) if is_local else self._variable_type(name, path)
        if not function or not _FUNC_TYPE.match(function[0]):
            return []
        text, declared_in = function
        result = text[_balanced(text, text.index("(")) :].strip()
        if result.replace(" ", "") not in _ANY:
            ref = self.go.resolve(result, declared_in)
            return [ref] if ref and not ref[0].startswith("@") else []
        if is_local:
            count, literals = len(_split_top(value[called.end() : -1])), self._literals(package, test_ok)
            types = (type_ for size, types in literals if size in (None, count) for type_ in types)
        else:
            values = [value for _type, value, declared_in in self.go.variables(package)[name] if declared_in == function[1]]
            types = (type_ for value in values for _size, types in self._literals_in(f" {value}", path) for type_ in types)
        return list(dict.fromkeys(types))

    def _literals(self, package: str, test_ok: bool) -> List[Tuple[Optional[int], List[Tuple[str, str]]]]:
        """[(number of parameters or None for any, types returned)] of the `func(...) any {...}` in a package."""
        if (package, test_ok) not in self._of_literals:
            self._of_literals[(package, test_ok)] = [
                literal
                for path in self.go.package_files.get(package, ())
                if test_ok or not path.endswith("_test.go")
                for literal in self._literals_in(self.go.text(path), path)
            ]
        return self._of_literals[(package, test_ok)]

    def _literals_in(self, text: str, path: str) -> Iterator[Tuple[Optional[int], List[Tuple[str, str]]]]:
        for count, body in _literals_of_any(text):
            type_refs = [self._value_type(value, path) for value in _returned(body)]
            refs = [self.go.resolve(*type_ref) for type_ref in type_refs if type_ref]
            yield count, [ref for ref in refs if ref and not ref[0].startswith("@")]

    def _string(self, expression: str, path: str, call=None, depth: int = 0) -> Optional[str]:
        """The value of a string literal, a constant, or several of them put together, as an argument of *call*."""
        value, parts = "", _PART_OF_STRING.findall(expression)
        # a constant made of others, which code that does not compile can lead back to itself
        if depth > 8 or len(parts) % 2 == 0 or any(plus != "+" for plus in parts[1::2]):
            return None
        for part in parts[::2]:
            if part[0] in "\"`":
                value += part[1:-1]
                continue
            qualifier, _, name = part.rpartition(".")
            if not _IDENTIFIER.fullmatch(name) or qualifier and not _IDENTIFIER.fullmatch(qualifier):
                return None
            package = self.go.import_dir(path, qualifier) if qualifier else self.go.package_of(path)
            values = {
                self._string(declared, declared_in, None, depth + 1)
                for declared, declared_in in (self.go.constants(package).get(name, ()) if package else ())
                if path.endswith("_test.go") or not declared_in.endswith("_test.go")
            }
            constant = values.pop() if len(values) == 1 else None
            if call and self._binding(qualifier or name, call, path)[0]:
                constant = self._local_constant(name, call, path, depth) if not qualifier else None
            if constant is None:
                return None
            value += constant
        return value or None

    def _local_constant(self, name: str, call, path: str, depth: int) -> Optional[str]:
        """The value of the constant *name* that the function around *call* declares."""
        fn = self._function_around(call, path)
        text, at = self.go.body(path, fn)[0], self._offset(call, path, fn)
        scopes = [declared for declared, end, _type in self._locals[(path, fn.get("line_number") or 1, name)] if declared <= at < end]
        # the scope begins after `const name =`, or after `const name` if a type follows
        declared = re.compile(r"(?:\s*\w+\s*=)?\s*").match(text, scopes[-1]) if scopes else None
        if not declared or not re.search(rf"\bconst\s+{name}\s*=?\s*$", text[: scopes[-1]]):
            return None
        return self._string(_statement(text, declared.end()), path, call, depth + 1)

    def _method_set(self, ref: Tuple[str, str], test_ok: bool, of_pointer: bool) -> Dict[str, Tuple[Tuple[str, str], list]]:
        """name -> (declaring type, [(path, fn)]) for the method set of *T, or of T without *of_pointer*, methods
        promoted from embedded structs included.

        Several declarations by one type are build-tagged twins (`x_linux.go`, `x_windows.go`). Two fields or methods
        with a name at one depth make the selector ambiguous, also those of one type that is embedded in two ways.
        """
        out: Dict[str, Optional[Tuple[Tuple[str, str], list]]] = {}
        seen, level = set(), {ref: (1, of_pointer)}  # type -> (how many ways lead to it, whether it is addressable)
        while level:
            here, below = defaultdict(list), {}
            for owner, (ways, addressable) in level.items():
                methods = defaultdict(list)
                for path, fn in self.methods.get(owner, ()):
                    if test_ok or not path.endswith("_test.go"):
                        methods[fn["name"]].append((path, fn))
                for name, entries in methods.items():
                    callable_ = addressable or not any(self.go.is_of_pointer(path, fn) for path, fn in entries)
                    here[name] += [(owner, entries) if callable_ else None] * ways
                kind, body, declared_in = self.go.declaration(owner) or ("", "", "")
                for line in _split_fields(body) if kind == "struct" else ():
                    for _key, name, type_text, embedded in _field(_untagged(line)[0], is_sent=False):
                        inner = self.go.resolve(type_text, declared_in) if embedded else None
                        here[name] += [None] * ways  # the field, an embedded one has the name of its type
                        if inner and not inner[0].startswith("@"):
                            before = below.get(inner, (0, False))
                            below[inner] = before[0] + ways, before[1] or addressable or type_text.startswith("*")
            for name, found in here.items():
                out.setdefault(name, found[0] if len(found) == 1 else None)
            seen.update(level)
            level = {inner: (min(ways, 2), addressable) for inner, (ways, addressable) in below.items() if inner not in seen}
        return {name: found for name, found in out.items() if found}

    def _is_callable(self, path: str, fn: Dict[str, Any], is_standard: bool) -> bool:
        """Whether a service offers a method: `func (args A, reply *R) error`, in frameworks with more parameters."""
        params, results = self.go.signature(path, fn) or ([], [])
        if len(params) < 2 or len(results) != 1 or self._named(results[0][1], path) != ("error", False):
            return False
        if not params[1][1].startswith("*") and not self._is_alias_of_pointer(params[1][1], path):
            return False
        named = [self._named(type_, path) for _name, type_ in params[:2]]  # `struct{ ID int }` has no name
        is_exported = all(not name or not is_declared and name in _PREDECLARED or name[:1].isupper() for name, is_declared in named)
        return not is_standard or len(params) == 2 and is_exported

    def _is_alias_of_pointer(self, type_text: str, path: str) -> bool:
        ref = self.go.resolve(type_text, path)
        declared = self.go.declaration(ref) if ref else None
        return bool(declared) and declared[0] == "alias" and declared[1].startswith("*")

    def _named(self, type_text: str, path: str) -> Tuple[str, bool]:
        """(the name of a type or of what it points to, or "", whether the index declares it), of the type below an alias."""
        for _ in range(8):  # an alias of an alias; one of itself does not compile, but has to end
            spelled = re.fullmatch(r"\**([^\W\d][\w.]*)(?:\[.*\])?", type_text.strip(), re.DOTALL)
            ref = self.go.resolve(spelled[1], path) if spelled else None
            declared = self.go.declaration(ref) if ref else None
            if not declared or declared[0] != "alias":
                return spelled[1].rpartition(".")[2] if spelled else "", bool(declared)
            type_text, path = declared[1:]
        return "", False

    def _services(self) -> Dict[str, List[Dict[str, Any]]]:
        services: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for ref, service, scope, registered_in, is_pointer, is_standard in self._registrations():
            for name, (owner, entries) in self._method_set(ref, scope is not None, is_pointer).items():
                methods = []
                for path, fn in entries if name[:1].isupper() else ():
                    if self._is_callable(path, fn, is_standard):
                        params = self.go.signature(path, fn)[0]
                        methods.append((path, fn, (params[0][1], path), (params[1][1], path)))
                if methods:
                    services[f"{service}.{name}"].append(
                        {"owners": {owner}, "methods": methods, "scope": scope, "path": registered_in}
                    )
        return services

    def _targets(self, name: str, caller_path: str) -> List[Dict[str, Any]]:
        """The services a call of *name* may reach from *caller_path*, of the tests only those of the same directory."""
        services = self.services.get(name) or []
        directory = caller_path.rpartition("/")[0] if caller_path.endswith("_test.go") else None
        return [s for s in services if s["scope"] is None or s["scope"] == directory]

    # --- call sites --------------------------------------------------------
    def _callee_go(self, call, path) -> Tuple[List[Tuple[str, Dict[str, Any]]], bool]:
        """(declared functions a Go call may name, whether they are certain).

        Where the type of the receiver is not known, a method is matched by its name alone, in the
        caller's package and the packages it imports.
        """
        known = self.go_calls.function(path, call) if self.go_calls else None
        if known in self.functions_at and self.go.signature(known[0], self.functions_at[known]):
            return [(known[0], self.functions_at[known])], True
        name, full = call.get("name"), call.get("full_name") or call.get("name")
        package = self.go.package_of(path)
        qualifier = full.rpartition(".")[0]
        imported = self.go.import_dir(path, qualifier) if re.match(r"^\w+$", qualifier) else None
        certain = full == name or imported is not None
        if certain:
            found = self.functions.get((imported or package, name), [])
        else:
            imports = self.go.files.get(path, {}).get("imports") or ()
            near = {package, *(self.go.directory_of(imp.get("source") or "", path) for imp in imports)}
            found = [(p, fn) for p, fn in self.methods_by_name.get(name, []) if self.go.package_of(p) in near]
        visible = [
            (p, fn)
            for p, fn in found
            if self.go.signature(p, fn) and (path.endswith("_test.go") or not p.endswith("_test.go"))
        ]
        return visible, certain and bool(visible)

    def _go_step(self, call, path, index):
        """How a Go call treats the string at *index*: True for an invoker, else the parameters it goes to."""
        value_params = self._function_value_params(call, path)
        if value_params is not None:
            return _takes_rpc_name(value_params, index), []
        callees, certain = self._callee_go(call, path)
        onward = []
        for declared_in, fn in callees:
            params = self.go.signature(declared_in, fn)[0]
            if _takes_rpc_name(params, index):
                return True, []
            if index < len(params) and params[index][0]:
                onward.append((declared_in, fn, params[index][0]))
        by_name = _INVOKER_NAME.match(call.get("name") or "") and len(call.get("args") or []) >= index + 3
        return bool(by_name) and not certain, onward

    def _go_invoker(self, call, path, index) -> Tuple[bool, List[Tuple[Optional[TypeRef], Optional[TypeRef]]]]:
        """(whether the call is an invoker itself, the types of the request and the reply for each way on which the string
        at *index* reaches one, None for a type that is not known); no way if it reaches none."""
        args = call.get("args") or []
        invoker, onward = self._go_step(call, path, index)
        if invoker:
            # `Call("T.M", pair())` passes both values as one argument
            sent = args[index + 1 : index + 3] if len(args) >= index + 3 else [None, None]
            return True, [tuple(self._expression_type(value, call, path) if value else None for value in sent)]
        is_certain = bool(onward) and self._callee_go(call, path)[1]
        ways = []
        for declared_in, fn, param in onward:
            is_whole = is_certain and len(args) == len(self.go.signature(declared_in, fn)[0])
            for way in self._ways(declared_in, fn, param):
                own = (self._expression_type(args[one], call, path) if isinstance(one, int) else one for one in way)
                ways.append(tuple(own) if is_whole else (None, None))
        return False, ways

    def _ways(self, path, fn, param) -> List[tuple]:
        """What a function sends with the name of a method that it gets as *param*, for each way on which it is passed on,
        through any number of functions, to an invoker: (request, reply), each a type, None if that is not known, or the
        number of the parameter that is passed on, if only the caller knows its type."""
        start = (path, fn.get("line_number") or 0, param)
        if start in self._forwarding:
            return self._forwarding[start]
        found = self._forwarding[start] = []
        own = self._parameters_of(path, fn, range(len(self.go.signature(path, fn)[0])))
        visited, queue = set(), [(path, fn, param, own)]
        while queue:
            path, fn, param, own = queue.pop()
            lo, hi = fn.get("line_number") or 0, fn.get("end_line") or 0
            key = path, lo, param, tuple(own.items())
            if key in visited:
                continue
            visited.add(key)
            if len(visited) > 200:  # functions that pass their parameters to each other in any order
                found.append((None, None))
                break
            for call in self.go.files.get(path, {}).get("function_calls") or ():
                if not lo <= (call.get("line_number") or 0) <= hi:
                    continue
                args = [arg.strip() for arg in call.get("args") or []]
                for index, arg in enumerate(args):
                    if arg != param or not self._is_parameter(param, index, call, path, fn):
                        continue
                    invoker, onward = self._go_step(call, path, index)
                    if not invoker and not onward:
                        continue
                    sent = [
                        own[value] if value in own and self._is_parameter(value, number, call, path, fn)
                        else self._expression_type(value, call, path)
                        for number, value in enumerate(args)
                    ]
                    if invoker:
                        found.append(tuple(sent[index + 1 : index + 3]) if len(sent) >= index + 3 else (None, None))
                    for declared_in, callee, name in onward:
                        queue.append((declared_in, callee, name, self._parameters_of(declared_in, callee, sent)))
        if not found:  # then nothing on the way reaches an invoker either
            self._forwarding.update({seen[:3]: found for seen in visited})
        return found

    def _parameters_of(self, path, fn, given) -> Dict[str, Any]:
        """name -> the declared type of each parameter, or what is *given* for it if that tells nothing: `args any`."""
        params = self.go.signature(path, fn)[0]
        given = given if len(given) == len(params) else [None] * len(params)
        return {
            name: value if self._norm((type_text, path))[0] in ("any", "unknown") else (type_text, path)
            for (name, type_text), value in zip(params, given)
            if name
        }

    def _is_parameter(self, param: str, index: int, call, path, fn) -> bool:
        """Whether the name *param* at *index* of *call* is the parameter of *fn*, with the value it was given."""
        expression = self.go_calls.expression(path, call) if self.go_calls else None
        if expression and len(expression[2]) == len(call.get("args") or []):
            argument, parameters = expression[2][index], self.go_calls.types.parameters(path)
            if not argument or argument[0] != "var" or parameters.get(argument[1]) != (param, fn.get("line_number")):
                return False
            if not self.go_calls.types.is_assigned(path, argument[1]):
                return True
        return not self._is_changed(param, call, path, fn)

    def _function_value_params(self, call, path) -> Optional[list]:
        """Parameters of the function value (a parameter or a local) a bare Go call names, else None."""
        name = call.get("name")
        function = self._function_type(name, call, path) if (call.get("full_name") or name) == name else None
        if not function:
            return None
        start = function[0].index("(")
        return _go_params(function[0][start + 1 : _balanced(function[0], start) - 1])

    def _function_type(self, name: str, call, path) -> Optional[TypeRef]:
        """The `func(...) ...` type of the function value *name* is where *call* stands."""
        return self._underlying(self._binding_type(name, call, path), _FUNC_TYPE)

    def _underlying(self, ref: Optional[TypeRef], wanted: "re.Pattern[str]") -> Optional[TypeRef]:
        """The *wanted* kind of type that a type is declared as."""
        for _ in range(8):  # as in `_named`
            if not ref or wanted.match(ref[0]):
                return ref
            named = self.go.resolve(*ref)
            declaration = self.go.declaration(named) if named else None
            if not declaration or declaration[0] not in ("alias", "defined"):
                return None
            ref = declaration[1:]
        return None

    def _variable_type(self, name: str, path: str) -> Optional[TypeRef]:
        """Type of a variable that the package of *path* declares outside of functions."""
        for type_text, value, declared_in in self.go.variables(self.go.package_of(path)).get(name, ()):
            if path.endswith("_test.go") or not declared_in.endswith("_test.go"):
                return (type_text, declared_in) if type_text else self._value_type(value, declared_in)
        return None

    def _element_type(self, container: str, place: Dict[str, Any], path: str, depth: int) -> Optional[TypeRef]:
        """Type of the values in the slice, array or map *container*, as `range` or an index give them."""
        type_text = _type_expr(container)[0]
        ref = (type_text, path) if _CONTAINER.match(type_text) else None
        if not ref and depth < 20:
            place = {**place, "depth": depth}
            ref = self._expression_type(container, place, path)
            if not ref and _IDENTIFIER.fullmatch(container) and not self._binding(container, place, path)[0]:
                ref = self._variable_type(container, path)
        ref = self._underlying(ref, _CONTAINER)
        if not ref:
            return None
        text, declared_in = ref
        return text[3 if text.startswith("...") else _balanced(text, text.index("[")) :], declared_in

    # --- wire shape -----------------------------------------------------------
    def _value_type(self, value: str, path: str, result: int = 0) -> Optional[TypeRef]:
        """Type spelled by a value: `&T{...}`, `new(T)`, `func(...) {...}`, a conversion `T(x)`, or a *result* of a
        declared `NewT(...)`."""
        value = value.strip().lstrip("& \t")
        if value.startswith("new("):
            return (_type_expr(value, 4)[0], path) if _balanced(value, 3) == len(value) else None
        type_text, end = _type_expr(value)
        rest = value[end:].lstrip(" \t")
        if rest and _balanced(rest, 0) < len(rest):
            return None  # `NewT().Field`, `load()[0]`: the value is what follows
        if type_text and rest.startswith("{"):
            return (type_text, path)
        if not type_text or not rest.startswith("("):
            return None
        qualifier, _, name = type_text.rpartition(".")
        package = self.go.import_dir(path, qualifier) if qualifier else self.go.package_of(path)
        for declared_in, fn in self.functions.get((package, name), []):
            sig = self.go.signature(declared_in, fn)
            if sig and len(sig[1]) > result:
                return (sig[1][result][1], declared_in)
        converted = self.go.resolve(type_text, path) if not result else None
        return (type_text, path) if converted and self.go.declaration(converted) else None

    def _expression_type(self, expr: str, call, path) -> Optional[TypeRef]:
        """Type of a Go argument: a value that spells it, a parameter, a named result or a local."""
        expr = _blank_comments(expr).strip().lstrip("&").strip()
        if re.match(r"^[^\W\d]\w*$", expr):
            return self._binding_type(expr, call, path)
        if re.match(r"^[^\W\d]\w*(?:\.[^\W\d]\w*)+$", expr):
            return self._field_type(expr.split("."), call, path)
        return self._value_type(expr, path)

    def _field_type(self, names: List[str], call, path) -> Optional[TypeRef]:
        """Type of `client.endpoints.Users`, by the declarations of the structs."""
        ref = self._binding_type(names[0], call, path)
        for name in names[1:]:
            norm = self._norm(ref) if ref else ("unknown",)
            if norm[0] != "struct":
                return None
            fields = (field for line in _split_fields(norm[2]) for field in _field(line, is_sent=False))
            ref = next(((type_text, norm[3]) for _key, known, type_text, _embedded in fields if known == name), None)
        return ref

    def _binding_type(self, name: str, call, path) -> Optional[TypeRef]:
        """Type of a parameter, a named result, the receiver or a local of the function around *call*."""
        return self._binding(name, call, path)[1]

    def _binding(self, name: str, call, path) -> Tuple[bool, Optional[TypeRef]]:
        """(whether the function around *call* declares *name* for it, the type if that is known)."""
        fn = self._function_around(call, path)
        if not fn:
            return False, None
        key = (path, fn.get("line_number") or 1, name)
        if key not in self._locals:
            self._locals[key] = sorted(self._local_types(name, path, fn), key=lambda scope: scope[0])
        at = self._offset(call, path, fn)
        if at is None:
            return False, None
        in_scope = [type_ref for declared, end, type_ref in self._locals[key] if declared <= at < end]
        if not in_scope:
            return False, None
        return True, in_scope[-1](call.get("depth", 0) + 1) if callable(in_scope[-1]) else in_scope[-1]

    def _offset(self, call, path, fn) -> Optional[int]:
        """Where *call*, or the place in a function that is asked about like one, stands in the text of the function."""
        if "at" in call:
            return call["at"]
        text, line_starts = self.go.body(path, fn)
        line = (call.get("line_number") or 0) - (fn.get("line_number") or 1)
        if not 0 <= line < len(line_starts):
            return None
        return max(line_starts[line], text.find(f"{call.get('name')}(", line_starts[line], [*line_starts, len(text)][line + 1]))

    def _local_types(self, name: str, path: str, fn) -> Iterator[Tuple[int, int, Optional[TypeRef]]]:
        """(start, end, type) of the scope of each declaration of *name* in a function.

        A type that hangs on another variable is told as a function of how many of them led to it.
        """
        text, _line_starts = self.go.body(path, fn)
        params, results = self.go.signature(path, fn) or ([], [])
        receiver = _RECEIVER.match(text)
        for declared, type_text in [*([receiver.groups()] if receiver else ()), *params, *results]:
            if declared == name:
                yield 0, len(text), (type_text, path)
        for m in _FUNC_LITERAL.finditer(text):
            params_end = _balanced(text, m.end() - 1)
            for declared, type_text in _go_params(text[m.end() : params_end - 1]):
                if declared == name:
                    result = text[params_end:].lstrip(" \t")
                    size = _balanced(result, 0) if result.startswith("(") else _type_expr(result)[1]
                    body = len(text) - len(result) + size
                    if result[size:].lstrip(" \t").startswith("{"):  # else a function type
                        yield body, _balanced(text, text.index("{", body)), (type_text, path)
        for m in _GROUP.finditer(text):  # `var (...)` in a function
            start, group_end = m.end(), _balanced(text, m.end() - 1)
            for end in _top_level(text, "\n;", start):
                spec, start = re.match(r"\s*(\w+(?:\s*,\s*\w+)*)\s*(.*)", text[start:end], re.DOTALL), end + 1
                names = [declared.strip() for declared in spec[1].split(",")] if spec else []
                if name not in names:
                    continue
                values = _split_top(spec[2].lstrip("= \t")) if spec[2].startswith("=") else []
                value = values[names.index(name)] if len(values) == len(names) else ""
                type_text = "" if spec[2].startswith("=") else _type_expr(spec[2])[0]
                yield end, _scope_end(text, group_end), (type_text, path) if type_text else self._value_type(value, path)
        for m in re.finditer(rf"(?<![\w.]){name}\b", text):
            # from a bit before: a pattern that ends at the name would be tried from every place of a long file
            keyword, before = _NAMES_BEFORE.search(text, max(0, m.start() - 200), m.start()).groups()
            after = (_VAR_AFTER if keyword in ("var", "const") else _ASSIGNED_AFTER).match(text, m.end())
            if not after:
                continue
            start = after.end()
            end = _header_end(text, start) if keyword not in (None, "var", "const") else _scope_end(text, start)
            if keyword in ("var", "const") and not after.group(1):
                yield start, end, (_type_expr(text, start)[0], path)
                continue
            position = before.count(",")
            ranged = _RANGED.match(text, start)
            values = [] if ranged else _split_top(_statement(text, start))
            indexed = _INDEXED.match(values[0]) if values and position == 0 else None
            if ranged or indexed and _balanced(values[0], indexed.end() - 1) == len(values[0]):
                container, after_it = (indexed[1], 0) if indexed else _type_expr(text, ranged.end())
                place = {"context": (fn["name"], None, fn["line_number"]), "at": m.start()}
                is_element = position == 1 and text[after_it:].lstrip(" \t")[:1] == "{" if ranged else ":" not in values[0]
                yield start, end, partial(self._element_type, container, place, path) if is_element else None
            elif len(values) > position:
                yield start, end, self._value_type(values[position], path)
            else:  # one call gives all the names their values
                yield start, end, self._value_type(values[0], path, position) if values else None

    def _norm(self, ref: TypeRef, depth: int = 0):
        """Kind of a type: ('basic', class), ('slice', elem), ('array', elem, length), ('map', key, value),
        ('struct', id, fields), ('any',), ('ext', id) or ('unknown',), following aliases and defined types."""
        text, path = ref[0].strip(), ref[1]
        while text.startswith("*"):
            text = text[1:].strip()
        if depth > 8:  # as in `_named`
            return ("unknown",)
        if text in _ANY or _INTERFACE_TYPE.match(text):
            return ("any",)
        if text in _BASIC:
            return ("basic", _BASIC[text])
        if text.startswith(("[]", "...")):
            return ("slice", (text[2 if text[0] == "[" else 3 :], path))
        if text.startswith("["):
            end = _balanced(text, 0)
            return ("array", (text[end:], path), text[1 : end - 1].strip())
        if text.startswith("map["):
            end = _balanced(text, 3)
            return ("map", (text[4 : end - 1], path), (text[end:], path))
        if _STRUCT_TYPE.match(text):
            body = text[text.index("{") + 1 : _balanced(text, text.index("{")) - 1]
            return ("struct", None, body, path)
        if _OPAQUE_TYPE.match(text):
            return ("unknown",)
        named = self.go.resolve(text, path)
        if not named:
            return ("unknown",)
        if named[0].startswith("@"):
            return ("ext", named)
        if "[" in text:  # an instance of a generic type is not expanded
            arguments = _TYPE_NAME.sub(lambda m: str(self._identity(m.group(0), path)), text[text.index("[") :])
            return ("ext", (*named, arguments))
        decl = self.go.declaration(named)
        if not decl:
            return ("unknown",)
        kind, payload, decl_path = decl
        if any(fn["name"] in _MARSHALERS for _path, fn in self.methods.get(named, ())):
            return ("ext", named)  # it writes itself: its fields are not what travels
        if kind == "struct":
            return ("struct", named, payload, decl_path)
        if kind == "interface":
            return ("any",)
        return self._norm((payload, decl_path), depth + 1)

    def _identity(self, name: str, path: str):
        """What a type name spelled in *path* stands for: the same for two spellings of one type."""
        named = self.go.resolve(name, path)
        known = named and (named[0].startswith("@") or self.go.declaration(named))
        return named if known else name

    def _fields(self, norm, depth: int = 0) -> Optional[List[Tuple[str, str, TypeRef]]]:
        """[(wire key, Go name, type)] of a struct kind, embedded structs flattened; None if unreadable."""
        out: List[Tuple[str, str, TypeRef]] = []
        for line in _split_fields(norm[2]):
            for key, name, type_text, embedded in _field(line):
                if not embedded:
                    out.append((key, name, (type_text, norm[3])))
                    continue
                inner = self._norm((type_text, norm[3]))
                fields = self._fields(inner, depth + 1) if inner[0] == "struct" and depth < 5 else None
                if fields is None:
                    return None
                out.extend(field for field in fields if all(field[1] != own[1] for own in out))
        return out

    def _shape(self, client: TypeRef, server: TypeRef) -> str:
        """The weakest of _SHAPES over every pair of types reachable from the two."""
        if self._norm(client)[0] == "any":
            return "unknown"  # nothing says what the client sends
        if (client, server) not in self._shapes:
            found, visited, queue = {"same_fields"}, set(), [(client, server)]
            while queue and "conflict" not in found:
                pair = queue.pop()
                if pair not in visited:
                    visited.add(pair)
                    found.add(self._compare(*pair, queue))
            self._shapes[(client, server)] = next(shape for shape in _SHAPES if shape in found)
        return self._shapes[(client, server)]

    def _compare(self, client: TypeRef, server: TypeRef, queue: list) -> str:
        """One of _SHAPES for two types by themselves; the types they are made of go to *queue*."""
        a, b = self._norm(client), self._norm(server)
        if "any" in (a[0], b[0]) or a == b:
            return "unknown" if a == ("unknown",) else "same_fields"
        if "unknown" in (a[0], b[0]):
            return "unknown"
        if a[0] != b[0] or a[0] == "ext":
            # a map may stand for a struct, and `[]byte` for a string, depending on the codec
            kinds = {a[0], b[0]}
            text = kinds & {"slice", "array"} and "string" in (a[1], b[1])
            known = kinds <= {"basic", "slice", "array", "struct"} and kinds != {"slice", "array"}
            return "conflict" if known and not text else "unknown"
        if a[0] == "basic":
            # json reads `1` into any of them, gob keeps signed, unsigned and float numbers apart
            return "unknown" if {a[1], b[1]} <= set(_NUMBERS.values()) else "conflict"
        if a[0] == "array":
            queue.append((a[1], b[1]))
            return "same_fields" if a[2] == b[2] else "unknown"
        if a[0] in ("slice", "map"):
            queue.extend(zip(a[1:], b[1:]))
            return "same_fields"
        if a[1] is not None and a[1] == b[1]:
            return "same_fields"
        ours, theirs = self._fields(a), self._fields(b)
        if ours is None or theirs is None:
            return "unknown"
        known: Dict[str, TypeRef] = {}
        for fold in (str, str.lower):  # an exact name first, and the key on the wire before the Go name
            for field in (0, 1):
                for entry in theirs:
                    known.setdefault(fold(entry[field]), entry[2])
        matched = [
            next((known[k] for k in (key, name, key.lower(), name.lower()) if k in known), None)
            for key, name, _type in ours
        ]
        queue.extend((ours[i][2], other) for i, other in enumerate(matched) if other)
        return "same_fields" if all(matched) else "extra_fields"

    # --- edges --------------------------------------------------------------
    def calls(self, emitted, diagnostics) -> List[Dict[str, Any]]:
        edges = []
        if not self.services:
            return edges
        for path, fd in self.go.files.items():
            if emitted is not None and path not in emitted:
                continue
            for call in fd.get("function_calls") or ():
                args = call.get("args") or []
                for index, arg in enumerate(args):
                    name = self._name_of_method(arg.strip(), call, path, index)
                    if name not in self.services:
                        continue
                    targets = self._targets(name, path)
                    if not targets:
                        continue
                    is_direct, ways = self._go_invoker(call, path, index)
                    if not ways:
                        self._diag(diagnostics, "rpc_name_not_invoked", call, path, name)
                        continue
                    fitting = defaultdict(list)
                    for target in targets:
                        # twins for several platforms may differ in their types: each by itself
                        twins = [(method, self._shapes_of(ways, method)) for method in target["methods"]]
                        fitting[max(_weakest(shapes) for _method, shapes in twins)].append((target, twins))
                    best = fitting[max(fitting)]
                    # what a test registers itself is meant, unless the types fit the real service better
                    best = [found for found in best if found[0]["scope"]] or best
                    if is_direct:
                        near = [os.path.commonpath(map(os.path.dirname, (path, target["path"]))) for target, _twins in best]
                        common = [len(directory) for directory in near]
                        best = [found for found, size in zip(best, common) if size == max(common)]
                    if len({frozenset(target["owners"]) for target, _twins in best}) != 1:
                        self._diag(diagnostics, "rpc_ambiguous_service", call, path, name)
                        continue
                    twins = best[0][1]
                    shapes = max((shapes for _method, shapes in twins), key=_weakest)
                    if "conflict" in shapes or "extra_fields" in shapes:
                        reason = "rpc_wire_conflict" if "conflict" in shapes else "rpc_wire_extra_fields"
                        self._diag(diagnostics, reason, call, path, name, shapes=shapes)
                    context = call.get("context") or (None, None, None)
                    caller = {"type": "file", "caller_file_path": path}
                    if context[0]:
                        caller = {
                            "type": "function",
                            "caller_name": context[0],
                            "caller_file_path": path,
                            "caller_line_number": context[2],
                        }
                    for (target_path, fn, *_types), shapes in twins:
                        if "conflict" in shapes:
                            continue
                        confirmed = set(shapes) == {"same_fields"}
                        edges.append(
                            {
                                **caller,
                                "called_name": fn["name"],
                                "called_file_path": target_path,
                                "called_line_number": fn.get("line_number"),
                                "called_context": fn.get("class_context") or "",
                                "line_number": call.get("line_number"),
                                "args": [],
                                "full_call_name": arg.strip(),
                                "resolution_tier": 5 if confirmed else 4,
                                "resolution_method": "rpc_wire_match" if confirmed else "rpc_name",
                            }
                        )
        return edges

    def _shapes_of(self, ways, method) -> List[str]:
        """How the request and the reply that are sent fit the types of a *method*, on the way that fits best."""
        of_ways = (
            [self._shape(sent, declared) if sent else "unknown" for sent, declared in zip(way, method[2:])]
            for way in dict.fromkeys(ways)
        )
        return max(of_ways, key=_weakest)

    def _name_of_method(self, arg: str, call, path: str, index: int) -> Optional[str]:
        """The string "T.M" an argument is, a literal or made of constants."""
        m = _NAME.match(arg)
        if m:
            return m.group(2)
        if _NAME_OF_CONSTANTS.search(arg):
            return self._string(arg, path, call)
        is_named = _TYPE_NAME.fullmatch(arg) and _INVOKER_NAME.match(call.get("name") or "")
        return self._string(arg, path, call) if is_named and len(call.get("args") or []) >= index + 3 else None

    @staticmethod
    def _diag(diagnostics, reason, call, path, name, **extra):
        if diagnostics is not None:
            diagnostics.append(
                {
                    "reason": reason,
                    "caller_name": (call.get("context") or (None,))[0],
                    "caller_file_path": path,
                    "line_number": call.get("line_number"),
                    "full_call_name": name,
                    "call_kind": "rpc",
                    **extra,
                }
            )


def _weakest(shapes: List[str]) -> int:
    return min(map(_SHAPES.index, shapes))


def _built_by_hand(path: str) -> bool:
    """True for a Go file no build takes in, by the tags convention has for it."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as file:
            return bool(_BUILT_BY_HAND.search(file.read(4096)))  # a constraint is above the package clause
    except OSError:
        return False


def _takes_rpc_name(params: list, index: int) -> bool:
    """True for the invoker shape `(... string, any, any ...)` with the string at *index*."""
    kinds = [type_text for _name, type_text in params[index : index + 3]]
    return len(kinds) == 3 and kinds[0] == "string" and kinds[1] in _ANY and kinds[2] in _ANY


def _scope_end(text: str, start: int) -> int:
    """Where the block or the `case` clause that is open at *start* ends."""
    depth = 0
    for m in _GO_LITERAL_OR_CLAUSE.finditer(text, start):
        token = m.group(0)
        depth += (token in _CLOSING) - (token in _CLOSING.values())
        if depth < 0 or (depth == 0 and token.startswith(("case", "default"))):
            return m.start()
    return len(text)


def _header_end(text: str, start: int) -> int:
    """Where the `if`, `for` or `switch` whose header is open at *start* ends, its `else` branches included."""
    end = start
    while True:
        brace = end
        while brace < len(text) and text[brace] != "{":
            opening = _GO_LITERAL_OR_BRACKET.search(text, brace)
            if not opening:
                return len(text)
            if opening.group(0) == "{":
                brace = opening.start()
            else:
                brace = _balanced(text, opening.start()) if opening.group(0) in _CLOSING else opening.end()
        end = _balanced(text, brace)
        # a literal in the header, `range []T{...} {`, or an `else` goes on after its brace
        rest = text[end : end + 200].lstrip(" \t")
        if end >= len(text) or not (rest.startswith("else") or (rest[:1] not in ("\n", "}", ";", ")", "", ","))):
            return end


def _statement(body: str, start: int) -> str:
    """The rest of the simple statement at *start*."""
    return body[start : next(_top_level(body, "\n;", start), len(body))]


def _literal_body(text: str, start: int) -> Optional[Tuple[str, int, int]]:
    """(result, start, end of the body) of the function literal with the parameters at *start*, None for a type."""
    result, end = _type_expr(text, _balanced(text, start))
    brace = re.compile(r"[ \t]*{").match(text, end)
    return (result, brace.end() - 1, _balanced(text, brace.end() - 1)) if brace else None


def _literals_of_any(text: str) -> Iterator[Tuple[Optional[int], str]]:
    """(number of parameters or None for any, body) of the `func(...) any {...}` in *text*, but not of a sync.Pool."""
    for m in _FUNC_LITERAL.finditer(text):
        literal = _literal_body(text, m.end() - 1)
        if literal and literal[0].replace(" ", "") in _ANY and not _FIELD_NEW.search(text, max(0, m.start() - 40), m.start()):
            params = _go_params(text[m.end() : _balanced(text, m.end() - 1) - 1])
            is_variadic = any(type_text.startswith("...") for _name, type_text in params)
            yield None if is_variadic else len(params), text[literal[1] + 1 : literal[2] - 1]


def _without_literals(text: str) -> str:
    """*text* with nothing in the quotes of its strings."""
    return re.sub(_GO_LITERAL, lambda m: m.group(0)[0] + " " * (len(m.group(0)) - 2) + m.group(0)[-1], text)


def _returned(body: str) -> List[str]:
    """What the function with *body* returns, without the `return` of the function literals in it."""
    found, at = [], 0
    while m := _GO_LITERAL_FUNC_OR_RETURN.search(body, at):
        at = m.end()
        if m.group(0) == "return":
            found.append(_statement(body, at))
        elif m.group(0).startswith("func"):
            literal = _literal_body(body, at - 1)
            at = literal[2] if literal else at
    return found


def go_wire_facts(file_data: Dict[str, Any]) -> str:
    """What this module reads from the text of a Go file beyond its parsed symbols and calls: types, signatures,
    constants, the functions that register a service and the literals that build one.

    An incremental update compares it to notice a change that can move the RPC edges of other files.
    """
    source = _GoSource([file_data])
    path, functions = _resolved_posix(file_data["path"]), file_data.get("functions") or ()
    source.declaration((source.package_of(path), ""))
    calls = file_data.get("function_calls") or ()
    registering = {(call.get("context") or (None, None, None))[2] for call in calls if call.get("name") in _REGISTRARS}
    bodies = [source.body(path, fn)[0] for fn in functions if fn.get("line_number") in registering]
    bodies += [list(_literals_of_any(source.text(path))), sorted(source.constants(source.package_of(path)).items())]
    return repr((sorted(source.types.items()), [source.signature(path, fn) for fn in functions], bodies))


def rpc_bridge_calls(
    all_file_data: List[Dict[str, Any]],
    emitted: Optional[set] = None,
    diagnostics: Optional[List[Dict[str, Any]]] = None,
    go_calls: Optional[GoCalls] = None,
) -> List[Dict[str, Any]]:
    """CALLS edges from Go RPC call sites to the registered service methods."""
    registers = any(
        call.get("name") in _REGISTRARS
        for fd in all_file_data
        if fd.get("lang") == "go"
        for call in fd.get("function_calls") or ()
    )
    if not registers:
        return []
    return RpcBridge(all_file_data, go_calls).calls(emitted, diagnostics)
