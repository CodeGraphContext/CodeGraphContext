"""Which function a JavaScript or TypeScript call reaches, from what the code declares and assigns.

The parser records what every name holds (``languages/js_scopes.py``). Here the callee of a
call is evaluated from those facts, across files::

    new Engine().start()           the class
    this.engine.start()            the field's type, or what the class assigns to it
    function f(e: Engine)          the declared type
    list.forEach(e => e.start())   the type of the list's items
    makeEngine().start()           what the function is declared to return, or returns

Members are looked up in the class, then in what it extends.

Nothing is guessed. A name that may hold several things reaches all of them; when one part
cannot be evaluated the callee is unknown, and the call is left to the general resolution.

A *value* is None when unknown, or one of::

    ("instance", file, scope, types)        of a class, interface or type; an object literal
    ("class", file, scope, types)           the class itself
    ("function", file, scope, this, types)
    ("module", file)  ("namespace", file, scope)
    ("list", item)  ("map", item)  ("promise", value)  ("builtin", receiver, method)
    ("any", values)                         one of several; none for null and undefined
    ("outside", name)                       something the repository does not define

``types`` are the (name, value) pairs of the type parameters in force.
"""

from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ...languages.js_scopes import MODULE
from .js_modules import JsModules
from .js_runtime_globals import JS_RUNTIME_GLOBALS
from .python_import_targets import _resolved_posix

JS_LANGS = frozenset({"javascript", "typescript", "tsx"})

Value = Optional[Tuple]
Types = Tuple[Tuple[str, Value], ...]
#: What ``this`` is, and the type parameters in force.
Context = Tuple[Value, Types]

NOTHING = ("any", ())
OUTSIDE = ("outside", "")
#: The receiver is known, and has no such member.
MISSING = ("outside", "missing")
_NO_CONTEXT: Context = (None, ())
#: A type no file declares: of the language, or global.
_LIBRARY = ("outside", "type")

#: Nested lookups followed for one callee.
MAX_DEPTH = 60
#: A call that may reach more functions than this says too little about which one runs.
MAX_TARGETS = 10

_LISTS = frozenset({
    "Array", "ReadonlyArray", "Set", "ReadonlySet", "Iterable", "IterableIterator", "Iterator", "Generator",
    "AsyncIterable", "AsyncIterableIterator", "AsyncGenerator", "ArrayLike", "WeakSet",
})
_MAPS = frozenset({"Map", "ReadonlyMap", "WeakMap"})
_PROMISES = frozenset({"Promise", "PromiseLike"})
#: ``Wrapper<T, …>`` types with the members of T.
_WRAPPERS = frozenset({
    "Partial", "Required", "Readonly", "NonNullable", "Pick", "Omit", "Exclude", "Extract", "NoInfer", "WeakRef",
})
_ITEM = frozenset({"find", "findLast", "at", "pop", "shift"})
_SAME = frozenset({
    "filter", "slice", "concat", "reverse", "sort", "splice", "toSorted", "toReversed", "with", "values", "flat",
    "add", "fill", "copyWithin",
})
#: Methods that pass an item to a callback, and at which position.
_CALLBACKS = {
    **dict.fromkeys(("forEach", "map", "filter", "find", "findLast", "findIndex", "some", "every", "flatMap"), 0),
    "reduce": 1, "reduceRight": 1,
}
_GLOBALS = JS_RUNTIME_GLOBALS | frozenset({
    "Atomics", "Intl", "JSON", "Math", "Reflect", "WebAssembly", "arguments", "console", "document", "globalThis",
    "navigator", "process", "require", "window",
})
_IDENTITIES = frozenset({"Object.freeze", "Object.seal", "Object.create", "structuredClone"})


#: (path, name, line, label) of a definition in the graph.
Target = Tuple[str, str, int, str]


def _join(values: Iterable[Value]) -> Value:
    """One of *values*: None when one is unknown, the value itself when they agree."""
    found: List[Tuple] = []
    for value in values:
        if value is None:
            return None
        for part in value[1] if value[0] == "any" else (value,):
            if part not in found:
                found.append(part)
    return found[0] if len(found) == 1 else ("any", tuple(found))


def _parts(value: Value) -> Sequence[Value]:
    return value[1] if value is not None and value[0] == "any" else (value,)


class JsTargets:
    """Call targets for one link run, built from the run's parsed files."""

    def __init__(self, files: List[Dict[str, Any]]):
        self._files: Dict[str, Dict[int, Dict[str, Any]]] = {}
        self._calls: Dict[str, Dict[int, Tuple]] = {}
        self._nodes: Dict[str, Set[Tuple[str, int]]] = {}
        roots = set()
        for data in files:
            if data.get("lang") not in JS_LANGS or "js_scopes" not in data:
                continue
            path = _resolved_posix(data["path"])
            self._files[path], self._calls[path] = data["js_scopes"]["scopes"], data["js_scopes"]["calls"]
            self._nodes[path] = {
                (node["name"], node["line_number"]) for kind in ("functions", "classes") for node in data.get(kind, ())}
            if data.get("repo_path"):
                roots.add(_resolved_posix(str(data["repo_path"])))
        self._modules = JsModules(self._files, roots)
        self._cache: Dict[Tuple, Value] = {}
        self._active: Dict[Tuple, int] = {}
        self._partial: Dict[Tuple, Value] = {}
        self._reached = MAX_DEPTH

    # ── results ──
    def targets(self, path: str, call: int) -> Optional[List[Target]]:
        """The definitions a call reaches: none when it leaves the repository, None when unknown."""
        callee, scope = self._calls[path][call]
        if callee is None:
            return None
        self._active, self._partial, self._reached = {}, {}, MAX_DEPTH
        try:
            value = self._callee(callee, path, scope)
        except RecursionError:  # generated code nested past the interpreter's limit
            return None
        if value is None or value == NOTHING or (value == MISSING and callee[0] == "attr" and callee[1] == ("this",)):
            return None
        name = callee[1] if callee[0] == "new" else callee
        if value[0] == "outside" and name[0] == "name" and self._find(path, scope, name[1]) is None:
            return None  # a global: the general resolution knows those
        found: List[Target] = []
        for part in _parts(value):
            target = self._definition(part)
            if target is not None and target not in found:
                found.append(target)
        if not found and callee[0] == "name" and any(part[0] == "function" for part in _parts(value)):
            return None  # a callback with a declared type: what callers pass is the general resolution's work
        return found if len(found) <= MAX_TARGETS else []

    def _callee(self, callee: Tuple, path: str, scope: int) -> Value:
        if callee[0] == "super":
            value = self._evaluate(callee, path, scope, _NO_CONTEXT)
            return ("class",) + value[1:] if value is not None and value[0] == "instance" else value
        if callee[0] == "new":
            return self._settled(self._evaluate(callee[1], path, scope, _NO_CONTEXT))
        if callee[0] == "attr":
            # `c.html(…)`, where html is a getter that returns a function: the getter is what has a name.
            getter = self._getter(self._evaluate(callee[1], path, scope, _NO_CONTEXT), callee[2])
            if getter is not None:
                return getter
        return self._settled(self._evaluate(callee, path, scope, _NO_CONTEXT))

    def _definition(self, value: Value) -> Optional[Target]:
        if value is None or value[0] not in ("function", "class"):
            return None
        facts = self._files[value[1]][value[2]]
        name = next((name for name in (facts.get("assigned"), facts["name"])
                     if name and (name, facts["line"]) in self._nodes[value[1]]), None)
        return (value[1], name, facts["line"], "Class" if facts["kind"] == "class" else "Function") if name else None

    def edges(self, file_data: Dict[str, Any], call: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        """The CALLS rows of *call*, or None to leave it to the general resolution."""
        path = _resolved_posix(file_data["path"])
        targets = self.targets(path, call["js_call"]) if call["js_call"] in self._calls.get(path, ()) else None
        if targets is None:
            return None
        caller = self._caller(path, self._calls[path][call["js_call"]][1])
        sure = len(targets) == 1
        return [{
            **caller,
            "called_name": name, "called_file_path": target, "called_line_number": line, "target_label": label,
            "line_number": call["line_number"], "args": call.get("args", []),
            "full_call_name": call.get("full_name", name),
            "confidence": 0.95 if sure else 0.72, "confidence_label": "EXTRACTED" if sure else "INFERRED",
            "resolution_tier": 3 if sure else 4,
        } for target, name, line, label in targets]

    def _caller(self, path: str, scope: Optional[int]) -> Dict[str, Any]:
        """The innermost function of the graph around *scope*, or the file."""
        while scope is not None:
            facts = self._files[path][scope]
            if facts["kind"] == "function" and (facts["name"], facts["line"]) in self._nodes[path]:
                return {"type": "function", "caller_name": facts["name"], "caller_file_path": path,
                        "caller_line_number": facts["line"]}
            scope = facts["parent"]
        return {"type": "file", "caller_name": path.rsplit("/", 1)[-1], "caller_file_path": path,
                "caller_line_number": 0}

    # ── evaluation ──
    def _memo(self, key: Tuple, compute: Callable[[], Value]) -> Value:
        """*compute()* once per *key*. A value that depends on itself (``x = x || {}``) reads as
        NOTHING while it is computed. What was computed inside such a cycle, or cut off at
        MAX_DEPTH, is kept for the current call only, so results never depend on the order
        calls are resolved in."""
        if key in self._cache:
            return self._cache[key]
        if key in self._active:
            self._reached = min(self._reached, self._active[key])
            return NOTHING
        if key in self._partial:
            self._reached = -1
            return self._partial[key]
        depth = len(self._active)
        if depth >= MAX_DEPTH:
            self._reached = -1
            return None
        outer, self._reached = self._reached, MAX_DEPTH
        self._active[key] = depth
        try:
            value = compute()
        finally:
            del self._active[key]
        if self._reached >= depth:
            self._cache[key] = value
            self._reached = outer
        else:
            self._partial[key] = value
            self._reached = min(outer, self._reached)
        return value

    def _evaluate(self, expr: Optional[Tuple], path: str, scope: int, context: Context) -> Value:
        if expr is None:
            return None
        kind = expr[0]
        if kind == "name":
            return self._name(expr[1], path, scope, context)
        if expr == ("attr", ("name", "module"), "exports") and self._find(path, scope, "module") is None:
            return ("module", path)
        if kind == "attr":
            return self._member(self._evaluate(expr[1], path, scope, context), expr[2])
        if kind in ("call", "new"):
            called = self._settled(self._evaluate(expr[1], path, scope, context))
            return _join(self._result(part, kind == "new", expr, path, scope, context) for part in _parts(called))
        if kind == "this":
            return self._this(path, scope, context)
        if kind == "super":
            return self._super(path, scope, context)
        if kind == "function":
            return ("function", path, expr[1], context[0], context[1])
        if kind in ("class", "object"):
            return ("class" if kind == "class" else "instance", path, expr[1], context[1])
        if kind == "any":
            return _join(self._evaluate(part, path, scope, context) for part in expr[1])
        if kind == "list":
            return ("list", _join(self._evaluate(part, path, scope, context) for part in expr[1]))
        if kind == "item":
            return self._item(self._evaluate(expr[1], path, scope, context))
        if kind == "await":
            return self._awaited(self._evaluate(expr[1], path, scope, context))
        if kind == "as":
            return self._type(expr[1], path, scope, context)
        if kind == "require":
            return self._module(path, expr[1]) if self._find(path, scope, "require") is None else None
        if kind == "import":
            return ("promise", self._module(path, expr[1]))
        if kind == "parameter":
            return self._parameter(path, expr[1], expr[2], context)
        return OUTSIDE  # plain

    def _find(self, path: str, scope: Optional[int], name: str) -> Optional[int]:
        scopes = self._files[path]
        while scope is not None and name not in scopes[scope]["names"]:
            scope = scopes[scope]["parent"]
        return scope

    def _name(self, name: str, path: str, scope: int, context: Context) -> Value:
        owner = self._find(path, scope, name)
        if owner is None and name == "exports":
            return ("module", path)
        if owner is None:  # a script may use what another script defines
            return ("outside", name) if name in _GLOBALS else None
        if owner == MODULE:
            context = _NO_CONTEXT
        bindings = [
            binding for binding in self._files[path][owner]["names"][name]
            if binding[0] != "definition" or self._files[path][binding[1]]["kind"] not in ("interface", "alias")]
        if not bindings:
            return None
        return self._memo(("name", path, owner, name, context), lambda: self._bound(bindings, path, context))

    def _bound(self, bindings: Sequence[Tuple], path: str, context: Context) -> Value:
        """What the bindings of a name or the declarations of a member hold together."""
        functions = [b[1] for b in bindings if b[0] == "method"
                     or b[0] == "definition" and self._files[path][b[1]]["kind"] == "function"]
        if functions:
            # An overloaded function is its implementation, or its first signature.
            written = [key for key in functions if not self._files[path][key]["signature"]]
            return ("function", path, (written or functions)[-1 if written else 0]) + context
        declared = [b for b in bindings if b[0] == "type"]
        if not declared and bindings[0][0] == "parameter":
            # What a callback is passed has the type its caller declares, whatever is assigned later.
            value = self._binding(bindings[0], path, context)
            if value is not None:
                return value
        return _join(self._binding(binding, path, context) for binding in declared or bindings)

    def _binding(self, binding: Tuple, path: str, context: Context) -> Value:
        kind = binding[0]
        if kind == "value":
            return self._evaluate(binding[1], path, binding[2], context)
        if kind == "type":
            return self._type(binding[1], path, binding[2], context)
        if kind == "import":
            return self._imported(path, binding[1], binding[2], False)
        if kind == "parameter":
            return self._parameter(path, binding[1], binding[2], context)
        if kind == "getter":
            return self._returned(path, binding[1], context)
        facts = self._files[path][binding[1]]
        return ("namespace" if facts["kind"] == "namespace" else "class", path, binding[1]) + (
            () if facts["kind"] == "namespace" else ((),))

    def _this(self, path: str, scope: Optional[int], context: Context) -> Value:
        scopes = self._files[path]
        static = False
        while scope is not None:
            facts = scopes[scope]
            if facts["kind"] == "function" and not facts["arrow"]:
                if facts["owner"] is None:
                    return ("instance", path, scope, ()) if facts.get("members") or facts.get("bases") else None
                scope, static = facts["owner"], facts["static"]
                facts = scopes[scope]
                break
            if facts["kind"] == "class":
                break
            scope = facts["parent"]
        if scope is None:
            return None
        if context[0] is not None:
            return context[0]
        return ("class" if static else "instance", path, scope, ())

    def _super(self, path: str, scope: int, context: Context) -> Value:
        """What ``super`` looks members up in."""
        this = self._this(path, scope, _NO_CONTEXT)
        if this is None or self._files[path][this[2]]["kind"] != "class":
            return None
        bases = self._bases(path, this[2], context[1])
        if len(bases) != 1 or bases[0] is None or bases[0][0] != "class":
            return bases[0] if len(bases) == 1 else None
        return (this[0],) + bases[0][1:]

    # ── modules ──
    def _module(self, importer: str, specifier: Optional[str]) -> Value:
        if specifier is None:
            return None
        found = self._modules.find(importer, specifier)
        if found is not None:
            return ("module", found)
        return None if self._modules.is_relative(specifier) else OUTSIDE

    def _imported(self, importer: str, specifier: str, name: str, as_type: bool) -> Value:
        module = self._module(importer, specifier)
        if module is None or module[0] == "outside" or name == "*":
            return module
        return self._export(module[1], MODULE, name, as_type)

    def _export(self, path: str, scope: int, name: str, as_type: bool) -> Value:
        """What a module or a namespace exports as *name*; MISSING when it does not."""
        return self._memo(("export", path, scope, name, as_type),
                          lambda: self._find_export(path, scope, name, as_type))

    def _find_export(self, path: str, scope: int, name: str, as_type: bool) -> Value:
        facts = self._files[path][scope]
        if name in facts["exports"]:
            found = []
            for binding in facts["exports"][name]:
                if binding[0] == "import":
                    found.append(self._imported(path, binding[1], binding[2], as_type))
                elif as_type and binding[1] is not None and binding[1][0] == "name":
                    found.append(self._find_type((binding[1][1],), path, binding[2]))
                else:
                    found.append(self._binding(binding, path, _NO_CONTEXT))
            return _join(found)
        for specifier in facts["stars"] if name != "default" else ():
            module = self._module(path, specifier)
            found = self._export(module[1], MODULE, name, as_type) if module is not None and module[0] == "module" \
                else module
            if found != MISSING and found != NOTHING:
                return found
        exported = self._exported(path, scope)
        if exported == NOTHING:
            # `import x from` a CommonJS module, or a script that exports nothing it shows.
            return ("module", path) if name == "default" and facts["exports"] else MISSING
        if name == "default":
            return exported
        member = self._member(exported, name)
        return ("instance",) + member[1:] if as_type and member is not None and member[0] == "class" else member

    def _exported(self, path: str, scope: int) -> Value:
        """What ``module.exports = …`` or ``export = …`` makes the module."""
        facts = self._files[path][scope]
        return self._memo(("exported", path, scope), lambda: _join(
            self._binding(binding, path, _NO_CONTEXT) for binding in facts["exported"]))

    def _settled(self, value: Value) -> Value:
        """The function or class a module is, when it is used as one."""
        if value is not None and value[0] == "module":
            exported = self._exported(value[1], MODULE)
            return exported if exported != NOTHING else value
        return value

    # ── members ──
    def _member(self, value: Value, name: str) -> Value:
        if value is None:
            return None
        kind = value[0]
        if kind == "any":
            found = [self._member(part, name) for part in value[1]]
            return _join([member for member in found if member != MISSING] or found)
        if kind == "outside":
            return ("outside", f"{value[1]}.{name}" if value[1] else "")
        if kind == "module":
            found = self._export(value[1], MODULE, name, False)
            return None if found == MISSING and not self._files[value[1]][MODULE]["exports"] else found
        if kind == "namespace":
            return self._export(value[1], value[2], name, False)
        if kind == "function":
            members = self._files[value[1]][value[2]].get("statics", {})
            if name in members:
                return self._bound(members[name], value[1], (value, ()))
            if name == "prototype":
                return ("instance", value[1], value[2], ())
            return ("builtin", value, name)
        if kind in ("list", "map", "promise", "builtin"):
            return ("builtin", value, name)
        if kind == "class" and name == "prototype":
            return ("instance",) + value[1:]
        return self._memo(("member", value, name), lambda: self._inherited(value, value, name, set()))

    def _getter(self, value: Value, name: str) -> Value:
        """The getter a read of ``value.name`` runs, if that is what it does."""
        seen = set()
        while value is not None and value[0] in ("instance", "class") and value[1:3] not in seen:
            seen.add(value[1:3])
            facts = self._files[value[1]][value[2]]
            members = (facts.get("statics" if value[0] == "class" else "members") or {}).get(name)
            if members:
                return ("function", value[1], members[0][1], value, value[3]) if members[0][0] == "getter" else None
            bases = self._bases(value[1], value[2], value[3])
            base = bases[0] if bases else None
            value = (value[0],) + base[1:] if base is not None and base[0] == "class" else None
        return None

    def _inherited(self, value: Tuple, this: Tuple, name: str, seen: Set[Tuple[str, int]]) -> Value:
        """*name* as the class, interface or object *value* declares or inherits it."""
        static, path, key, types = value[0] == "class", value[1], value[2], value[3]
        if (path, key) in seen:
            return MISSING
        seen.add((path, key))
        facts = self._files[path][key]
        merged = [facts]
        if facts["kind"] in ("class", "interface") and facts["name"]:
            # interface A {…} interface A {…}: one type
            merged += [
                other for binding in self._files[path][facts["parent"]]["names"].get(facts["name"], ())
                if binding[0] == "definition" and binding[1] != key
                for other in [self._files[path][binding[1]]] if other["kind"] == "interface"]
        for declared in merged:
            members = declared.get("statics" if static else "members") or {}
            if name in members:
                return self._bound(members[name], path, (this, types))
        unknown: Value = MISSING
        for expr, scope in reversed(facts.get("spreads", ())):
            found = self._member(self._evaluate(expr, path, scope, (None, types)), name)
            if found != MISSING:
                return found
        bases = self._bases(path, key, types)
        if facts["kind"] == "object" and facts["used_as"]:
            bases.append(self._contextual(path, key, (None, types)))
        if not static:
            bases = [("instance",) + b[1:] if b is not None and b[0] in ("class", "function") else b for b in bases]
            bases = [b[:3] + ((),) if b is not None and b[0] == "instance" and len(b) > 4 else b for b in bases]
            for declared in merged:
                if declared["kind"] == "interface":
                    bases += [self._type(t, path, key, (None, types)) for t in declared["implements"]]
        for base in (part for base in bases for part in _parts(base)):
            if base is not None and base[0] in ("instance", "class"):
                found = self._inherited(base, this, name, seen)
            else:
                found = self._member(base, name)
            if found is not None and found != MISSING and found[0] != "outside":
                return found
            if unknown is not None and found != MISSING:
                unknown = found
        if unknown == MISSING and "[]" in (facts.get("members") or {}):
            return self._bound(facts["members"]["[]"], path, (this, types))
        return unknown

    def _bases(self, path: str, key: int, types: Types) -> List[Value]:
        """What a class extends, as classes with their type arguments."""
        found = []
        for expr, arguments, scope in self._files[path][key].get("bases", ()):
            base = self._settled(self._evaluate(expr, path, scope, (None, types)))
            if base is not None and base[0] == "outside" and base[1] in _LISTS | _MAPS:
                base = self._library_type(base[1], arguments, path, scope, (None, types))
            elif base is not None and base[0] == "class" and arguments:
                base = base[:3] + (self._arguments(base, arguments, path, scope, (None, types)),)
            found.append(base)
        return found

    def _arguments(self, value: Tuple, arguments: Sequence, path: str, scope: int, context: Context) -> Types:
        """The type parameters of a class, alias or function bound to *arguments*."""
        generics = self._files[value[1]][value[2]].get("generics", ())
        return tuple(
            (name, self._type(argument, path, scope, context)) for (name, *_), argument in zip(generics, arguments))

    # ── calls ──
    def _result(self, called: Value, is_new: bool, expr: Tuple, path: str, scope: int, context: Context) -> Value:
        """What calling, or constructing, *called* gives."""
        if called is None:
            return None
        kind = called[0]
        arguments, type_arguments = expr[2], expr[3]

        def argument(index: int) -> Value:
            return self._evaluate(arguments[index], path, scope, context) if index < len(arguments) else NOTHING

        if kind == "outside":
            return self._library_result(
                called[1], is_new, argument, len(arguments), type_arguments, path, scope, context)
        if kind == "class":
            if not is_new:
                return None
            if type_arguments:
                return ("instance",) + called[1:3] + (self._arguments(called, type_arguments, path, scope, context),)
            constructor = self._files[called[1]][called[2]]["members"].get("constructor")
            if constructor and self._files[called[1]][called[2]]["generics"]:
                generics = self._files[called[1]][called[2]]["generics"]
                return ("instance",) + called[1:3] + (
                    self._inferred(called[1], constructor[-1][1], generics, argument, len(arguments)),)
            return ("instance",) + called[1:]
        if kind == "builtin":
            return self._builtin_result(called[1], called[2], argument)
        if kind == "instance":
            signature = self._member(called, "new()" if is_new else "()")
            return self._result(signature, False, expr, path, scope, context) \
                if signature is not None and signature[0] == "function" else None
        if kind != "function":
            return None
        facts = self._files[called[1]][called[2]]
        if is_new and not facts["signature"]:
            return ("instance", called[1], called[2], ())
        key = self._overload(called, len(arguments))
        facts = self._files[called[1]][key]
        if type_arguments:
            types = self._arguments(called[:2] + (key,), type_arguments, path, scope, context)
        elif facts["generics"]:
            types = self._inferred(called[1], key, facts["generics"], argument, len(arguments))
        else:
            types = ()
        return self._returned(called[1], key, (called[3], types + called[4]))

    def _overload(self, called: Tuple, count: int) -> int:
        """The signature of an overloaded function that takes *count* arguments."""
        path, key = called[1], called[2]
        scopes = self._files[path]
        facts = scopes[key]
        holder = scopes[facts["parent"]]
        named = holder["names"].get(facts["name"], ()) if facts["owner"] is None else \
            (holder.get("statics" if facts["static"] else "members") or {}).get(facts["name"], ())
        signatures = [b[1] for b in named if b[0] in ("definition", "method") and scopes[b[1]]["kind"] == "function"
                      and scopes[b[1]]["signature"]]
        fitting = [k for k in signatures if len(scopes[k]["parameters"]) >= count
                   or any(parameter["rest"] for parameter in scopes[k]["parameters"])]
        return (fitting or [key])[0]

    def _returned(self, path: str, key: int, context: Context) -> Value:
        return self._memo(("returned", path, key, context), lambda: self._find_returned(path, key, context))

    def _find_returned(self, path: str, key: int, context: Context) -> Value:
        function = self._files[path][key]
        if function["returns"] is not None:
            return self._type(function["returns"], path, key, context)
        if function["signature"] or function["generator"]:
            return None
        declared = self._declared_return(path, key, context)
        if declared is not None:
            return declared
        value = _join(self._evaluate(expr, path, scope, context) for expr, scope in function["values"])
        return ("promise", self._awaited(value)) if function["is_async"] else value

    def _declared_return(self, path: str, key: int, context: Context) -> Value:
        """What a function is declared to return, by itself or by the variable it is assigned to."""
        function = self._files[path][key]
        if function["returns"] is not None:
            return self._type(function["returns"], path, key, context)
        if function["used_as"] is None or function["used_as"][1] is not None:
            return None
        declared = self._contextual(path, key, context)
        return self._returned(declared[1], declared[2], declared[3:]) \
            if declared is not None and declared[0] == "function" and declared[1:3] != (path, key) else None

    def _inferred(self, path: str, key: int, generics: Sequence, argument: Callable[[int], Value], count: int) -> Types:
        """Type parameters from the arguments of a call: ``first<T>(items: T[])``."""
        names = {generic[0] for generic in generics}
        found: Dict[str, Value] = {}

        def match(declared: Optional[Tuple], value: Value) -> None:
            if declared is None or value is None:
                return
            if declared[0] == "ref":
                name = declared[1][0]
                if declared[1] == (name,) and name in names:
                    found.setdefault(name, value)
                elif name in _LISTS and declared[2] and value[0] == "list":
                    match(declared[2][0], value[1])
                elif name in _PROMISES and declared[2]:
                    match(declared[2][0], self._awaited(value))
            elif declared[0] == "list" and value[0] == "list":
                match(declared[1], value[1])
            elif declared[0] == "any":
                for part in declared[1]:
                    match(part, value)
            elif declared[0] == "signature" and value[0] == "function":
                match(self._files[path][declared[1]]["returns"], self._returned(value[1], value[2], value[3:]))

        for position, parameter in enumerate(self._files[path][key]["parameters"][:count]):
            value = argument(position)
            match(parameter["type"], ("list", value) if parameter["rest"] and value is not None else value)
        return tuple((generic[0], found[generic[0]]) for generic in generics if generic[0] in found)

    def _parameter(self, path: str, function: int, position: int, context: Context) -> Value:
        """A parameter without a type, from what the function is passed to."""
        if self._files[path][function].get("used_as") is None:
            return None
        return self._memo(("parameter", path, function, position, context),
                          lambda: self._passed(path, function, position, context))

    def _contextual(self, path: str, key: int, context: Context) -> Value:
        """The declared type of what a function or an object literal is passed or assigned to."""
        callee, argument, type_arguments, declared, scope = self._files[path][key]["used_as"]
        if argument is None:
            return self._type(callee, path, scope, context)
        called = self._settled(self._evaluate(callee, path, scope, context))
        if called is not None and called[0] == "class":
            constructor = self._files[called[1]][called[2]]["members"].get("constructor")
            called = ("function", called[1], constructor[-1][1], None, called[3]) if constructor else None
        if called is None or called[0] != "function":
            return None
        parameters = self._files[called[1]][called[2]]["parameters"]
        if argument >= len(parameters):
            return None
        types = self._arguments(called, type_arguments, path, scope, context)
        returns = self._files[called[1]][called[2]].get("returns")
        if not types and declared and returns and declared[0] == returns[0] == "ref" and declared[1][-1] == returns[1][-1]:
            # const box: Box<Item> = makeBox(…), where makeBox<T>(…): Box<T>
            types = tuple((given[1][0], self._type(wanted, path, scope, context))
                          for given, wanted in zip(returns[2], declared[2]) if given and given[0] == "ref")
        return self._type(parameters[argument]["type"], called[1], called[2], (called[3], types + called[4]))

    def _passed(self, path: str, key: int, position: int, context: Context) -> Value:
        """What the function *key* gets as its parameter at *position*."""
        callee, argument, _, _, scope = self._files[path][key]["used_as"]
        if argument is not None:
            called = self._evaluate(callee, path, scope, context)
            if called is not None and called[0] == "builtin":
                receiver, method = called[1], called[2]
                if receiver[0] == "promise":
                    return receiver[1] if method == "then" and argument == position == 0 else None
                item = receiver[1] if receiver[0] in ("list", "map") else None
                return item if argument == 0 and _CALLBACKS.get(method) == position else None
        declared = self._contextual(path, key, context)
        if declared is not None and declared[0] == "instance":
            declared = self._member(declared, "()")
        if declared is None or declared[0] != "function":
            return None
        parameters = self._files[declared[1]][declared[2]]["parameters"]
        if position >= len(parameters):
            return None
        return self._type(parameters[position]["type"], declared[1], declared[2], declared[3:])

    # ── the standard library ──
    def _item(self, value: Value) -> Value:
        if value is None:
            return None
        if value[0] == "any":
            return _join(self._item(part) for part in value[1])
        if value[0] in ("list", "map"):
            return value[1]
        if value[0] == "instance":
            found = self._member(value, "[]")
            return found if found != MISSING else None
        return OUTSIDE if value == OUTSIDE else None

    def _awaited(self, value: Value) -> Value:
        if value is not None and value[0] == "any":
            return _join(self._awaited(part) for part in value[1])
        return value[1] if value is not None and value[0] == "promise" else value

    def _builtin_result(self, receiver: Value, method: str, argument: Callable[[int], Value]) -> Value:
        def returned(value: Value) -> Value:
            return self._returned(value[1], value[2], value[3:]) if value is not None and value[0] == "function" else None

        kind = receiver[0]
        if kind == "list":
            if method in _ITEM:
                return receiver[1]
            if method in _SAME:
                return receiver
            if method in ("map", "flatMap"):
                value = returned(argument(0))
                return ("list", self._item(value) if method == "flatMap" and value and value[0] == "list" else value)
        elif kind == "map":
            if method == "get":
                return receiver[1]
            if method == "values":
                return ("list", receiver[1])
            if method == "set":
                return receiver
        elif kind == "promise":
            if method in ("catch", "finally"):
                return receiver
            if method == "then":
                return ("promise", self._awaited(returned(argument(0))))
        elif kind == "function":
            if method == "bind":
                return receiver
            if method in ("call", "apply"):
                return returned(receiver)
        return None

    def _library_result(self, name: str, is_new: bool, argument: Callable[[int], Value], count: int,
                        type_arguments: Sequence, path: str, scope: int, context: Context) -> Value:
        if is_new:
            if type_arguments and name in _LISTS | _MAPS:
                return self._type(("ref", (name,), type_arguments), path, scope, context)
            if name in ("Set", "Array") or name in _MAPS:
                items = self._item(argument(0)) if name == "Set" else None
                return ("map" if name in _MAPS else "list", items)
            return ("promise", None) if name == "Promise" else OUTSIDE
        if name == "Promise.resolve":
            return ("promise", self._awaited(argument(0)))
        if name == "Promise.all":
            return ("promise", ("list", self._awaited(self._item(argument(0)))))
        if name in ("Array.from", "Object.values"):
            return ("list", self._item(argument(0)))
        if name in _IDENTITIES:
            return argument(0)
        # A library gives back something of the repository only if it was handed it.
        given = (argument(index) for index in range(count))
        return None if type_arguments or any(v is None or v[0] != "outside" and v != NOTHING for v in given) \
            else OUTSIDE

    # ── types ──
    def _type(self, declared: Optional[Tuple], path: str, scope: int, context: Context) -> Value:
        """The value a name declared as *declared* holds."""
        if declared is None:
            return None
        kind = declared[0]
        if kind == "ref":
            return self._named_type(declared[1], declared[2], path, scope, context)
        if kind == "list":
            return ("list", self._type(declared[1], path, scope, context))
        if kind == "any":
            return _join(self._type(part, path, scope, context) for part in declared[1])
        if kind == "all":
            return self._intersection([self._type(part, path, scope, context) for part in declared[1]])
        if kind == "literal":
            return ("instance", path, declared[1], context[1])
        if kind == "signature":
            return ("function", path, declared[1]) + context
        if kind == "typeof":
            return self._evaluate(declared[1], path, scope, context)
        if kind == "member":
            return self._member(self._type(declared[1], path, scope, context), declared[2])
        if kind == "returned":
            return self._declared_return(path, declared[1], context)
        if kind == "this":
            return context[0] or self._this(path, scope, context)
        return OUTSIDE  # plain

    @staticmethod
    def _intersection(values: List[Value]) -> Value:
        """``A & B`` has the members of both: kept as alternatives, where a missing one is skipped."""
        known = [value for value in values if value is not None and value[0] != "outside"]
        return _join(known) if known else None if None in values else OUTSIDE

    def _named_type(self, names: Tuple[str, ...], arguments: Sequence, path: str, scope: int,
                    context: Context) -> Value:
        name = names[0]
        at: Optional[int] = scope
        while at is not None and len(names) == 1:
            facts = self._files[path][at]
            generic = next((g for g in facts.get("generics", ()) if g[0] == name), None)
            if generic is not None:
                bound = next((value for known, value in context[1] if known == name), None)
                return bound if bound is not None else self._memo(
                    ("generic", path, at, name, context),
                    lambda: self._type(generic[2] or generic[1], path, at, context))
            if any(self._is_type(binding, path) for binding in facts["names"].get(name, ())):
                break
            at = facts["parent"]
        found = self._find_type(names, path, scope)
        if found == _LIBRARY:
            return self._library_type(name, arguments, path, scope, context)
        if found is None or found[0] not in ("instance", "alias"):
            return found if found is None or found[0] != "module" else None
        types = self._arguments(found, arguments, path, scope, context)
        if found[0] == "instance":
            return found[:3] + (types or found[3],)
        return self._memo(("alias",) + found[1:3] + (types,), lambda: self._type(
            self._files[found[1]][found[2]]["value"], found[1], found[2], (None, types)))

    def _find_type(self, names: Tuple[str, ...], path: str, scope: Optional[int]) -> Value:
        """The declaration a type's name stands for, an alias as ("alias", file, scope, ()).
        _LIBRARY when nothing in the file declares it."""
        scopes = self._files[path]
        bindings: List[Tuple] = []
        while scope is not None and not bindings:
            bindings = [b for b in scopes[scope]["names"].get(names[0], ()) if self._is_type(b, path)]
            scope = scopes[scope]["parent"]
        if not bindings:
            return _LIBRARY if len(names) == 1 else OUTSIDE
        found = self._declared_type(bindings[0], path, len(names) > 1)
        for part in names[1:]:
            if found is None or found[0] not in ("module", "namespace"):
                return OUTSIDE if found is not None and found[0] == "outside" else None
            found = self._export(found[1], found[2] if found[0] == "namespace" else MODULE, part, True)
        return found

    def _is_type(self, binding: Tuple, path: str) -> bool:
        if binding[0] != "definition":
            return binding[0] in ("import", "value")
        facts = self._files[path][binding[1]]  # a function with members is a constructor
        return facts["kind"] != "function" or bool(facts.get("members"))

    def _declared_type(self, binding: Tuple, path: str, qualifies: bool) -> Value:
        if binding[0] == "import":
            return self._imported(path, binding[1], binding[2], not qualifies or binding[2] != "*")
        if binding[0] == "definition":
            kind = self._files[path][binding[1]]["kind"]
            if kind == "namespace":
                return ("namespace", path, binding[1])
            return ("alias" if kind == "alias" else "instance", path, binding[1], ())
        value = self._settled(self._binding(binding, path, _NO_CONTEXT))
        return ("instance",) + value[1:] if value is not None and value[0] == "class" else \
            value if value is not None and value[0] in ("module", "outside") else None

    def _library_type(self, name: str, arguments: Sequence, path: str, scope: int, context: Context) -> Value:
        def argument(index: int) -> Value:
            return self._type(arguments[index], path, scope, context) if index < len(arguments) else None

        if name in _LISTS:
            return ("list", argument(0))
        if name in _MAPS or name == "Record":
            return ("map", argument(1))
        if name in _PROMISES:
            return ("promise", self._awaited(argument(0)))
        if name == "Awaited":
            return self._awaited(argument(0))
        if name in _WRAPPERS or name == "ThisType":
            return argument(0)
        if name == "InstanceType":
            value = argument(0)
            return ("instance",) + value[1:] if value is not None and value[0] == "class" else None
        if name == "ReturnType":
            value = argument(0)
            return self._returned(value[1], value[2], value[3:]) if value is not None and value[0] == "function" \
                else None
        return ("outside", "")
