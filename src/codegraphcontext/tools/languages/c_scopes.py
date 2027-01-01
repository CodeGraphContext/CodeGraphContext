# src/codegraphcontext/tools/languages/c_scopes.py
"""What a C or C++ file declares, and where, for resolving its calls by type.

``collect_scopes`` records plain, picklable facts and resolves nothing:

* ``types``: every class, struct and union with a body, with its bases
* ``functions``: every function, defined or only declared, with its signature
* ``aliases``: ``typedef``, ``using`` in all its forms, and namespace aliases
* ``bindings``: every variable, with the span it is visible in and its type or value
* ``calls``: every call, with its caller, receiver and arguments as expressions
* ``macros``: every macro that calls something, or takes arguments
* ``blocks``: the blocks that a macro outside all functions stands in front of

A scope is the tuple of namespaces and classes a declaration is written in. Offsets are bytes
into the source. ``resolution/c_targets.py`` evaluates the facts.

There is no preprocessor here. ``parseable`` blanks what the grammar stumbles over: conditions
that cut through a statement, and macros that stand where C has no place for a word, such as
``class API_EXPORT Widget {``.
"""
import re
from bisect import bisect_right
from functools import lru_cache
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

from .conditionals import blank, blank_conditionals

TYPES = {"class_specifier": "Class", "struct_specifier": "Struct", "union_specifier": "Union"}
CALLS = frozenset({"call_expression", "new_expression", "compound_literal_expression"})
_NAMES = frozenset({
    "identifier", "field_identifier", "type_identifier", "qualified_identifier", "destructor_name", "operator_name",
    "operator_cast", "template_function", "template_method",
})
_PARAMETERS = frozenset({
    "parameter_declaration", "optional_parameter_declaration", "variadic_parameter_declaration",
})
_CASTS = frozenset({"static_cast", "dynamic_cast", "const_cast", "reinterpret_cast"})
_UNKNOWN = {"kind": "unknown"}
#: The nodes whose facts say which scope they are in.
_PLACED = frozenset({
    *TYPES, *CALLS, "function_definition", "declaration", "field_declaration", "type_definition", "alias_declaration",
    "using_declaration", "namespace_alias_definition", "field_initializer",
})
#: Nesting of one expression that is followed.
_MAX_DEPTH = 40

_WORD = rb"[A-Za-z_]\w*"
_ARGUMENTS = rb"(?:[ \t]*\((?:[^()\n]|\([^()\n]*\))*\))?"
_MACRO = rb"[A-Z][A-Z0-9_]{2,}"
_LONG_ARGUMENTS = rb"(?:\s*\((?:[^(){};]|\([^(){};]*\))*\))?"
_NO_KEYWORD = rb"(?!(?:return|else|case|throw|goto|new|delete|if|while|for|switch|do|co_\w+|using|typedef|namespace)\b)"
#: `class EXPORT Name final : Base {` — of two words in a row only the last can be the name.
_BEFORE_TYPE_NAME = re.compile(
    rb"\b(?:class|struct|union)\s+((?:" + _MACRO + _LONG_ARGUMENTS + rb"\s+)*(?!(?:final|class|struct|union)\b)" + _WORD + _LONG_ARGUMENTS + rb"(?:\s*\[\[[^\]]*\]\])?)\s+(?=(?!final\b|override\b)" + _WORD
    + rb"(?:::" + _WORD + rb")*(?:\s*<[^;{}()]*>)?\s*(?:final\s*)?(?::(?!:)[^;{}]*)?\{)")
#: `EXPORT int *name(` — a word in capitals in front of a complete declaration.
_BEFORE_DECLARATION = re.compile(
    rb"^[ \t]*(?:template\s*<[^;{}]{0,600}?>\s*)?(?:(?:static|inline|extern|constexpr|virtual|explicit|friend)\s+)*(" + _MACRO + _ARGUMENTS
    + rb")[ \t\r\n]+(?=(?:" + _MACRO + _ARGUMENTS + rb"\s+)?(?:(?:const|static|inline|extern|constexpr|virtual|unsigned|signed|struct|enum|typename|explicit)\s+)*(?!const\b|volatile\b)"
    + _WORD + rb"(?:::" + _WORD + rb")*(?:<[^;{}()\n]*>|<[^;{}]{0,300}?>(?:::" + _WORD + rb")+)?(?:\s+const\b)?(?:\s*[*&]+\s*|\s+)(?:" + _WORD + rb"::)*(?:\(?[~A-Za-z_]\w*\)?\s*\(|[A-Za-z_]\w*\s*(?:=[^=]|;|\[)|operator\s*[^\s\w]))",
    re.MULTILINE)
_LAYOUT = rb"(?:(?:const|static|inline|extern|constexpr|virtual|volatile|register|struct|enum|union)\s+)*"
_NO_TYPE = (rb"(?!(?:return|else|case|throw|goto|new|delete|if|while|for|switch|do|co_\w+|using|typedef|namespace|class|struct|union|enum"
            rb"|const|static|inline|extern|constexpr|virtual|volatile|register|explicit|friend|typename|template|operator|public|private"
            rb"|protected|default|sizeof|and|or|not|defined|requires|concept|mutable|thread_local|asm)\b)")
#: `local int name(` — no declaration starts with three words, unless the first is a macro.
_FIRST_OF_THREE = re.compile(
    rb"^[ \t]*(" + _NO_TYPE + rb"(?!(?:unsigned|signed|long|short|int|char|float|double|bool|void|auto)\b)" + _WORD + rb")[ \t]+(?=" + _LAYOUT
    + _NO_TYPE + _WORD + rb"(?:::" + _WORD + rb")*(?:<[^;{}()\n]*>)?(?:[ \t]*[*&]+[ \t]*|[ \t]+)" + _NO_TYPE + _WORD + rb"[ \t]*[(;=\[])", re.MULTILINE)
#: `int CALLBACK name(`, `Type FAR *name`, `bool CALLBACK operator==(`
_SECOND_OF_THREE = re.compile(
    rb"(?:^|[;{}(,])[ \t]*(?!(?:return|else|case|throw|goto|new|delete|do|co_\w+|using|namespace|operator|sizeof|public|private|protected)\b)"
    rb"(?:" + _WORD + rb"[ \t]+){0,4}(?!(?:struct|class|enum|union|const|static|extern|inline|typedef)\b)" + _WORD + rb"(?:::" + _WORD
    + rb")*(?:<[^;{}()\n]*>)?(?:(?:\s*[*&]+\s*|\s+)(" + _MACRO + rb")(?=\s+(?:" + _NO_TYPE + _WORD + rb"(?:::~?" + _WORD
    + rb")*\s*[(;=\[,)]|operator\b))|\s+(" + _MACRO + rb")(?=\s*\*+\s*(?:\)|(?:const\s+)?" + _WORD + rb")))", re.MULTILINE)
#: `z_const char *name` — no name stands in front of a type that is built in.
_BEFORE_BUILT_IN = re.compile(
    rb"(?<![\w:.>~#])(" + _NO_TYPE + rb"(?!(?:unsigned|signed|long|short|int|char|float|double|bool|void|auto|_Atomic|final|override|noexcept"
    rb"|try|constinit|consteval|restrict|complex|_Complex)\b)" + _WORD + rb")[ \t]+(?=(?:const[ \t]+)?(?:unsigned|signed|long|short|int|char|float|double"
    rb"|bool|void)\b(?!\s*\())")
#: `PUBLIC(const char *) name(` — the macro is handed the type.
_AROUND_TYPE = re.compile(
    rb"^[ \t]*(" + _MACRO + rb"[ \t]*\()(?:(?:const|unsigned|signed|struct|enum)\s+)*" + _WORD + rb"(?:::" + _WORD
    + rb")*[\s*&]*(\))(?=\s*" + _WORD + rb"\s*\([^;{}]*\)\s*[;{])", re.MULTILINE)
#: `void name(int x) NOEXCEPT;`
_AFTER_PARAMETERS = re.compile(
    rb"^[ \t]*(?:[\w:]+(?:<[^;{}()]*>)?[\s*&]+)*" + _NO_TYPE + rb"~?" + _WORD + rb"\([^;{}()]*\)\s*(?:const\s*)?(" + _MACRO
    + rb")(?=\s*(?:;|=\s*(?:0|default|delete)\s*;))", re.MULTILINE)
#: `INLINE Widget::Widget(` and `INLINE Widget::operator bool(`
_BEFORE_OUTSIDE = re.compile(
    rb"^[ \t]*(?:template\s*<[^;{}]{0,600}?>\s*)?(" + _MACRO + _ARGUMENTS + rb")\s+(?=(?:" + _WORD + rb"::)*(" + _WORD
    + rb")(?:<[^;{}()]*>)?::(?:~?\2\s*\(|operator\s+\w))", re.MULTILINE)
#: A word in capitals alone on a line outside all blocks, unless it is the type of what follows.
_ALONE_OUTSIDE = re.compile(
    rb"^[ \t]*(" + _MACRO + rb")[ \t]*\r?\n(?=(?:\s|//[^\n]*\n|/\*.*?\*/)*(?![\s/({;=\[,)*&:.<>+\-|?]|(?:" + _WORD + rb"::)*~?" + _WORD
    + rb"\s*\())", re.MULTILINE | re.DOTALL)
#: `void name() const NOEXCEPT {`
_BEFORE_BODY = re.compile(rb"\)\s*(?:const\s+)?(" + _MACRO + _ARGUMENTS + rb")(?=\s*(?:const\s*)?(?:->[^;{}()]*)?\{)")
#: `int name(int x) NOEXCEPT;` and `Type *name GUARDED_BY(lock);`
_AFTER_NAME = re.compile(
    rb"^[ \t]*" + _NO_KEYWORD + rb"(?:[\w:]+(?:<[^;{}()]*>)?[\s*&]+)+" + _NO_KEYWORD + rb"[~A-Za-z_]\w*(?:\([^;{}()]*\)\s*(?:const\s*)?|(?:\[[^\]]*\])?\s+)("
    + _MACRO + rb"\([^;{}()]*\))(?=\s*(?:=[^=]|;))", re.MULTILINE)
#: `BEGIN_NAMESPACE` alone on a line in front of a declaration.
_ALONE = re.compile(
    rb"^[ \t]*(" + _MACRO + _ARGUMENTS + rb")[ \t]*\r?\n(?=(?:\s|//[^\n]*\n|/\*.*?\*/)*(?:namespace|class|struct|template|using|enum|typedef"
    rb"|inline|static|extern|friend|public|private|protected|virtual|explicit|#[ \t]*(?:include|define))\b)", re.MULTILINE | re.DOTALL)
#: `INLINE Widget(int x) : x_(x) {` — only in front of the name of a class, as it could be a type otherwise.
_BEFORE_CONSTRUCTOR = re.compile(
    rb"^[ \t]*(?:template\s*<[^;{}]{0,600}?>\s*)?(?:(?:explicit|inline|constexpr)\s+)*(" + _MACRO + _ARGUMENTS + rb")\s+(?=(?:(?:"
    + _MACRO + _ARGUMENTS + rb"|explicit|inline|constexpr)\s+)*~?(" + _WORD + rb")\s*\()", re.MULTILINE)
_TYPE_NAME = re.compile(rb"\b(?:class|struct|union)\s+(?:" + _WORD + rb"\s+)?(" + _WORD + rb")\s*(?:<[^;{}()]*>\s*)?(?:final\s*)?[:{]")
#: `MACRO()` as the last line of a class
_LAST = re.compile(rb"^[ \t]*(" + _MACRO + rb"\(\))[ \t]*\r?\n(?=\s*\}\s*;)", re.MULTILINE)
#: `TRY {`
_BEFORE_BLOCK = re.compile(rb"[;{})]\s*(" + _MACRO + rb")\s*(?=\{)")
#: `EXPORT template <typename T> class …`
_BEFORE_TEMPLATE = re.compile(rb"^[ \t]*(" + _MACRO + rb")[ \t]+(?=template\s*<)", re.MULTILINE)
#: `template <typename T, ENABLE_IF(sizeof(T) > 4)>`
_LAST_PARAMETER = re.compile(
    rb"\btemplate\s*<[^;{}]{0,600}?(,\s*" + _MACRO + rb"(?:\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)))(?=\s*>\s*[\w:\[])")
#: `if UNLIKELY (x) {`
_AFTER_IF = re.compile(rb"\bif\s+(" + _MACRO + rb")\s*(?=\()")
#: `::std::string name(…) {` — the grammar takes the `::` for a part of what stands before it.
_ROOTED_TYPE = re.compile(rb"(?:[;{}>]|\*/|//[^\n]*)\s*\n[ \t]*(?:(?:static|inline|const|virtual|extern)\s+)*(::)(?=" + _WORD + rb"::)")
#: `Widget::Widget() = default;` outside the class
_DEFAULTED = re.compile(rb"^[ \t]*(?:" + _WORD + rb"(?:<[^;{}()]*>)?::)+~?" + _WORD + rb"\([^;{}()]*\)\s*(?:noexcept\s*)?(=\s*default\s*;)", re.MULTILINE)
#: `DECLARE_FOR(const char);`
_ABOUT_TYPES = re.compile(
    rb"^[ \t]*(" + _MACRO + rb"\([^;{}()]*\b(?:const|char|int|unsigned|signed|long|short|float|double|bool|void)\b[^;{}()]*\)[ \t]*;)", re.MULTILINE)
#: `MACRO(x)` alone on a line, without a semicolon.
_STATEMENT = re.compile(rb"^[ \t]*(" + _MACRO + rb"\([^;{}()]*\))[ \t]*\r?\n(?!\s*(?:[{:;.]|->))", re.MULTILINE)
_TWO_GROUPS = frozenset({_SECOND_OF_THREE, _AROUND_TYPE})
_OUTSIDE = frozenset({_ALONE_OUTSIDE, _STATEMENT, _ABOUT_TYPES})
_TOKENS = re.compile(
    rb"//[^\n]*|/\*.*?\*/|R\"([^()\\\s]{0,16})\(.*?\)\1\"|\"(?:\\.|[^\"\\\n])*\"|(?<![0-9a-fA-F])'(?:\\.|[^'\\\n])+'"
    rb"|^[ \t]*#[ \t]*(?P<directive>\w*)(?:[^\n\\/]|\\\r?\n|\\.|/(?!\*)|/\*.*?\*/)*"
    rb"|(?P<inline>\binline\s+)?\bnamespace\b(?P<namespace>\s*(?:\[\[[^\]]*\]\]\s*)?(?:" + _WORD + rb"(?:\s*::\s*(?:inline\s+)?" + _WORD
    + rb")*)?)\s*\{|^[ \t]*(?P<alone>" + _MACRO + rb")[ \t]*\r?$|[{}()\[\]]", re.DOTALL | re.MULTILINE)


@lru_cache(maxsize=2)
def without_conditionals(source: bytes) -> bytes:
    return blank_conditionals(source, _TOKENS)


def parseable(source: bytes) -> bytes:
    """*source* as the grammar can read it: no conditionals, and no macros that only decorate a declaration.

    What is taken out is blanked, so every offset stays what it was.
    """
    cleaned = without_conditionals(source)
    result = bytearray(cleaned)
    untouched = [m.span() for m in _TOKENS.finditer(cleaned) if m["directive"] is not None or m[0][:1] in b"/\"'R"]
    starts = [start for start, _ in untouched]
    blocks = _Braces(cleaned)
    # Some twice, for two macros in front of one declaration.
    for pattern in (_BEFORE_TEMPLATE, _LAST_PARAMETER, _BEFORE_BLOCK, _ALONE, _ALONE_OUTSIDE, _LAST, _STATEMENT, _ABOUT_TYPES, _BEFORE_TYPE_NAME, _BEFORE_CONSTRUCTOR, _BEFORE_CONSTRUCTOR,
                    _BEFORE_OUTSIDE, _AROUND_TYPE, _BEFORE_DECLARATION, _BEFORE_DECLARATION, _SECOND_OF_THREE,
                    _BEFORE_BUILT_IN, _BEFORE_DECLARATION, _FIRST_OF_THREE, _BEFORE_BODY,
                    _AFTER_NAME, _AFTER_PARAMETERS, _AFTER_IF, _ROOTED_TYPE):
        classes = set(_TYPE_NAME.findall(result)) if pattern is _BEFORE_CONSTRUCTOR else None
        for match in pattern.finditer(bytes(result)):
            spans = [match.span(1), match.span(2)] if pattern in _TWO_GROUPS else [match.span(1)]
            spans = [span for span in spans if span[0] >= 0]
            start = spans[0][0]
            index = bisect_right(starts, start) - 1
            if index >= 0 and start < untouched[index][1]:
                continue
            if classes is not None and match[2] not in classes or pattern in _OUTSIDE and blocks.in_block(start):
                continue
            for start, end in spans:
                result[start:end] = blank(cleaned[start:end])
    for match in _DEFAULTED.finditer(bytes(result)):
        start, end = match.span(1)
        result[start:end] = b"{" + blank(match[1][1:-1]) + b"}"
    return bytes(result)


class _Braces:
    """Where namespaces and blocks end, from the braces alone.

    One construct the grammar does not know can make it lose the namespace around it, or extend
    a class over the rest of the file. A word in capitals alone on a line may open or close a
    namespace. What the macro is may only be known from another file, so it is kept as `@WORD`.
    """

    def __init__(self, source: bytes):
        self.ends: Dict[int, int] = {}
        self._starts, self._scopes = [0], [((), False)]
        self._blocks: List[Tuple[int, int]] = []  # the outermost blocks that are no namespace
        opened: List[Tuple[int, Tuple[str, ...], bool]] = []  # (offset or -1 for a macro, names, is a plain block)
        blocks = 0

        def changed(offset: int) -> None:
            names = tuple(name for _, parts, _ in opened for name in parts if name)
            self._starts.append(offset)
            self._scopes.append((names, any("" in parts for _, parts, _ in opened)))

        for match in _TOKENS.finditer(source):
            text = match[0]
            if match["directive"] is not None:
                continue
            if text == b"{":
                opened.append((match.start(), (), True))
                blocks += 1
            elif text == b"}":
                index = next((i for i in range(len(opened) - 1, -1, -1) if opened[i][0] >= 0), None)
                if index is not None:
                    start, _, plain = opened[index]
                    self.ends.setdefault(start, match.end())
                    del opened[index:]
                    blocks -= plain
                    if plain and blocks == 0:
                        self._blocks.append((start, match.end()))
                    if not plain:
                        changed(match.end())
            elif match["namespace"] is not None:
                name = re.sub(rb"\[\[.*?\]\]|\binline\b|\s", b"", match["namespace"]).decode("utf-8", errors="replace")
                # The members of an inline namespace are named as if they were outside it.
                names = () if match["inline"] else tuple(name.split("::"))
                opened.append((match.end() - 1, names, False))
                changed(match.end())
            elif match["alone"] is not None and blocks == 0:
                opened.append((-1, ("@" + match["alone"].decode(),), False))
                changed(match.end())

    def in_block(self, offset: int) -> bool:
        """Whether *offset* is inside a function or a class."""
        index = bisect_right(self._blocks, (offset,)) - 1
        return index >= 0 and offset < self._blocks[index][1]

    def at(self, offset: int) -> Tuple[Tuple[str, ...], bool]:
        """(the namespaces around *offset*, whether one of them has no name)"""
        return self._scopes[bisect_right(self._starts, offset) - 1]


class _Context(NamedTuple):
    """Where a node is written."""
    scope: Tuple[str, ...] = ()
    nested: Tuple[str, ...] = ()  # the part of the scope that classes add
    internal: bool = False  # in an unnamed namespace
    around: Optional["_Context"] = None  # of the class or function this one is the inside of
    limit: int = 0  # where that class or function ends, when known
    owner: Optional[int] = None  # index of the enclosing type
    function: Optional[int] = None  # index of the enclosing function
    end: int = 0  # where the enclosing block ends
    template: Tuple[str, ...] = ()
    kinds: str = ""  # of the parameters of the innermost template: `t`ype, `v`alue or `p`ack
    linkage: bool = False  # the children of a template declaration share its parameters


def text_of(node: Any) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def call_id(node: Any) -> int:
    """Identify a call. `a.b().c()` starts where `a.b()` does, so its own name is the key."""
    name = callee_name(node)
    return (name if name is not None else node.child_by_field_name("arguments") or node).start_byte


def callee_name(node: Any) -> Optional[Any]:
    """The node naming what a call calls: `c` in `a.b::c<T>(…)`, `T` in `new ns::T(…)`."""
    if node.type == "call_expression":
        current = node.child_by_field_name("function")
    else:
        current = node.child_by_field_name("type")
    while current is not None:
        if current.type in {"identifier", "field_identifier", "type_identifier", "destructor_name", "operator_name"}:
            return current
        if current.type in {"qualified_identifier", "template_function", "template_method", "template_type",
                            "dependent_name"}:
            current = current.child_by_field_name("name") or (
                current.named_children[0] if current.named_children else None)
        elif current.type == "field_expression":
            current = current.child_by_field_name("field")
        elif current.type == "parenthesized_expression" and len(current.named_children) == 1:
            current = current.named_children[0]
            if current.type not in {"identifier", "qualified_identifier", "field_expression", "template_function"}:
                return None
        else:
            return None
    return None


def declared_name(declarator: Any) -> Tuple[Optional[Any], str, Optional[Any]]:
    """(name node, what follows the type, innermost function declarator) of `*name[3]` or `(*name)(int)`."""
    suffix, function = "", None
    current = declarator
    while current is not None and current.type not in _NAMES:
        if current.type in {"pointer_declarator", "abstract_pointer_declarator"}:
            suffix = "*" + suffix
        elif current.type in {"array_declarator", "abstract_array_declarator"}:
            suffix += "[]"
        elif current.type in {"function_declarator", "abstract_function_declarator"}:
            function = current
        following = current.child_by_field_name("declarator")
        if following is None:
            following = next((c for c in current.named_children if c.type in _NAMES or c.type.endswith("declarator")), None)
        if function is not None and current is not function and current.type == "pointer_declarator":
            suffix = "<function>"  # a pointer to a function
            function = None
        current = following
    return current, suffix, function


def function_name(definition: Any) -> Optional[Any]:
    """The node naming a function definition, whatever its return type wraps around it."""
    name, _, function = declared_name(definition.child_by_field_name("declarator"))
    return name if function is not None else None


def split_name(node: Any) -> Tuple[str, str]:
    """`ns::A<T>::f` -> ("ns::A", "f"), without template arguments."""
    parts: List[str] = []
    current = node
    while current is not None and current.type == "qualified_identifier":
        scope = current.child_by_field_name("scope")
        parts.append(_bare(scope) if scope is not None else "")
        current = current.child_by_field_name("name")
    return "::".join(parts), _bare(current)


def _bare(node: Any) -> str:
    """A name without template arguments; `operator <` keeps its symbol."""
    if node is None:
        return ""
    if node.type in {"template_type", "template_function", "template_method"}:
        return text_of(node.child_by_field_name("name"))
    if node.type == "operator_name":
        return re.sub(r"\s+(?!\w)|(?<=operator)\s+(?=\W)", "", text_of(node))
    if node.type == "operator_cast":
        return "operator " + text_of(node.child_by_field_name("type"))
    return re.sub(r"\s+", "", text_of(node))


def collect_scopes(root: Any, source: bytes) -> Dict[str, Any]:
    collector = _Collector(_Braces(without_conditionals(source)))
    collector.visit(root)
    return collector.facts


class _Collector:
    def __init__(self, braces: _Braces) -> None:
        self._braces = braces
        self.facts: Dict[str, Any] = {
            "types": [], "functions": [], "aliases": [], "bindings": [], "calls": {}, "macros": [], "blocks": []}

    def visit(self, root: Any) -> None:
        stack = [(root, _Context(end=root.end_byte))]
        while stack:
            node, context = stack.pop()
            inner = self._enter(node, context)
            stack.extend((child, inner) for child in reversed(node.named_children))

    def _macro_block(self, block: Any) -> None:
        """`TEST("name") { … }`: what the macro declares may be used in the block."""
        before = block.prev_named_sibling
        while before is not None and before.type == "comment":
            before = before.prev_named_sibling
        call = before.named_children[0] if before is not None and before.type == "expression_statement" and before.named_children else None
        if call is not None and call.type == "call_expression" and text_of(call.child_by_field_name("function")).isidentifier():
            self.facts["blocks"].append({"macro": text_of(call.child_by_field_name("function")), "start": block.start_byte,
                                         "end": block.end_byte})

    def _enter(self, node: Any, context: _Context) -> _Context:
        """Record *node* and return the context of its children."""
        kind = node.type
        while context.around is not None and node.start_byte >= context.limit:
            context = context.around
        if kind in _PLACED:
            names, unnamed = self._braces.at(node.start_byte)
            context = context._replace(scope=names + context.nested, internal=unnamed)
        if kind == "namespace_definition":
            return context._replace(end=node.end_byte)
        if kind == "template_declaration":
            return context._replace(
                template=context.template + tuple(_template_parameters(node)), kinds=_template_kinds(node), linkage=True)
        if kind in TYPES:
            return self._type(node, context)
        if kind == "function_definition":
            return self._function(node, context, node.child_by_field_name("declarator"), definition=True)
        if kind in {"declaration", "field_declaration"}:
            self._declaration(node, context)
        elif kind in {"type_definition", "alias_declaration", "using_declaration", "namespace_alias_definition"}:
            self.facts["aliases"].extend(_aliases(node, context))
        elif kind == "compound_statement" and context.function is None:
            self._macro_block(node)
        if kind == "lambda_expression":
            declarator = node.child_by_field_name("declarator")
            self._parameters(declarator, node.end_byte, node.start_byte)
            return context._replace(end=node.end_byte)
        elif kind in {"compound_statement", "if_statement", "for_statement", "while_statement", "switch_statement",
                      "case_statement", "catch_clause"}:
            if kind == "catch_clause":
                self._parameters(node, node.end_byte, node.start_byte)
            return context._replace(end=node.end_byte)
        elif kind == "enum_specifier":
            named = text_of(node.child_by_field_name("name"))
            listed = node.child_by_field_name("body")
            owner = context.owner if context.function is None else None
            for child in listed.named_children if listed is not None and named else ():
                if child.type == "enumerator":
                    self.facts["bindings"].append({
                        "name": text_of(child.child_by_field_name("name")), "type": named, "value": None,
                        "start": node.start_byte, "end": context.end, "owner": owner, "scope": context.scope})
        elif kind == "for_range_loop":
            self._bind(
                node.child_by_field_name("declarator"), node.child_by_field_name("type"), node.start_byte,
                node.end_byte, {"kind": "element", "of": _expression(node.child_by_field_name("right"))})
            return context._replace(end=node.end_byte)
        elif kind in {"preproc_function_def", "preproc_def"}:
            macro = _macro(node)
            if macro["calls"] or macro["opens"] or macro["closes"] or macro["params"] is not None or macro["type"]:
                self.facts["macros"].append(macro)
        elif kind == "field_initializer":
            self._base_initializer(node, context)
        if kind in CALLS:
            self._call(node, context, _expression(node, shallow=False), call_id(node))
        return context

    # -- declarations ------------------------------------------------------------------

    def _type(self, node: Any, context: _Context) -> _Context:
        name = node.child_by_field_name("name")
        if node.child_by_field_name("body") is None:
            return context
        label = text_of(name)
        line = (name or node).start_point[0] + 1
        if name is None:  # `typedef struct { … } Name;`
            parent = node.parent
            named = parent.child_by_field_name("declarator") if parent is not None and parent.type == "type_definition" else None
            if named is not None and named.type == "type_identifier":
                label, line = text_of(named), named.start_point[0] + 1
        if name is not None and name.type == "qualified_identifier":
            qualifier, label = split_name(name)
            outer = tuple(filter(None, qualifier.split("::")))
            context = context._replace(scope=context.scope + outer, nested=context.nested + outer)
        elif name is not None and name.type == "template_type":
            label = _bare(name)
        index = len(self.facts["types"])
        self.facts["types"].append({
            "name": label, "scope": context.scope, "line": line, "label": TYPES[node.type],
            "bases": _bases(node), "template": context.template if context.linkage else (),
            "specialized": text_of(name) if name is not None and "<" in text_of(name) else "",
            "start": node.start_byte, "end": node.end_byte, "outer": context.owner,
        })
        nested = context.nested + ((label,) if label else ())
        return self._inside(node, context)._replace(nested=nested, owner=index, function=None)

    def _inside(self, node: Any, context: _Context) -> _Context:
        """The context of the body of the class or function *node*."""
        body = node.child_by_field_name("body")
        end = self._braces.ends.get(body.start_byte, node.end_byte) if body is not None else node.end_byte
        return context._replace(around=context, limit=end, end=min(end, node.end_byte), linkage=False)

    def _function(self, node: Any, context: _Context, declarator: Any, definition: bool) -> _Context:
        name, suffix, function = declared_name(declarator)
        if name is None or function is None:
            return context._replace(end=node.end_byte, linkage=False)
        qualifier, bare = split_name(name)
        if definition and not qualifier and context.owner is not None and _is_friend(node):  # no member of the class
            context = context._replace(owner=None, nested=context.nested[:-1], scope=context.scope[:-1])
        words = {text_of(c) for c in node.children if c.type in {
            "storage_class_specifier", "virtual", "virtual_function_specifier", "virtual_specifier", "explicit_function_specifier"}}
        words |= {text_of(c) for c in function.children if c.type == "virtual_specifier"}
        returned = node.child_by_field_name("type")
        trailing = next((c for c in function.children if c.type == "trailing_return_type"), None)
        returns = text_of(trailing).lstrip("->").strip() if trailing is not None else (
            _written_type(node) + suffix if returned is not None else "")
        if name.type == "operator_cast":
            returns = text_of(name.child_by_field_name("type"))
        params, references, optional, varargs = _signature(function)
        body = node.child_by_field_name("body")
        index = len(self.facts["functions"])
        self.facts["functions"].append({
            "name": bare, "qualifier": qualifier, "scope": context.scope, "owner": context.owner,
            "line": name.start_point[0] + 1, "definition": definition and not _is_deleted(node),
            "params": params, "references": references, "optional": optional, "varargs": varargs, "returns": returns,
            "returns_reference": _reference(declarator) if trailing is None else re.search(r"&*$", returns)[0],
            "value": _returned_value(body) if returns.replace("const", "").strip(" &*") in {"auto", "decltype(auto)"} else None,
            "internal": context.internal or ("static" in words and context.owner is None and not qualifier),
            "const": any(c.type == "type_qualifier" and text_of(c) == "const" for c in function.children),
            "static": "static" in words, "virtual": bool(words & {"virtual", "override", "final"}),
            "template": context.template, "kinds": context.kinds if context.linkage else "",
            "start": node.start_byte, "end": node.end_byte,
            "specialized": _last_name(name).type == "template_function",
        })
        if definition:
            self._parameters(function, node.end_byte, node.start_byte)
            if function.parent.type == "function_declarator":  # `DEFINE(Widget, Draw)(Canvas &canvas) {`
                self._parameters(function.parent, node.end_byte, node.start_byte)
            return self._inside(node, context)._replace(
                function=index, nested=context.nested + tuple(filter(None, qualifier.split("::"))))
        return context

    def _declaration(self, node: Any, context: _Context) -> None:
        kind = node.child_by_field_name("type")
        default = node.child_by_field_name("default_value")
        for declarator in node.children_by_field_name("declarator"):
            value = default
            inner = declarator
            if declarator.type == "init_declarator":
                inner = declarator.child_by_field_name("declarator")
                value = declarator.child_by_field_name("value")
            name, suffix, function = declared_name(inner)
            if name is None:
                continue
            if function is not None and not suffix.endswith("<function>"):
                if context.function is None:
                    self._function(node, context, inner, definition=False)
                    continue
                # Inside a function, `Widget w(x);` is a variable, not a prototype.
                value = function.child_by_field_name("parameters")
            is_field = node.type == "field_declaration"
            owner = context.owner if is_field else None
            constructed = value is not None and value.type in {"argument_list", "initializer_list", "parameter_list"}
            self._bind(
                inner, kind, self.facts["types"][owner]["start"] if owner is not None else node.start_byte, context.end,
                _expression(value) if value is not None and not constructed else None, owner, context.scope)
            if constructed and not is_field and kind is not None and not suffix and "auto" not in text_of(kind):
                # `Widget w(1);` runs a constructor of Widget.
                self._call(node, context, {
                    "kind": "construct", "type": text_of(kind), "args": _arguments(value), "declared": True,
                }, name.start_byte)
        if node.type == "declaration" and node.child_by_field_name("value") is not None:  # `if (auto x = f())`
            self._bind(
                node.child_by_field_name("declarator"), kind, node.start_byte, context.end,
                _expression(node.child_by_field_name("value")))

    def _base_initializer(self, node: Any, context: _Context) -> None:
        """`: Base(x)` in front of a constructor's body."""
        name = node.named_children[0] if node.named_children else None
        arguments = node.named_children[-1] if len(node.named_children) > 1 else None
        if name is not None and arguments is not None:
            self._call(node, context, {
                "kind": "initialize", "type": text_of(name), "args": _arguments(arguments),
            }, name.start_byte)

    def _bind(self, declarator: Any, kind: Any, start: int, end: int, value: Optional[Dict[str, Any]] = None,
              owner: Optional[int] = None, scope: Tuple[str, ...] = ()) -> None:
        name, suffix, _ = declared_name(declarator)
        if name is None or name.type not in {"identifier", "field_identifier"}:
            return
        declared = _written_type(kind.parent) if kind is not None else ""
        if kind is not None and kind.type in TYPES and kind.child_by_field_name("body") is not None:
            inner = kind.child_by_field_name("name")  # `struct { int x; } name;`
            declared = text_of(inner) if inner is not None else f"<unnamed@{kind.start_byte}>"
        automatic = re.fullmatch(r"(?:const\s+|static\s+|constexpr\s+)*auto\b.*", declared, re.S) is not None
        self.facts["bindings"].append({
            "name": text_of(name), "type": "" if automatic or not declared else declared + suffix,
            "value": value, "start": start, "end": end, "owner": owner, "scope": scope,
        })

    def _parameters(self, declarator: Any, end: int, start: int) -> None:
        listed = declarator.child_by_field_name("parameters") if declarator is not None else None
        for parameter in listed.named_children if listed is not None else ():
            if parameter.type in _PARAMETERS:
                self._bind(
                    parameter.child_by_field_name("declarator"), parameter.child_by_field_name("type"), start, end)

    def _call(self, node: Any, context: _Context, expression: Dict[str, Any], key: int) -> None:
        self.facts["calls"][key] = {
            "expression": expression, "offset": node.start_byte, "scope": context.scope, "owner": context.owner,
            "function": context.function, "template": context.template,
        }


_NOT_CALLED = frozenset({
    "if", "while", "for", "switch", "return", "sizeof", "defined", "alignof", "decltype", "catch", "typeof", "__typeof__",
    "__attribute__", "static_assert", "_Static_assert", "noexcept", "throw", "operator", *_CASTS,
})
_MACRO_CALL = re.compile(
    r"(?:(?:\(\s*(?P<bracketed>[A-Za-z_]\w*)\s*\)|(?P<plain>(?<![\w.>])[A-Za-z_]\w*)|\))\s*(?P<member>\.|->)\s*)?(?P<name>(?:::)?[A-Za-z_]\w*(?:\s*::\s*[A-Za-z_]\w*)*)\s*(?P<generic><[\w\s:,*&]*>)?\s*\)?\s*\(")


_BUILT_IN_TYPE = r"\s*(?:const\s+)?(?:(?:unsigned|signed|long|short|int|char|float|double|bool|void|wchar_t|size_t)\b[\s*]*)+"


def _macro(node: Any) -> Dict[str, Any]:
    """A macro and what its body calls. `#define NEW_NAME old_name` counts as a call of any arguments."""
    listed = node.child_by_field_name("parameters")
    body = re.sub(r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])+'|\\\r?\n", lambda m: '""' if m[0][0] == '"' else " ",
                  text_of(node.child_by_field_name("value")), flags=re.S)
    calls = []
    if listed is None and re.fullmatch(r"\s*[A-Za-z_]\w*\s*", body):
        calls.append({"name": body.strip(), "qualifier": "", "count": None, "member": "", "receiver": None})
    for match in _MACRO_CALL.finditer(body):
        qualifier, _, name = re.sub(r"\s+", "", match["name"]).rpartition("::")
        if name not in _NOT_CALLED:
            calls.append({"name": name, "qualifier": qualifier, "member": match["member"] or "",
                          "receiver": match["bracketed"] or match["plain"],
                          "count": _count_arguments(body, match.end())})
    whole = re.fullmatch(r"\s*(?:L\s*##\s*)?([A-Za-z_]\w*)\s*(?:\(([^()]*)\)\s*)?", body)
    opens = [
        "" if match[1] else re.sub(r"\s", "", match[2])
        for match in re.finditer(r"(\binline\s+)?\bnamespace\s+(\w+(?:\s*::\s*\w+)*)\s*\{", body)]
    if not opens and listed is None and re.fullmatch(r"(?:[\w\s\"]*\{)+\s*", body):  # `export {`
        opens = [""] * body.count("{")
    return {"name": text_of(node.child_by_field_name("name")), "calls": calls, "opens": opens,
            "closes": body.count("}") if re.fullmatch(r"[\s};]*", body) else 0,
            # `#define FIXTURE(name) struct name { Widget widget; }; …`
            "declares": {} if listed is None else {
                match[2]: match[1] for match in re.finditer(r"[;{]\s*([A-Za-z_][\w:]*(?:<[^;{}()]*>)?[\s*&]+)([A-Za-z_]\w*)\s*(?=;)", body)
                if match[1].strip() not in _NOT_CALLED},
            # `#define CHAR wchar_t`; `#define TEXT(t) L ## t` stands for what it is given
            "type": body.strip() if re.fullmatch(_BUILT_IN_TYPE, body) else "",
            "stands_for": whole and (whole[1], None if whole[2] is None else [a.strip() for a in whole[2].split(",")]),
            # Macros it only names, to be called once one of them is picked: `PICK(__VA_ARGS__, F_2, F_1)(__VA_ARGS__)`
            "mentions": sorted(set(re.findall(r"\b[A-Z][A-Z0-9_]*\b(?!\s*\()", body))) if "__VA_ARGS__" in body else [],
            "params": None if listed is None else [text_of(c) for c in listed.named_children if c.type == "identifier"]}


def _count_arguments(text: str, start: int) -> Optional[int]:
    """How many arguments the call has whose bracket opens before *start*."""
    depth, commas, empty = 0, 0, True
    for char in text[start:]:
        if char == ")" and depth == 0:
            return 0 if empty else commas + 1
        depth += (char in "([{") - (char in ")]}")
        commas += char == "," and depth == 0
        empty = empty and char.isspace()
    return None


def _last_name(node: Any) -> Any:
    while node.type == "qualified_identifier" and node.child_by_field_name("name") is not None:
        node = node.child_by_field_name("name")
    return node


def _written_type(declaration: Any) -> str:
    """The type a declaration names, with the `const` that the grammar keeps apart from it."""
    written = text_of(declaration.child_by_field_name("type"))
    constant = any(c.type == "type_qualifier" and text_of(c) == "const" for c in declaration.children)
    return f"const {written}" if constant else written


def _is_friend(definition: Any) -> bool:
    return definition.parent.type == "friend_declaration" or any(
        c.type == "friend" or c.type == "storage_class_specifier" and text_of(c) == "friend" for c in definition.children) or (
        re.match(r"(?:\w+\s+)*friend\b", text_of(definition)[:120]) is not None)


def _is_deleted(node: Any) -> bool:
    return any(child.type in {"delete_method_clause", "pure_virtual_clause"} for child in node.children)


def _template_parameters(node: Any) -> Iterator[str]:
    listed = node.child_by_field_name("parameters")
    for parameter in listed.named_children if listed is not None else ():
        if "type_parameter" in parameter.type:
            name = parameter.child_by_field_name("name") or next(
                (c for c in reversed(parameter.named_children) if c.type == "type_identifier"), None)
            if name is not None:
                yield text_of(name)


def _template_kinds(node: Any) -> str:
    listed = node.child_by_field_name("parameters")
    return "".join(
        "p" if "variadic" in parameter.type else "t" if "type_parameter" in parameter.type else "v"
        for parameter in (listed.named_children if listed is not None else ()) if parameter.type != "comment")


def _bases(node: Any) -> List[str]:
    clause = next((c for c in node.children if c.type == "base_class_clause"), None)
    return [
        text_of(child) for child in (clause.named_children if clause is not None else ())
        if child.type in {"type_identifier", "qualified_identifier", "template_type"}
    ]


def _signature(function: Any) -> Tuple[List[str], List[str], int, bool]:
    """(parameter types, `&` or `&&` of each, how many have a default, whether any number may follow)"""
    params: List[str] = []
    references: List[str] = []
    optional, varargs = 0, False
    listed = function.child_by_field_name("parameters")
    for child in listed.children if listed is not None else ():
        if child.type in {"variadic_parameter", "..."}:
            varargs = True
        elif child.type in _PARAMETERS:
            declarator = child.child_by_field_name("declarator")
            _, suffix, _ = declared_name(declarator)
            params.append(_written_type(child) + suffix)
            references.append(_reference(declarator))
            optional += child.type == "optional_parameter_declaration"
            if child.type == "variadic_parameter_declaration":
                varargs = True
                params.pop()
                references.pop()
    if params == ["void"]:
        return [], [], optional, varargs
    return params, references, optional, varargs


def _reference(declarator: Any) -> str:
    return "" if declarator is None or "reference_declarator" not in declarator.type else declarator.children[0].type


def _returned_value(body: Any) -> Optional[Dict[str, Any]]:
    """What the first `return` of a function with a deduced type gives."""
    stack = [body] if body is not None else []
    while stack:
        node = stack.pop()
        if node.type == "return_statement":
            return _expression(node.named_children[0]) if node.named_children else None
        if node.type != "lambda_expression":
            stack.extend(reversed(node.named_children))
    return None


def _aliases(node: Any, context: _Context) -> Iterator[Dict[str, Any]]:
    base = {"scope": context.scope, "start": node.start_byte, "end": context.end, "owner": context.owner,
            "function": context.function, "template": context.template if context.linkage else ()}
    if node.type == "alias_declaration":
        yield {**base, "kind": "type", "name": text_of(node.child_by_field_name("name")),
               "target": text_of(node.child_by_field_name("type"))}
    elif node.type == "namespace_alias_definition":
        names = node.named_children
        if len(names) == 2:
            yield {**base, "kind": "namespace_alias", "name": text_of(names[0]), "target": text_of(names[1])}
    elif node.type == "using_declaration":
        target = text_of(node.named_children[-1]) if node.named_children else ""
        if any(child.type == "namespace" for child in node.children):
            yield {**base, "kind": "namespace", "name": "", "target": target}
        elif target:
            yield {**base, "kind": "name", "name": target.rpartition("::")[2], "target": target}
    else:
        kind = node.child_by_field_name("type")
        target = text_of(kind)
        if kind is not None and kind.type in TYPES and kind.child_by_field_name("body") is not None:
            target = text_of(kind.child_by_field_name("name"))
        for declarator in node.children_by_field_name("declarator"):
            name, suffix, function = declared_name(declarator)
            if name is not None and (target or suffix):
                yield {**base, "kind": "type", "name": text_of(name),
                       "target": "<function>" if function is not None or "<function>" in suffix else target + suffix}


def _arguments(node: Any) -> List[Dict[str, Any]]:
    if node is not None and node.type == "parameter_list":  # of `Widget w(x);`, read as a prototype
        return [{"kind": "name", "name": text_of(child)} for child in node.named_children if child.type != "comment"]
    return [_expression(child, 1) for child in (node.named_children if node is not None else ()) if child.type != "comment"]


def _expression(node: Any, depth: int = 0, shallow: bool = True) -> Dict[str, Any]:
    """An expression as nested dicts. A nested call only refers to its own entry in ``calls``."""
    if node is None or depth > _MAX_DEPTH:
        return dict(_UNKNOWN)
    kind = node.type

    def child(name: str) -> Dict[str, Any]:
        return _expression(node.child_by_field_name(name), depth + 1)

    if kind in CALLS:
        return {"kind": "call", "key": call_id(node)} if shallow else _call_expression(node, depth)
    if kind in {"identifier", "this"}:
        return {"kind": "name", "name": text_of(node)}
    if kind in {"qualified_identifier", "template_function"}:
        return {"kind": "scoped", "name": text_of(node)}
    if kind == "field_expression":
        return {"kind": "field", "of": child("argument"), "name": _bare(node.child_by_field_name("field")),
                "arrow": any(c.type == "->" for c in node.children)}
    if kind == "subscript_expression":
        return {"kind": "subscript", "of": child("argument")}
    if kind == "pointer_expression":
        return {"kind": "address" if text_of(node).startswith("&") else "dereference", "of": child("argument")}
    if kind == "parenthesized_expression":
        return _expression(node.named_children[0], depth + 1) if node.named_children else dict(_UNKNOWN)
    if kind == "cast_expression":
        return {"kind": "typed", "type": _described(node.child_by_field_name("type"))}
    if kind == "conditional_expression":
        return {"kind": "either", "options": [child("consequence"), child("alternative")]}
    if kind == "assignment_expression":
        return child("left")
    if kind == "update_expression":
        return child("argument")
    if kind == "binary_expression":
        operator = text_of(node.child_by_field_name("operator"))
        if operator in {"==", "!=", "<", ">", "<=", ">=", "&&", "||"}:
            return {"kind": "typed", "type": "bool"}
        return {"kind": "arithmetic", "operands": [child("left"), child("right")]}
    if kind == "unary_expression":
        return {"kind": "typed", "type": "bool"} if text_of(node).startswith("!") else child("argument")
    if kind == "lambda_expression":
        return {"kind": "function"}
    if kind in {"sizeof_expression", "alignof_expression"}:
        return {"kind": "typed", "type": "size_t"}
    literal = _literal_type(kind, text_of(node) if kind in {"number_literal", "char_literal", "string_literal"} else "")
    return {"kind": "typed", "type": literal} if literal else dict(_UNKNOWN)


def _call_expression(node: Any, depth: int) -> Dict[str, Any]:
    arguments = _arguments(node.child_by_field_name("arguments"))
    if node.type != "call_expression":
        return {"kind": "new" if node.type == "new_expression" else "construct",
                "type": text_of(node.child_by_field_name("type")),
                "args": arguments or _arguments(node.child_by_field_name("value"))}
    function = node.child_by_field_name("function")
    while function is not None and function.type == "parenthesized_expression" and len(function.named_children) == 1:
        function = function.named_children[0]
    if function is None:
        return {"kind": "unknown", "args": arguments}
    if function.type == "template_function" and text_of(function.child_by_field_name("name")) in _CASTS:
        listed = function.child_by_field_name("arguments")
        return {"kind": "cast", "type": _described(listed.named_children[0]) if listed and listed.named_children else "",
                "args": arguments}
    if function.type == "field_expression":
        field = function.child_by_field_name("field")
        qualifier, name = "", _bare(field)
        if field is not None and field.type in {"qualified_identifier", "dependent_name"}:
            qualifier, name = split_name(field if field.type == "qualified_identifier" else field.named_children[0])
        return {"kind": "invoke", "name": name, "qualifier": qualifier, "args": arguments,
                "template": _template_arguments(field), "arrow": any(c.type == "->" for c in function.children),
                "receiver": _expression(function.child_by_field_name("argument"), depth + 1)}
    if function.type in {"identifier", "qualified_identifier", "template_function", "operator_name"}:
        qualifier, name = split_name(function)
        return {"kind": "invoke", "name": name, "qualifier": qualifier, "args": arguments, "receiver": None,
                "rooted": text_of(function).startswith("::"), "written": text_of(function),
                "template": _template_arguments(_last_name(function))}
    if function.type == "primitive_type":
        return {"kind": "cast", "type": text_of(function), "args": arguments}
    return {"kind": "apply", "of": _expression(function, depth + 1), "args": arguments}


def _template_arguments(node: Any) -> List[str]:
    listed = node.child_by_field_name("arguments") if node is not None and node.type.startswith("template_") else None
    return [_described(child) for child in listed.named_children] if listed is not None else []


def _described(node: Any) -> str:
    """A type descriptor, `const Foo *`, as its text without line breaks."""
    return re.sub(r"\s+", " ", text_of(node))


def _literal_type(kind: str, text: str) -> Optional[str]:
    if kind in {"true", "false"}:
        return "bool"
    if kind in {"null", "nullptr"}:
        return "<null>"
    if kind in {"string_literal", "raw_string_literal", "concatenated_string"}:
        return "wchar_t*" if text[:1] == "L" else "char*"
    if kind == "char_literal":
        return "wchar_t" if text[:1] == "L" else "char"
    if kind == "number_literal":
        lowered = text.lower()
        if not lowered.startswith("0x") and re.search(r"[.e]", lowered):
            return "float" if lowered.endswith("f") else "double"
        suffix = re.search(r"[ul]*$", lowered).group(0)
        return ("unsigned " if "u" in suffix else "") + ("long" if "l" in suffix else "int")
    return None
