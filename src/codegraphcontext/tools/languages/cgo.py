# src/codegraphcontext/tools/languages/cgo.py
"""The C side of a Go file: the code in the comment above `import "C"`, and the functions it exports to C."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager

from .c import CTreeSitterParser

_DIRECTIVE = re.compile(rb"^[ \t]*#[ \t]*cgo\b[^\n]*", re.MULTILINE)
_INCLUDE = re.compile(rb"""^[ \t]*#[ \t]*include[ \t]*[<"]([^>"\n]+)[>"]""", re.MULTILINE)


def _comments_above(node) -> list:
    """The comments that end on the line before *node*, without a blank line between them."""
    found: list = []
    above = node.prev_named_sibling
    while above is not None and above.type == "comment" and above.end_point[0] + 1 == node.start_point[0]:
        before = above.prev_named_sibling
        if before is not None and before.end_point[0] == above.start_point[0]:
            break  # a remark at the end of a line of code
        found.insert(0, above)
        node, above = above, before
    return found


def _imports_of_c(root_node, source: bytes) -> List[list]:
    """The comments above each `import "C"`."""
    found = []
    for declaration in root_node.named_children:
        if declaration.type != "import_declaration":
            continue
        listed = [child for child in declaration.named_children if child.type == "import_spec_list"]
        specs = [child for child in (listed or [declaration])[0].named_children if child.type == "import_spec"]
        for spec in specs:
            path = spec.child_by_field_name("path")
            if path is None or source[path.start_byte : path.end_byte] != b'"C"':
                continue
            own = _comments_above(spec) if listed else []
            found.append(own or (_comments_above(declaration) if len(specs) == 1 else []))
    return found


def cgo_facts(root_node, source: bytes) -> Tuple[Optional[Dict[str, Any]], bytes]:
    """(what `resolution/cgo.py` needs, the C code at the offsets it has in *source*), or (None, b"") without cgo."""
    imports = _imports_of_c(root_node, source) if b'"C"' in source else []
    if not imports:
        return None, b""
    code = bytearray(re.sub(rb"[^\n]", b" ", source))
    for comment in (comment for comments in imports for comment in comments):
        start, end = comment.start_byte, comment.end_byte
        code[start + 2 : end] = source[start + 2 : end]
        if source.startswith(b"/*", start):
            code[end - 2 : end] = b"  "
    exports = {}
    for node in root_node.named_children:
        if node.type not in ("function_declaration", "method_declaration"):
            continue
        for comment in _comments_above(node):
            words = source[comment.start_byte : comment.end_byte].decode("utf-8", "replace").split()
            if len(words) > 1 and words[0] == "//export":
                name = node.child_by_field_name("name")
                go_name = source[name.start_byte : name.end_byte].decode("utf-8", "replace")
                exports[words[1]] = (go_name, node.start_point[0] + 1)
    facts = {
        "includes": [name.decode("utf-8", "replace") for name in _INCLUDE.findall(code)],
        "directives": [line.decode("utf-8", "replace").strip() for line in _DIRECTIVE.findall(code)],
        "exports": exports,
        # the lines of the comments that are C code
        "comments": [[c.start_point[0], c.end_point[0]] for comments in imports for c in comments],
    }
    return facts, bytes(_DIRECTIVE.sub(lambda line: b" " * len(line[0]), code)).rstrip()


def parse_c_code(code: bytes, index_source: bool) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The functions *code* defines, and the calls they make."""
    manager = get_tree_sitter_manager()
    parser = CTreeSitterParser(
        SimpleNamespace(language=manager.get_language_safe("c"), parser=manager.create_parser("c"))
    )
    parser.index_source = index_source
    root_node = parser.parser.parse(code).root_node
    return parser._find_functions(root_node), parser._find_calls(root_node)
