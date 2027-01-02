# src/codegraphcontext/tools/languages/rust.py
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import re
from codegraphcontext.utils.debug_log import debug_log, info_logger, error_logger, warning_logger, debug_logger
from codegraphcontext.utils.tree_sitter_manager import execute_query

RUST_QUERIES = {
    "functions": """
        (function_item
            name: (identifier) @name
            parameters: (parameters) @params
        ) @function_node
    """,
    "classes": """
        [
            (struct_item name: (type_identifier) @name)
            (enum_item name: (type_identifier) @name)
            (trait_item name: (type_identifier) @name)
        ] @type_node
    """,
    "imports": """
        (use_declaration) @import
    """,
    "calls": """
        (call_expression
            function: [
                (identifier) @name
                (field_expression field: (field_identifier) @name)
                (scoped_identifier name: (identifier) @name)
            ]
        )
        (call_expression function: (generic_function function: [
            (identifier) @name
            (field_expression field: (field_identifier) @name)
            (scoped_identifier name: (identifier) @name)
        ]))
    """,
    "macro_arguments": """
        (macro_invocation (token_tree) @arguments)
    """,
}

#: Tokens a path or a receiver in macro arguments can consist of.
_PATH_TOKENS = ("identifier", "self", "super", "crate", "primitive_type", "metavariable")

class RustTreeSitterParser:
    """A Rust-specific parser using tree-sitter."""

    def __init__(self, generic_parser_wrapper: Any):
        self.generic_parser_wrapper = generic_parser_wrapper
        self.language_name = "rust"
        self.language = generic_parser_wrapper.language
        self.parser = generic_parser_wrapper.parser

    def _get_node_text(self, node: Any) -> str:
        return node.text.decode("utf-8")

    def parse(self, path: Path, is_dependency: bool = False, index_source: bool = False) -> Dict[str, Any]:
        """Parses a Rust file and returns its structure."""
        self.index_source = index_source
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            source_code = f.read()

        tree = self.parser.parse(bytes(source_code, "utf8"))
        root_node = tree.root_node

        functions = self._find_functions(root_node)
        structs, enums, traits = self._find_types(root_node)
        imports = self._find_imports(root_node)
        function_calls = self._find_calls(root_node)

        return {
            "path": str(path),
            "functions": functions,
            "structs": structs,
            "enums": enums,
            "traits": traits,
            "variables": [],
            "imports": imports,
            "function_calls": function_calls,
            "is_dependency": is_dependency,
            "lang": self.language_name,
        }

    def _get_parent_context(self, node: Any, types: Tuple[str, ...] = ("function_item", "struct_item", "enum_item", "trait_item", "impl_item")) -> Tuple[Optional[str], Optional[str], Optional[int]]:
        curr = node.parent
        while curr:
            if curr.type in types:
                name_node = curr.child_by_field_name("name")
                if not name_node and curr.type == "impl_item":
                    # For impl blocks, use the type name
                    # impl Trait for Type { ... } -> we want Type
                    # impl Type { ... } -> we want Type
                    # Let's find the last type_identifier before the block
                    for child in reversed(curr.children):
                        if child.type == "type_identifier":
                            name_node = child
                            break
                
                return (
                    self._get_node_text(name_node) if name_node else None,
                    curr.type,
                    curr.start_point[0] + 1,
                )
            curr = curr.parent
        return None, None, None

    def _parse_function_args(self, params_node: Any) -> list[Dict[str, Any]]:
        """Helper to parse function arguments from a (parameters) node."""
        args = []
        for param in params_node.named_children:
            arg_info: Dict[str, Any] = {"name": "", "type": None}
            if param.type == "parameter":
                pattern_node = param.child_by_field_name("pattern")
                type_node = param.child_by_field_name("type")
                if pattern_node:
                    arg_info["name"] = self._get_node_text(pattern_node)
                if type_node:
                    arg_info["type"] = self._get_node_text(type_node)
                args.append(arg_info)
            elif param.type == "self_parameter":
                arg_info["name"] = self._get_node_text(param)
                arg_info["type"] = "self"
                args.append(arg_info)
        return args

    def _module_path_for_node(self, node: Any) -> Optional[str]:
        parts: list[str] = []
        curr = node
        while curr:
            if curr.type == "mod_item":
                name_node = curr.child_by_field_name("name")
                if name_node:
                    parts.append(self._get_node_text(name_node))
            curr = curr.parent
        return "::".join(reversed(parts)) if parts else None

    def _find_functions(self, root_node: Any) -> list[Dict[str, Any]]:
        functions = []
        query_str = "[(function_item) (function_signature_item)] @f"
        seen_ids: set[int] = set()
        owner_declarations = {}
        for declaration, capture in execute_query(self.language, RUST_QUERIES['classes'], root_node):
            if capture != 'type_node':
                continue
            name_node = declaration.child_by_field_name('name')
            if name_node is not None:
                key = (self._module_path_for_node(declaration), self._get_node_text(name_node))
                owner_declarations.setdefault(key, []).append(declaration.start_point[0] + 1)


        for func_node, cap in execute_query(self.language, query_str, root_node):
            if func_node.id in seen_ids:
                continue
            ancestor = func_node.parent
            while ancestor is not None and ancestor.type != 'foreign_mod_item':
                ancestor = ancestor.parent
            if ancestor is not None:
                continue  # The extern pass preserves is_extern metadata.
            seen_ids.add(func_node.id)

            name_node = func_node.child_by_field_name("name")
            params_node = func_node.child_by_field_name("parameters")

            if name_node:
                name = self._get_node_text(name_node)
                # Convert args to a list of strings for Neo4j property compatibility
                raw_args = self._parse_function_args(params_node) if params_node else []
                params = []
                for arg in raw_args:
                    arg_str = arg["name"]
                    if arg["type"]:
                        arg_str += f": {arg['type']}"
                    params.append(arg_str)

                module_context = self._module_path_for_node(func_node)

                # impl methods carried only module_context, so Point::new was
                # never linked to Point and impl methods showed up as orphan
                # functions (#1538). The impl_item's `type` field is the
                # implementing type for both inherent (`impl Point`) and
                # trait (`impl Draw for Point`) blocks.
                class_context = None
                class_context_line = None
                curr = func_node.parent
                while curr:
                    if curr.type in ("impl_item", "trait_item"):
                        type_node = curr.child_by_field_name("type" if curr.type == "impl_item" else "name")
                        while type_node is not None and type_node.type == "generic_type":
                            type_node = type_node.child_by_field_name("type")
                        if type_node is not None:
                            class_context = self._get_node_text(type_node)
                            # An impl's line is not the type declaration's line.
                            candidates = owner_declarations.get((module_context, class_context), [])
                            if len(candidates) == 1:
                                class_context_line = candidates[0]
                        break
                    curr = curr.parent

                func_data = {
                    "name": name,
                    "line_number": name_node.start_point[0] + 1,
                    "end_line": func_node.end_point[0] + 1,
                    "params": params,
                    "args": params,
                    "module_context": module_context,
                    "class_context": class_context,
                    "class_context_line": class_context_line,
                    "is_extern": False,
                    "lang": self.language_name,
                    "is_dependency": False,
                }

                if self.index_source:
                    func_data["source"] = self._get_node_text(func_node)
                
                functions.append(func_data)

        for node, _ in execute_query(self.language, "(foreign_mod_item) @fm", root_node):
            extern_nodes: list[Any] = []

            def collect_extern_functions(item_node: Any) -> None:
                if item_node.type in ("function_item", "function_signature_item"):
                    extern_nodes.append(item_node)
                    return
                for child in item_node.children:
                    collect_extern_functions(child)

            collect_extern_functions(node)
            for child in extern_nodes:
                if child.id in seen_ids:
                    continue
                seen_ids.add(child.id)
                name_node = child.child_by_field_name("name")
                if not name_node:
                    for sub in child.children:
                        if sub.type == "identifier":
                            name_node = sub
                            break
                if not name_node:
                    continue
                name = self._get_node_text(name_node)
                params_node = child.child_by_field_name("parameters")
                raw_args = self._parse_function_args(params_node) if params_node else []
                params = []
                for arg in raw_args:
                    arg_str = arg["name"]
                    if arg["type"]:
                        arg_str += f": {arg['type']}"
                    params.append(arg_str)
                functions.append({
                    "name": name,
                    "line_number": name_node.start_point[0] + 1,
                    "end_line": child.end_point[0] + 1,
                    "params": params,
                    "args": params,
                    "module_context": self._module_path_for_node(child),
                    "is_extern": True,
                    "lang": self.language_name,
                    "is_dependency": False,
                })

        return functions

    def _find_types(self, root_node: Any) -> Tuple[list, list, list]:
        types_map = {}
        trait_names = set()
        
        # 1. Find all struct, enum, and trait definitions
        query_items = """
        [
            (struct_item) @s
            (enum_item) @e
            (trait_item) @t
        ]
        """
        for item_node, cap in execute_query(self.language, query_items, root_node):
            name_node = item_node.child_by_field_name("name")
            if not name_node:
                for child in item_node.children:
                    if child.type == "type_identifier":
                        name_node = child
                        break
            
            if name_node:
                name = self._get_node_text(name_node)
                bases = []
                # For traits, extract supertraits: trait A: B + C
                if cap == "t":
                    trait_names.add(name)
                    # Tree-sitter-rust: trait_item -> trait_bounds child?
                    # Let's check node children for ':'
                    has_colon = False
                    for child in item_node.children:
                        if child.type == ":":
                            has_colon = True
                        if has_colon and child.type == "trait_bounds":
                            for bound in child.children:
                                if bound.type == "type_identifier":
                                    bases.append(self._get_node_text(bound))

                if cap == "t":
                    category = "trait"
                elif cap == "e":
                    category = "enum"
                else:
                    category = "struct"

                types_map[name] = {
                    "name": name,
                    "line_number": name_node.start_point[0] + 1,
                    "end_line": item_node.end_point[0] + 1,
                    "bases": bases,
                    "type": category
                }
                if self.index_source:
                    types_map[name]["source"] = self._get_node_text(item_node)

        # 2. Find all impl blocks and extract traits as bases
        query_impls = "(impl_item) @i"
        for impl_node, _ in execute_query(self.language, query_impls, root_node):
            identifiers = [c for c in impl_node.children if c.type == "type_identifier"]
            has_for = any(c.type == "for" for c in impl_node.children)
            
            if has_for and len(identifiers) >= 2:
                trait_name = self._get_node_text(identifiers[0])
                type_name = self._get_node_text(identifiers[1])
                if type_name in types_map:
                    types_map[type_name]["bases"].append(trait_name)
                    
        structs = [v for v in types_map.values() if v["type"] == "struct"]
        enums = [v for v in types_map.values() if v["type"] == "enum"]
        traits = [v for v in types_map.values() if v["type"] == "trait"]
        for s in structs: s.pop("type")
        for e in enums: e.pop("type")
        for t in traits: t.pop("type")
        
        return structs, enums, traits

    def _find_imports(self, root_node: Any) -> list[Dict[str, Any]]:
        """Walk `use` declarations structurally (#1538).

        The old text-based version had two audit findings: a braced list
        (`use std::collections::{HashMap, HashSet};`) kept only the LAST
        name, and `full_import_name` was the raw source including the `use`
        keyword and semicolon — written verbatim as the Module node name,
        where no path-matching consumer could ever match it.
        """
        imports = []

        def _emit(name, full, alias, line):
            imports.append({
                "name": name,
                "full_import_name": full,
                "line_number": line,
                "alias": alias,
            })

        def _last_segment(path_text):
            seg = path_text.split("::")[-1].strip()
            return seg or path_text

        def _walk_use_arg(node, base, line):
            """base is the '::'-joined path prefix accumulated so far."""
            t = node.type
            text = self._get_node_text(node)
            if t in ("identifier", "scoped_identifier", "crate", "self", "super"):
                full = f"{base}::{text}" if base else text
                _emit(_last_segment(full), full, None, line)
            elif t == "use_as_clause":
                inner = node.children[0]
                alias_node = node.children[-1]
                inner_text = self._get_node_text(inner)
                full = f"{base}::{inner_text}" if base else inner_text
                _emit(self._get_node_text(alias_node), full, self._get_node_text(alias_node), line)
            elif t == "use_wildcard":
                # use x::*;  — child[0] is the path, if any (super/crate/self
                # are their own node types, not identifiers)
                path_children = [c for c in node.children if c.type in ("identifier", "scoped_identifier", "super", "crate", "self")]
                prefix = self._get_node_text(path_children[0]) if path_children else ""
                full_base = f"{base}::{prefix}" if base and prefix else (prefix or base)
                _emit("*", f"{full_base}::*" if full_base else "*", None, line)
            elif t == "scoped_use_list":
                # <path> :: { list }
                path_children = [c for c in node.children if c.type in ("identifier", "scoped_identifier", "super", "crate", "self")]
                prefix = self._get_node_text(path_children[0]) if path_children else ""
                new_base = f"{base}::{prefix}" if base and prefix else (prefix or base)
                for c in node.children:
                    if c.type == "use_list":
                        _walk_use_arg(c, new_base, line)
            elif t == "use_list":
                for c in node.children:
                    if c.type not in ("{", "}", ","):
                        _walk_use_arg(c, base, line)

        query_str = RUST_QUERIES["imports"]
        for node, _ in execute_query(self.language, query_str, root_node):
            line = node.start_point[0] + 1
            for child in node.children:
                if child.type not in ("use", ";"):
                    _walk_use_arg(child, "", line)
        return imports

    def _find_calls(self, root_node: Any) -> list[Dict[str, Any]]:
        """Finds all function and method calls."""
        calls = []
        query_str = RUST_QUERIES["calls"]
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == "name":
                # Find the call_expression
                call_node = node.parent
                while call_node and call_node.type != 'call_expression' and call_node.type != 'source_file':
                    call_node = call_node.parent
                
                call_name = self._get_node_text(node)
                
                # Extract arguments
                args = []
                if call_node and call_node.type == 'call_expression':
                    args_node = call_node.child_by_field_name('arguments')
                    if args_node:
                        for child in args_node.children:
                            if child.type not in ('(', ')', ','):
                                args.append(self._get_node_text(child))

                # For `Type::method()` the scope is the receiver type — now
                # that impl methods carry class_context (#1538), handing the
                # scope to resolution lets it pick the RIGHT `new` among many
                # same-named impl methods instead of guessing (or, worse,
                # binding Arc::new/Box::new to an unrelated local `new`).
                inferred_obj_type = None
                if call_node and call_node.type == 'call_expression':
                    fn_node = call_node.child_by_field_name('function')
                    if fn_node is not None and fn_node.type == 'generic_function':
                        fn_node = fn_node.child_by_field_name('function')
                    if fn_node is not None and fn_node.type == 'scoped_identifier':
                        scope_node = fn_node.child_by_field_name('path')
                        if scope_node is not None:
                            while scope_node is not None and scope_node.type == 'generic_type':
                                scope_node = scope_node.child_by_field_name('type')
                            scope_text = self._get_node_text(scope_node) if scope_node is not None else ''
                            # `Vec::<T>::new` styles: keep the last plain segment
                            inferred_obj_type = scope_text.split('::')[-1] or None

                calls.append(
                    {
                        "name": call_name,
                        "full_name": self._get_node_text(call_node) if call_node else call_name,
                        "line_number": node.start_point[0] + 1,
                        "args": args,
                        "inferred_obj_type": inferred_obj_type,
                        "context": self._get_parent_context(node),
                        "lang": self.language_name,
                        "is_dependency": False,
                    }
                )
        for node, capture_name in execute_query(self.language, RUST_QUERIES["macro_arguments"], root_node):
            if capture_name == "arguments":
                calls.extend(self._find_macro_calls(node))
        return calls

    def _find_macro_calls(self, token_tree: Any) -> list[Dict[str, Any]]:
        """Finds the calls in macro arguments, e.g. `add` in `println!("{}", add(1, 2))`.

        The grammar does not parse macro arguments: they are a flat list of tokens, in
        which a call is a name followed by a token tree in parentheses.
        """
        calls = []
        tokens = token_tree.children
        for index, arguments in enumerate(tokens):
            if arguments.type != "token_tree":
                continue
            calls.extend(self._find_macro_calls(arguments))

            name_index = self._before_turbofish(tokens, index - 1)
            if arguments.children[0].type != "(" or name_index < 0 or tokens[name_index].type != "identifier":
                continue
            start = self._callee_start(tokens, name_index)
            if start > 0 and tokens[start - 1].type == "fn":
                continue

            inferred_obj_type = None
            if name_index > 1 and tokens[name_index - 1].type == "::":
                scope = self._before_turbofish(tokens, name_index - 2)
                if scope >= 0 and tokens[scope].type in _PATH_TOKENS:
                    inferred_obj_type = self._get_node_text(tokens[scope])

            calls.append(
                {
                    "name": self._get_node_text(tokens[name_index]),
                    "full_name": self._get_token_text(tokens[start : index + 1]),
                    "line_number": tokens[name_index].start_point[0] + 1,
                    "args": self._split_macro_call_args(arguments),
                    "inferred_obj_type": inferred_obj_type,
                    "context": self._get_parent_context(arguments),
                    "lang": self.language_name,
                    "is_dependency": False,
                }
            )
        return calls

    def _before_turbofish(self, tokens: list[Any], index: int) -> int:
        """The index of the name in `name::<T>` if that ends at `index`, else `index`."""
        depth = 0
        for i in range(index, -1, -1):
            depth += {">": 1, ">>": 2, "<": -1, "<<": -2}.get(tokens[i].type, 0)
            if depth <= 0:
                return i - 2 if i < index and i > 1 and tokens[i - 1].type == "::" else index
        return index

    def _callee_start(self, tokens: list[Any], index: int) -> int:
        """The index at which the path or the receiver of the name at `index` starts."""
        while index > 1 and tokens[index - 1].type in ("::", "."):
            previous = self._before_turbofish(tokens, index - 2)
            if tokens[index - 1].type == ".":
                while previous >= 0 and tokens[previous].type in ("token_tree", "?"):
                    previous = self._before_turbofish(tokens, previous - 1)
                if previous >= 0 and tokens[previous].type.endswith("_literal"):
                    return previous
                if previous < 0 or tokens[previous].type not in _PATH_TOKENS:
                    return previous + 1
            elif previous < 0 or tokens[previous].type not in _PATH_TOKENS:
                break
            index = previous
        return index

    def _get_token_text(self, tokens: list[Any]) -> str:
        """The source text from the first to the last of these sibling tokens."""
        parent = tokens[0].parent
        return parent.text[tokens[0].start_byte - parent.start_byte : tokens[-1].end_byte - parent.start_byte].decode("utf-8")

    def _split_macro_call_args(self, arguments: Any) -> list[str]:
        """The arguments of a call in a macro: its tokens, split at the commas."""
        args, current = [], []
        for token in arguments.children[1:]:
            if token.type not in (",", ")"):
                current.append(token)
            elif current:
                args.append(self._get_token_text(current))
                current = []
        return args

def pre_scan_rust(files: list[Path], parser_wrapper) -> dict:
    """Scans Rust files to create a map of function/struct/enum/trait names to their file paths."""
    imports_map = {}
    query_str = """
        (function_item name: (identifier) @name)
        (struct_item name: (type_identifier) @name)
        (enum_item name: (type_identifier) @name)
        (trait_item name: (type_identifier) @name)
    """
    

    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                tree = parser_wrapper.parser.parse(bytes(f.read(), "utf8"))

            for capture, _ in execute_query(parser_wrapper.language, query_str, tree.root_node):
                name = capture.text.decode('utf-8')
                if name not in imports_map:
                    imports_map[name] = []
                imports_map[name].append(path.resolve().as_posix())
        except Exception as e:
            warning_logger(f"Tree-sitter pre-scan failed for {path}: {e}")
    return imports_map
