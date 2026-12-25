# src/codegraphcontext/tools/indexing/resolution/js_markup.py
"""The code in the markup of a component: `@click="save()"` and `{{ name }}` of Vue, `{save()}` of Svelte.

A name in it means what the markup around declares, `v-for="save in actions"` or `{#each actions as save}`, or else what
the script declares at its top level.
"""

from __future__ import annotations

import re
from typing import Any, FrozenSet, List, NamedTuple, Optional

from ....utils.tree_sitter_manager import get_tree_sitter_manager

_NAME = re.compile(rb"[^\W\d][\w$]*|\$[\w$]*")
_V_FOR = re.compile(rb"\s*(.*?)\s+(?:in|of)\s", re.DOTALL)
_SLOT = re.compile(rb"#|v-slot\b|slot-scope\b")
_LET = re.compile(rb"\slet:([\w$]+)(?:=\{([^}]*)\})?")
# the statements of Svelte with names for what is inside: the first child has them
_WITH_NAMES = ("each_statement", "await_statement", "then_statement", "catch_statement", "snippet_statement")
_SCRIPT_SETUP = re.compile(rb"<script\b[^>]*\ssetup\b[^>]*>")


class MarkupCode(NamedTuple):
    root: Any  # the tree of the code, with its places in the file
    hidden: FrozenSet[str]  # the names that the markup around it declares


def shows_script(lang: str, source: bytes) -> bool:
    """Whether the markup sees the names of the script. That of Vue does with `<script setup>` only, otherwise it sees
    what the component object has."""
    return lang == "svelte" or lang == "vue" and _SCRIPT_SETUP.search(source) is not None


def code_in_markup(lang: str, source: bytes) -> List[MarkupCode]:
    manager = get_tree_sitter_manager()
    if lang not in ("vue", "svelte"):
        return []
    parser, found = manager.create_parser("typescript"), []
    queue = [manager.create_parser(lang).parse(source).root_node]
    while queue:
        node = queue.pop()
        if node.type in ("script_element", "style_element") or _is_shown_as_it_is(node):
            continue
        code = _code(node)
        if code is None:
            queue.extend(node.children)
            continue
        (row, column), text = code.start_point, code.text
        if text.lstrip().startswith(b"{") and column:  # an object, `:style="{ color: pick() }"`, and no block
            column, text = column - 1, b"(" + text + b")"
        root = parser.parse(b"\n" * row + b" " * column + text).root_node
        found.append(MarkupCode(root, _declared_around(node)))
    return found


def _code(node) -> Optional[Any]:
    """The part of *node* that is code, None if it has none itself."""
    if node.type == "interpolation":
        return next((child for child in node.children if child.type == "raw_text"), None)
    if node.type == "directive_attribute":
        value = next((child for child in node.children if child.type == "quoted_attribute_value"), None)
        inner = [child for child in value.children if child.type == "attribute_value"] if value else []
        return inner[0] if inner and not _SLOT.match(node.text) else None
    if node.type in ("raw_text_expr", "raw_text_each"):
        before = node.prev_sibling
        opens = node.parent.type in ("then_expr", "catch_expr", "snippet_start_expr")
        return None if opens or before is not None and before.type in ("as", "then") else node
    return None


def _is_shown_as_it_is(node) -> bool:
    """Whether an element has `v-pre`: Vue does not run what is in it."""
    tag = node.named_children[0] if node.type == "element" and node.named_children else None
    return tag is not None and re.search(rb"\sv-pre[\s>/]", tag.text) is not None


def _declared_around(node) -> FrozenSet[str]:
    """The names that the markup declares for the code of *node*. It may be more: a default value in a pattern counts."""
    found: set = set()
    child, node = node, node.parent
    while node is not None:
        if node.type in _WITH_NAMES and not _is_other_branch(child):
            opening = node.children[0] if node.children else None
            parts = opening.children if opening else ()
            names = node.type in ("then_statement", "catch_statement", "snippet_statement")
            for part in parts:
                names = names or part.type in ("as", "then") or part.type == "special_block_keyword" and part.text == b"then"
                if names and part.type.startswith("raw_text"):
                    found.update(_NAME.findall(part.text))
        for const in (c for c in node.children if c.type == "const_expr"):  # `{@const total = sum(items)}`
            found.update(_NAME.findall(const.text.partition(b"=")[0].partition(b"const")[2]))
        tag = node.named_children[0] if node.type in ("element", "template_element") and node.named_children else None
        for attribute in tag.children if tag is not None else ():
            value = attribute.text.partition(b"=")[2].strip(b"\"'")
            if attribute.text.startswith(b"v-for"):
                pattern = _V_FOR.match(value)
                found.update(_NAME.findall(pattern[1]) if pattern else ())
            elif _SLOT.match(attribute.text):
                found.update(_NAME.findall(value))
            elif name := _LET.match(b" " + attribute.text):
                found.update(_NAME.findall(name[2] or name[1]))
        child, node = node, node.parent
    return frozenset(name.decode("utf-8", "ignore") for name in found)


def _is_other_branch(node) -> bool:
    """`{:else}` of a loop does not have its variable, nor `{:catch}` the value."""
    return node.type in ("else_each_statement", "else_statement", "catch_statement")
