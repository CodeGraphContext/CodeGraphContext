# src/codegraphcontext/tools/indexing/resolution/js_constants.py
"""The text of a JavaScript or TypeScript expression that can have only one: `SERVICE + "Login"`.

It may be put together from literals, templates, constants, properties of a constant object and members of
an enum, from this module or an imported one. A variable that is not `const`, a parameter or the result of a
call may be anything, so an expression with one of them has no known text.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from ...languages.js_reexports import binding_imports
from .javascript_import_targets import JavascriptImportTargets
from .python_import_targets import _resolved_posix

_WRAPPERS = ("parenthesized_expression", "as_expression", "satisfies_expression", "non_null_expression")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}
_MAX_DEPTH = 32  # `const A = B, B = A` never ends
# functions that leave the properties of an object as they are, and those that hand out the objects in it
_READING = re.compile(r"Object\.(?:freeze|keys|is\w+|getOwnPropertyNames)|JSON\.stringify|structuredClone|console\.\w+")
_HANDING_OUT = re.compile(r"Object\.(?:values|entries|assign)")
_PATTERNS = ("array_pattern", "pair_pattern", "object_pattern", "assignment_pattern", "object_assignment_pattern", "rest_pattern")
_CHOOSING = ("||", "&&", "??")
_READERS = frozenset(
    """type_query export_specifier export_statement expression_statement unary_expression template_substitution
    for_in_statement""".split()
)
_EXPORTS = re.compile(r"(?:module\.)?exports\b")
_MEMBERS = ("member_expression", "subscript_expression")

_Place = Tuple[str, Any]  # path of a file, node in it


class JsConstants:
    def __init__(self, all_file_data: List[Dict[str, Any]]):
        self.files = {_resolved_posix(data["path"]): data for data in all_file_data}
        self.targets = JavascriptImportTargets(all_file_data)
        self._imports: Dict[str, Dict[str, Dict[str, Any]]] = {}  # path -> local name -> import
        self._properties: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
        self._names: Dict[str, Dict[str, List[Any]]] = {}  # path -> name -> the identifiers
        self._exports: Dict[Tuple[str, str], Optional[_Place]] = {}

    def first_arguments(
        self, path: str, method: str, in_markup: bool = False
    ) -> Dict[Tuple[int, str], Tuple[Any, Optional[str]]]:
        """(line, first argument as written) of the calls `x.method(...)` in the scripts of a file, or in its markup ->
        (call, the text of the argument)."""
        scripts = [(root, frozenset()) for root in self.targets.trees(path)]
        found, queue = {}, self.targets.markup_with_script(path) if in_markup else scripts
        while queue:
            node, hidden = queue.pop()
            queue.extend((child, hidden) for child in node.named_children)
            called = node.child_by_field_name("function") if node.type == "call_expression" else None
            if called and called.type == "await_expression":  # `await f<T>(x)` is read as a call of `await f`
                called = called.named_children[0]
            name = called.child_by_field_name("property") if called and called.type == "member_expression" else None
            arguments = node.child_by_field_name("arguments") if name and _text(name) == method else None
            if arguments and arguments.named_children and hidden.isdisjoint(_names_in(node) if hidden else ()):
                argument = arguments.named_children[0]
                found[(name.start_point[0] + 1, _text(argument))] = node, self.text((path, argument))
        return found

    def text(self, place: Optional[_Place], depth: int = 0) -> Optional[str]:
        """The text an expression always has, None if that is not known."""
        if place is None or depth > _MAX_DEPTH:
            return None
        (path, node), parts = place, None
        if node.type in _WRAPPERS:
            parts = [self.text((path, node.named_children[0]), depth + 1)]
        elif node.type in ("string", "template_string"):
            parts = [
                self.text((path, child.named_children[0]), depth + 1)
                if child.type == "template_substitution"
                else _unescaped(child)
                for child in node.named_children
            ]
        elif node.type == "binary_expression" and _text(node.child_by_field_name("operator")) == "+":
            parts = [self.text((path, node.child_by_field_name(side)), depth + 1) for side in ("left", "right")]
        elif node.type in ("identifier", "member_expression", "subscript_expression"):
            return self.text(self._value(path, node, depth + 1), depth + 1)
        return None if parts is None or None in parts else "".join(parts)

    def _value(self, path: str, node, depth: int) -> Optional[_Place]:
        """What *node*, a constant or a property of one, is declared with."""
        if depth > _MAX_DEPTH:
            return None
        if node.type in _WRAPPERS:
            return self._value(path, node.named_children[0], depth + 1)
        if node.type == "identifier":
            found = self._declared(path, node)
            return found and self._value(*found, depth + 1)
        if node.type not in _MEMBERS:
            return path, node
        holder, index = node.child_by_field_name("object"), node.child_by_field_name("index")
        name = self.text((path, index), depth + 1) if index else _text(node.child_by_field_name("property"))
        is_import = holder.type == "identifier" and self.targets.declarations(path).of(holder) is None
        module, original = self._imported(path, _text(holder)) if is_import else (None, "")
        if module and original == "*":
            found = self._exported(module, name)
        else:
            held = self._value(path, holder, depth + 1)
            found = held and self._property(*held, name)
        return found and self._value(*found, depth + 1)

    def _property(self, path: str, node, name: str) -> Optional[_Place]:
        """The value of the property *name* of an object, or of the member of an enum."""
        if node.type == "call_expression" and _text(node.child_by_field_name("function")) == "Object.freeze":
            node = next(iter(node.child_by_field_name("arguments").named_children), node)
        at = path, node.start_byte, node.end_byte
        if at not in self._properties:
            self._properties[at] = self._read_properties(path, node)
        found = self._properties[at].get(name)
        if found is None:
            return None
        return self._declared(path, found) if found.type == "shorthand_property_identifier" else (path, found)

    def _read_properties(self, path: str, node) -> Dict[str, Any]:
        """name -> value of the properties that an object always has, or of the members of an enum."""
        found: Dict[str, Any] = {}
        for entry in node.named_children if node.type in ("object", "enum_body") else ():
            key = entry.child_by_field_name("key") or entry.child_by_field_name("name")
            if entry.type == "spread_element" or key and key.type == "computed_property_name":
                return {}  # it may be any
            name = _literal(key) if key and key.type == "string" else _text(key or entry)
            if name is None:
                return {}
            found[name] = None if name in found else entry.child_by_field_name("value") or entry
        keys, holder, is_frozen, is_readonly = [], node.parent, node.type == "enum_body", False
        while holder and holder.type in (*_WRAPPERS, "arguments", "call_expression", "pair", "object"):
            if holder.type == "pair":  # an object in another one
                key = holder.child_by_field_name("key")
                keys.insert(0, _literal(key) if key.type == "string" else _text(key))
            elif holder.type == "call_expression":  # `Object.freeze({...})`
                is_frozen = is_frozen or not keys and _text(holder.child_by_field_name("function")) == "Object.freeze"
            elif holder.type == "as_expression":
                is_readonly = is_readonly or _text(holder).endswith(" as const")
            holder = holder.parent
        if is_frozen or not holder or holder.type != "variable_declarator":
            return found
        if None in keys:
            return {}
        changed = self._changed(path, holder, keys, is_readonly)
        return {} if None in changed else {name: value for name, value in found.items() if name not in changed}

    def _changed(self, path: str, declarator, keys: List[str], is_readonly: bool) -> set:
        """The names of the properties that may get another value, None among them if any may, of the object at *keys* of
        a constant: by `NAMES.login = ...`, or by whoever is given the object, `const other = NAMES`, unless its type
        *is_readonly*, `{...} as const`."""
        name, changed = _text(declarator.child_by_field_name("name")), set()
        declarations = self.targets.declarations(path)
        uses = [node for node in self._identifiers(path).get(name, ()) if _is_same(declarations.of(node), declarator)]
        if _is_same(declarations.at_top(name), declarator):
            uses += self._uses_elsewhere(path, name, declarator)
        for node in uses:
            taken, node = self._taken(node)
            if taken[: len(keys)] != keys[: len(taken)] and None not in taken:
                continue  # another part of the object
            use = _use(node)
            if use == "write" and len(taken) <= len(keys) + 1:
                changed.add(taken[len(keys)] if len(taken) > len(keys) else None)
            elif not is_readonly and (use == "value" and len(taken) <= len(keys) or use == "parts" and len(taken) < len(keys)):
                changed.add(None)
        return changed

    def _taken(self, node) -> Tuple[List[Optional[str]], Any]:
        """(["sub", "login"], the whole expression) for the NAMES of `NAMES.sub["login"]`; None for a name not known."""
        taken: List[Optional[str]] = []
        while node.parent:
            if node.parent.type in _WRAPPERS:
                node = node.parent
                continue
            if node.parent.type not in _MEMBERS or node.parent.child_by_field_name("object") != node:
                break
            node = node.parent
            index = node.child_by_field_name("index")
            taken.append(_literal(index) if index else _text(node.child_by_field_name("property")))
        return taken, node

    def _identifiers(self, path: str) -> Dict[str, List[Any]]:
        if path not in self._names:
            found = self._names[path] = {}
            queue = list(self.targets.trees(path))
            while queue:
                node = queue.pop()
                queue.extend(node.named_children)
                if node.type in ("identifier", "shorthand_property_identifier"):
                    found.setdefault(_text(node), []).append(node)
        return self._names[path]

    def _uses_elsewhere(self, path: str, name: str, declarator) -> List[Any]:
        """The uses of a constant in the modules that import it."""
        found = []
        for other in self.files if self._is_exported(path, name) else ():
            for local in self._locals(other) if other != path else ():
                module, original = self._imported(other, local)
                exported = self._exported(module, name if original == "*" else original) if module else None
                if not exported or exported[0] != path or not _is_same(exported[1], declarator.child_by_field_name("value")):
                    continue
                declarations = self.targets.declarations(other)
                nodes = [node for node in self._identifiers(other).get(local, ()) if declarations.of(node) is None]
                if original == "*":  # `import * as names`: names.NAMES
                    members = (node.parent for node in nodes if node.parent.type == "member_expression")
                    nodes = [m for m in members if _text(m.child_by_field_name("property")) == name]
                found += [node for node in nodes if not _is_import(node)]
        return found

    def _is_exported(self, path: str, name: str) -> bool:
        return any(b"export" in root.text and name.encode() in root.text for root in self.targets.trees(path))

    def _locals(self, path: str) -> List[str]:
        """The names under which a file has something of another module."""
        self._imported(path, "")
        return list(self._imports[path])

    def _declared(self, path: str, node) -> Optional[_Place]:
        """What the constant is declared with that the name *node* means where it stands."""
        declaration = self.targets.declarations(path).of(node)
        if declaration:
            value = _constant(declaration)
            return value and (path, value)
        module, original = self._imported(path, _text(node))
        return self._exported(module, original) if module and original != "*" else None

    def origin(self, path: str, identifier) -> Any:
        """What an identifier is declared with, here or in the indexed module it is imported from, None if that is not
        known."""
        declaration = self.targets.declarations(path).of(identifier)
        module, original = self._imported(path, _text(identifier)) if declaration is None else (None, "")
        return self.targets.declarations(module).at_top(original) if module and original != "*" else declaration

    def _imported(self, path: str, name: str) -> Tuple[Optional[str], str]:
        """(the module *name* is imported from, its name there)."""
        if path not in self._imports:
            imports = reversed(list(binding_imports(self.files[path])))
            self._imports[path] = {imp.get("alias") or imp.get("name"): imp for imp in imports}
        imp = self._imports[path].get(name)
        return (self.targets.module(path, imp.get("source")), imp["name"]) if imp else (None, "")

    def _exported(self, module: str, name: str) -> Optional[_Place]:
        """What the constant is declared with that a module exports as *name*, maybe from another one."""
        if (module, name) not in self._exports:
            self._exports[(module, name)] = self._read_export(module, name)
        return self._exports[(module, name)]

    def _read_export(self, module: str, name: str) -> Optional[_Place]:
        found = self.targets.function(module, name, lambda path, local: bool(self.targets.declarations(path).at_top(local)))
        value = _constant(self.targets.declarations(found[0]).at_top(found[1])) if isinstance(found, tuple) else None
        return value and (found[0], value)


def _text(node) -> str:
    return node.text.decode("utf-8", errors="ignore")


def _names_in(node) -> set:
    return {_text(node)} if node.type == "identifier" else set().union(*map(_names_in, node.named_children))


def _is_same(node, other) -> bool:
    """Whether two nodes are one place of a file. Its tree may have been made again in between."""
    if node is None or other is None:
        return node is other
    return node.type == other.type and node.start_point == other.start_point and node.end_point == other.end_point


def _is_import(node) -> bool:
    return node.parent.type in ("import_specifier", "import_clause", "namespace_import")


def _use(node) -> str:
    """What is done with an object or a property of it: "write", "read", "value" if it goes to somebody else, or "parts"
    if only what is in it does, `{ ...NAMES }`."""
    parent = node.parent
    if parent.type in _PATTERNS or parent.type == "for_in_statement" and parent.child_by_field_name("left") == node:
        return "write"  # `[NAMES.login] = names`
    if parent.type == "spread_element":
        return "parts"
    if parent.type == "binary_expression":
        return "value" if _text(parent.child_by_field_name("operator")) in _CHOOSING else "read"
    is_assignment = parent.type in ("assignment_expression", "augmented_assignment_expression")
    if is_assignment and parent.child_by_field_name("left") == node:
        return "write"
    if parent.type == "update_expression" or parent.type == "unary_expression" and _text(parent).startswith("delete"):
        return "write"
    if parent.type == "variable_declarator" and parent.child_by_field_name("name") == node:
        return "read"
    if parent.type in _READERS:
        return "read"
    if parent.type == "arguments":
        function = _text(parent.parent.child_by_field_name("function") or parent)
        if _HANDING_OUT.fullmatch(function):
            return "write" if function == "Object.assign" and parent.named_children[0] == node else "parts"
        return "read" if _READING.fullmatch(function) else "value"
    whole = parent if node.type == "shorthand_property_identifier" else node  # `module.exports = { NAMES }`
    if whole.parent.type == "assignment_expression" and _EXPORTS.match(_text(whole.parent.child_by_field_name("left"))):
        return "read"
    if parent.type == "variable_declarator" and parent.child_by_field_name("name").type == "object_pattern":
        return "parts"  # `const { login } = NAMES`
    if parent.type == "call_expression" and node.type in _MEMBERS:
        return "read"  # `NAMES.login()`
    return "value"


def _literal(node) -> Optional[str]:
    """The text of a string, None for anything else and for a character by its number."""
    parts = [_unescaped(child) for child in node.named_children] if node.type == "string" else [None]
    return None if None in parts else "".join(parts)


def _unescaped(node) -> Optional[str]:
    """What a part of a string stands for, None for a character by its number."""
    if node.type != "escape_sequence":
        return _text(node)
    escaped = _text(node)[1:]
    return None if escaped[:1] in "xu0123456789" else _ESCAPES.get(escaped, escaped)


def _constant(declaration) -> Optional[Any]:
    """The expression that a constant is declared with, or the members of an enum, None for anything else."""
    if declaration.type == "enum_declaration":
        return declaration.child_by_field_name("body")
    if declaration.type != "variable_declarator" or declaration.child_by_field_name("name").type != "identifier":
        return None
    return declaration.child_by_field_name("value") if _text(declaration.parent).startswith("const") else None
