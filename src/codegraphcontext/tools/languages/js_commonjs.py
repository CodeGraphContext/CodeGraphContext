"""What CommonJS ``require()`` bindings refer to and what a file exports.

The parser records two facts per file, both as plain data:

* on a call, ``require_target``: the ``(specifier, members)`` its callee was
  required from, so ``utils.fs.read()`` after ``const utils = require('./utils')``
  has ``("./utils", ("fs", "read"))``;
* on the file, ``commonjs_exports``: the value of ``module.exports``.

A value is a dict with any of ``definition`` (label, name, line), ``require``
(specifier, members), ``members`` (property name to value) and ``spreads`` (the
values an object literal spreads). Names follow JavaScript's scoping. A name or
property that may hold different values at run time has none here.
"""

from codegraphcontext.utils.tree_sitter_manager import execute_query

# A chain of names longer than this is given up on.
_MAX_DEPTH = 32

_FUNCTIONS = frozenset({
    "function_declaration", "function_expression", "arrow_function", "method_definition",
    "generator_function", "generator_function_declaration",
})
_CLASSES = frozenset({"class_declaration", "class"})
_BLOCKS = frozenset({
    "program", "statement_block", "for_statement", "for_in_statement", "switch_body", "class_static_block",
})

_BINDINGS_QUERY = """
    (variable_declarator) @node
    (function_declaration) @node
    (generator_function_declaration) @node
    (function_expression) @node
    (generator_function) @node
    (arrow_function) @node
    (method_definition) @node
    (class_declaration) @node
    (class) @node
    (catch_clause) @node
    (for_in_statement) @node
    (import_statement) @node
    (assignment_expression) @node
    (augmented_assignment_expression) @node
    (update_expression) @node
"""


def _text(node):
    return node.text.decode("utf-8", errors="replace")


def _string(node):
    return _text(node)[1:-1] if node is not None and node.type == "string" else None


def _unwrap(node):
    while node is not None and node.type == "parenthesized_expression" and node.named_child_count == 1:
        node = node.named_child(0)
    return node


class _Binding:
    """One declared name, or ``module.exports``."""

    def __init__(self):
        self.values = []  # (expression or None when unknown, properties taken from it)
        self.members = {}  # property name -> expressions assigned to it


class CommonjsFacts:
    def __init__(self, language, root, functions, classes):
        self._definitions = {}
        for label, items in (("Class", classes), ("Function", functions)):
            for item in items:
                self._definitions.setdefault((label, item["line_number"]), []).append(item["name"])
        self._scopes = {}
        self._exports = _Binding()
        self._read_values = {}
        self._reading = set()
        self._cut_short = 0
        # Two passes: an assignment may precede the hoisted name it assigns.
        nodes = [node for node, _ in execute_query(language, _BINDINGS_QUERY, root)]
        for node in nodes:
            self._declare(node)
        for node in nodes:
            self._assign(node)

    # -- declarations and assignments ----------------------------------------------------

    def _bind(self, scope, name):
        return self._scopes.setdefault(scope.id, {}).setdefault(name, _Binding())

    def _bind_pattern(self, scope, pattern, value=None, path=()):
        """Bind each name of a declaration; *value* None means unknown."""
        if pattern is None:
            return
        kind = pattern.type
        if kind in ("identifier", "shorthand_property_identifier_pattern"):
            path = path if kind == "identifier" else (*path, _text(pattern))
            self._bind(scope, _text(pattern)).values.append((value, path))
        elif kind == "object_pattern":
            for child in pattern.named_children:
                self._bind_pattern(scope, child, value, path)
        elif kind == "pair_pattern":
            key = pattern.child_by_field_name("key")
            known = key.type in ("property_identifier", "string")
            name = _string(key) or _text(key)
            self._bind_pattern(
                scope, pattern.child_by_field_name("value"), value if known else None, (*path, name))
        elif kind in ("assignment_pattern", "object_assignment_pattern"):
            # The default only applies when the module lacks the property.
            self._bind_pattern(scope, pattern.child_by_field_name("left"), value, path)
        elif kind in ("array_pattern", "rest_pattern", "formal_parameters"):
            for child in pattern.named_children:
                self._bind_pattern(scope, child)

    @staticmethod
    def _enclosing(node, kinds):
        node = node.parent
        while node.parent is not None and node.type not in kinds:
            node = node.parent
        return node

    def _declare(self, node):
        kind = node.type
        if kind == "variable_declarator":
            is_var = node.parent.type == "variable_declaration"
            scope = self._enclosing(node, _FUNCTIONS | {"class_static_block"} if is_var else _BLOCKS)
            value, name = node.child_by_field_name("value"), node.child_by_field_name("name")
            if value is not None:
                self._bind_pattern(scope, name, value)
            elif name is not None and name.type == "identifier":
                self._bind(scope, _text(name))
        elif kind == "import_statement":
            for clause in (c for c in node.named_children if c.type == "import_clause"):
                for name in self._import_names(clause):
                    self._bind_pattern(node.parent, name)
        elif kind == "catch_clause":
            self._bind_pattern(node, node.child_by_field_name("parameter"))
        elif kind == "for_in_statement":
            if node.child_by_field_name("kind") is not None:
                self._bind_pattern(node, node.child_by_field_name("left"))
        elif kind in _FUNCTIONS or kind in _CLASSES:
            name = node.child_by_field_name("name")
            if name is not None and name.type == "identifier":
                own = kind in ("function_expression", "generator_function", "class")
                scope = node if own else self._enclosing(node, _BLOCKS)
                self._bind(scope, _text(name)).values.append((node, ()))
            for field in ("parameters", "parameter"):
                self._bind_pattern(node, node.child_by_field_name(field))

    @staticmethod
    def _import_names(clause):
        for child in clause.named_children:
            if child.type == "identifier":
                yield child
            elif child.type == "namespace_import":
                yield child.named_child(0)
            elif child.type == "named_imports":
                for item in child.named_children:
                    yield item.child_by_field_name("alias") or item.child_by_field_name("name")

    def _assign(self, node):
        if node.type == "update_expression":
            target, value = node.child_by_field_name("argument"), None
        elif node.type in ("assignment_expression", "augmented_assignment_expression"):
            target = _unwrap(node.child_by_field_name("left"))
            value = node.child_by_field_name("right") if node.type == "assignment_expression" else None
        else:
            return
        if target is None:
            return
        if self._is_exports(target):
            # `exports = module.exports = f`: the inner assignment is its own node.
            if value is None or not self._is_exports(_unwrap(value)):
                self._exports.values.append((value, ()))
        elif target.type == "identifier":
            binding = self._lookup(target)
            if binding is not None:
                binding.values.append((value, ()))
        elif target.type == "member_expression":
            owner = _unwrap(target.child_by_field_name("object"))
            if self._is_exports(owner):
                binding = self._exports
            else:
                binding = self._lookup(owner) if owner.type == "identifier" else None
                if binding is not None and any(self._holds_exports(value) for value, _ in binding.values):
                    binding = self._exports
            if binding is not None:
                name = _text(target.child_by_field_name("property"))
                binding.members.setdefault(name, []).append(value)
        elif target.type in ("object_pattern", "array_pattern"):
            for name in self._pattern_names(target):
                binding = self._lookup(name)
                if binding is not None:
                    binding.values.append((None, ()))

    @classmethod
    def _pattern_names(cls, pattern):
        for child in pattern.named_children:
            if child.type in ("identifier", "shorthand_property_identifier_pattern"):
                yield child
            elif child.type != "member_expression":
                yield from cls._pattern_names(child)

    # -- reading expressions -------------------------------------------------------------

    def _lookup(self, identifier):
        name, node = _text(identifier), identifier.parent
        while node is not None:
            binding = self._scopes.get(node.id, {}).get(name)
            if binding is not None:
                return binding
            node = node.parent
        return None

    def _is_exports(self, node):
        """Whether *node* reads ``module.exports`` or the ``exports`` it starts as."""
        if node is None:
            return False
        if node.type == "identifier":
            return _text(node) == "exports" and self._lookup(node) is None
        if node.type != "member_expression":
            return False
        owner = node.child_by_field_name("object")
        return (
            owner.type == "identifier" and _text(owner) == "module" and self._lookup(owner) is None
            and _text(node.child_by_field_name("property")) == "exports"
        )

    def _holds_exports(self, expression):
        """Whether *expression* is the exports object: ``app = module.exports = {}``."""
        while expression is not None and expression.type == "assignment_expression":
            if self._is_exports(expression.child_by_field_name("left")):
                return True
            expression = _unwrap(expression.child_by_field_name("right"))
        return self._is_exports(expression)

    def _required(self, node):
        """The specifier of a ``require('…')`` call."""
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "identifier" or _text(callee) != "require":
            return None
        arguments = node.child_by_field_name("arguments")
        items = [c for c in arguments.named_children if c.type != "comment"] if arguments is not None else []
        if len(items) != 1 or self._lookup(callee) is not None:
            return None
        return _string(items[0])

    def _definition(self, node):
        """The parser's record of a function or class, found by its line and name."""
        label = "Class" if node.type in _CLASSES else "Function"
        line = node.start_point[0] + 1
        recorded = self._definitions.get((label, line), ())
        own = node.child_by_field_name("name")
        parent, assigned = node.parent, None
        if parent.type == "variable_declarator":
            assigned = parent.child_by_field_name("name")
        elif parent.type == "assignment_expression":
            left = parent.child_by_field_name("left")
            assigned = left.child_by_field_name("property") if left.type == "member_expression" else left
        for name in (assigned, own):
            if name is not None and _text(name) in recorded:
                return {"definition": (label, _text(name), line)}
        return None

    def value(self, node, depth=0):
        """What an expression evaluates to, or None when that isn't known."""
        node = _unwrap(node)
        if node is None:
            return None
        if depth > _MAX_DEPTH:
            self._cut_short += 1
            return None
        kind = node.type
        if kind in _FUNCTIONS or kind in _CLASSES:
            return self._definition(node)
        if kind == "assignment_expression":
            return self.value(node.child_by_field_name("right"), depth + 1)
        if kind == "call_expression":
            specifier = self._required(node)
            return {"require": (specifier, ())} if specifier else None
        if kind == "object":
            return self._object(node, depth)
        if self._is_exports(node):
            return self._read(self._exports, depth)
        if kind in ("identifier", "shorthand_property_identifier"):
            binding = self._lookup(node)
            return self._read(binding, depth) if binding is not None else None
        if kind == "member_expression":
            owner = self.value(node.child_by_field_name("object"), depth + 1)
            return self._select(owner, _text(node.child_by_field_name("property")))
        return None

    def _object(self, node, depth):
        members, spreads = {}, []
        for child in node.named_children:
            if child.type == "shorthand_property_identifier":
                members[_text(child)] = self.value(child, depth + 1)
            elif child.type == "pair":
                key = child.child_by_field_name("key")
                if key.type in ("property_identifier", "string"):
                    members[_string(key) or _text(key)] = self.value(child.child_by_field_name("value"), depth + 1)
            elif child.type == "method_definition":
                members[_text(child.child_by_field_name("name"))] = self._definition(child)
            elif child.type == "spread_element":
                spread = self.value(child.named_child(0), depth + 1)
                if spread:
                    spreads.append(spread)
        return {"members": members, "spreads": spreads}

    @staticmethod
    def _select(value, name):
        if not value:
            return None
        if "require" in value:
            specifier, members = value["require"]
            return {"require": (specifier, (*members, name))}
        return value.get("members", {}).get(name)

    def _agreed(self, assigned, depth):
        """The one value every assignment gives; ``void 0`` placeholders don't count."""
        found = []
        for expression, path in assigned:
            # `exports.a = exports.b = void 0` holds what its innermost right side does.
            while expression is not None and expression.type == "assignment_expression":
                expression = _unwrap(expression.child_by_field_name("right"))
            if expression is not None and _text(expression) in ("void 0", "undefined", "null"):
                continue
            value = self.value(expression, depth + 1)
            for name in path:
                value = self._select(value, name)
            if value not in found:
                found.append(value)
        return found[0] if len(found) == 1 else None

    def _read(self, binding, depth):
        key = id(binding)
        if key in self._read_values:
            return self._read_values[key]
        if key in self._reading:
            self._cut_short += 1
            return None
        cut_short = self._cut_short
        self._reading.add(key)
        value = self._agreed(binding.values, depth)
        if binding.members and not (value and "require" in value):
            value = value or {}
            assigned = {
                name: self._agreed([(expression, ()) for expression in expressions], depth)
                for name, expressions in binding.members.items()
            }
            value = {**value, "members": {**value.get("members", {}), **assigned}}
        self._reading.discard(key)
        if cut_short == self._cut_short:
            self._read_values[key] = value
        return value

    # -- results -------------------------------------------------------------------------

    def exports(self):
        return self._read(self._exports, 0)

    def require_target(self, callee):
        """``(specifier, members)`` when *callee* comes from a ``require()`` of a local file."""
        value = self.value(callee)
        target = value.get("require") if value else None
        return target if target and target[0].startswith(".") else None


def commonjs_facts(language, root, source_code, functions, classes):
    """Facts for a file that uses CommonJS, else None."""
    if "require" not in source_code and "exports" not in source_code:
        return None
    return CommonjsFacts(language, root, functions, classes)
