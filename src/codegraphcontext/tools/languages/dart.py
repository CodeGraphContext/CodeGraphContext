# src/codegraphcontext/tools/languages/dart.py
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, List
import logging
import re
from codegraphcontext.utils.debug_log import debug_log, info_logger, error_logger, warning_logger
from codegraphcontext.utils.tree_sitter_manager import execute_query

DART_QUERIES = {
    "functions": """
        (function_signature
            name: (identifier) @name
            (formal_parameter_list) @params
        ) @function_node
        (constructor_signature
            name: (identifier) @name
            (formal_parameter_list) @params
        ) @function_node
        (getter_signature
            name: (identifier) @name
        ) @function_node
        (setter_signature
            name: (identifier) @name
            (formal_parameter_list) @params
        ) @function_node
        (factory_constructor_signature
            (identifier) @name
            (formal_parameter_list) @params
        ) @function_node
        (operator_signature) @function_node
        ; method_signature is intentionally not captured: it is a wrapper
        ; around the signatures above and would produce duplicate records.
    """,
    "classes": "(class_definition) @type_node",
    "mixins": "(mixin_declaration) @type_node",
    "extensions": "(extension_declaration) @type_node",
    "enums": "(enum_declaration) @type_node",


    "imports": """
        (library_import) @import
        (library_export) @import
    """,
    "calls": """
        (selector
            (argument_part (arguments))
        ) @call_selector
    """,


    "variables": """
        (local_variable_declaration
            (initialized_variable_definition
                name: (identifier) @name
            )
        ) @variable
        (declaration
            (initialized_identifier_list
                (initialized_identifier
                    (identifier) @name
                )
            )
        ) @variable
    """,
}

SIGNATURE_TYPES = (
    "function_signature",
    "method_signature",
    "getter_signature",
    "setter_signature",
    "constructor_signature",
    "factory_constructor_signature",
    "operator_signature",
)
CONTAINER_TYPES = (
    "class_definition",
    "mixin_declaration",
    "extension_declaration",
)
_CALL_PUNCTUATION = {".", "?.", "..", "?..", ";", ",", "(", ")", "[", "]"}


class DartTreeSitterParser:
    """A Dart-specific parser using tree-sitter, encapsulating language-specific logic."""

    def __init__(self, generic_parser_wrapper):
        self.generic_parser_wrapper = generic_parser_wrapper
        self.language_name = "dart"
        self.language = generic_parser_wrapper.language
        self.parser = generic_parser_wrapper.parser
        self.index_source = False

    def _get_node_text(self, node) -> str:
        if not node: return ""
        return node.text.decode('utf-8')

    def _signature_name(self, node):
        if node.type in ('constructor_signature', 'factory_constructor_signature'):
            parts = [self._get_node_text(c) for c in node.named_children if c.type == 'identifier']
            return '.'.join(parts) if parts else None
        name = node.child_by_field_name('name')
        return self._get_node_text(name) if name is not None else None

    def _get_parent_context(self, node, types=SIGNATURE_TYPES + CONTAINER_TYPES):
        curr = node.parent
        while curr:
            if curr.type in types:
                if curr.type in ('constructor_signature', 'factory_constructor_signature'):
                    return self._signature_name(curr), curr.type, curr.start_point[0] + 1
                name_node = curr.child_by_field_name('name')
                if name_node is None:
                    for child in curr.children:
                        if child.type == "identifier":
                            name_node = child
                            break
                return self._get_node_text(name_node) if name_node else None, curr.type, curr.start_point[0] + 1

            # Dart places function_body next to its signature under class_body/program,
            # so calls inside a body cannot find the signature through parent links.
            if curr.type == "function_body":
                parent = curr.parent
                if parent is not None:
                    siblings = list(parent.children)
                    try:
                        idx = siblings.index(curr)
                    except ValueError:
                        idx = -1

                    for i in range(idx - 1, -1, -1):
                        sibling = siblings[i]
                        if sibling.type not in types:
                            continue

                        target = sibling
                        for child in sibling.children:
                            if child.type in SIGNATURE_TYPES:
                                target = child
                                break

                        if target.type in ('constructor_signature', 'factory_constructor_signature'):
                            return self._signature_name(target), target.type, target.start_point[0] + 1
                        name_node = target.child_by_field_name("name")
                        if name_node is None:
                            for child in target.children:
                                if child.type == "identifier":
                                    name_node = child
                                    break
                        if name_node is not None:
                            return self._get_node_text(name_node), target.type, target.start_point[0] + 1
            curr = curr.parent
        return None, None, None

    def _last_identifier_in(self, node):
        """Return the deepest-last identifier under node."""
        last = None
        for child in node.children:
            if child.type == "identifier":
                last = child
            else:
                deeper = self._last_identifier_in(child)
                if deeper is not None:
                    last = deeper
        return last

    def _receiver_name_for_call_selector(self, call_node: Any) -> Optional[str]:
        """Return the receiver identifier for `receiver.method()` calls."""
        parent = call_node.parent
        if parent is None:
            return None
        if parent.type == "expression_statement":
            for child in parent.children:
                if child.type == "identifier":
                    return self._get_node_text(child)
                if child.type == "selector":
                    break
        siblings = list(parent.children)
        try:
            idx = siblings.index(call_node)
        except ValueError:
            return None
        # `super.method()`: `super` is a keyword, not an identifier
        if idx >= 2 and siblings[idx - 2].type == "super":
            return "super"
        for i in range(idx - 1, -1, -1):
            sibling = siblings[i]
            if sibling.type in _CALL_PUNCTUATION:
                continue
            if sibling.type == "identifier":
                return self._get_node_text(sibling)
            name_node = self._last_identifier_in(sibling)
            if name_node is not None:
                return self._get_node_text(name_node)
            break
        return None

    def _name_node_for_call_selector(self, call_node):
        """Find the receiver/member name paired with a captured argument selector."""
        parent = call_node.parent
        if parent is None:
            return None

        siblings = list(parent.children)
        try:
            idx = siblings.index(call_node)
        except ValueError:
            return None

        for i in range(idx - 1, -1, -1):
            sibling = siblings[i]
            if sibling.type in _CALL_PUNCTUATION:
                continue
            if sibling.type == "identifier":
                return sibling
            name_node = self._last_identifier_in(sibling)
            if name_node is not None:
                return name_node
            break
        return None

    def _has_call_selector_sibling(self, name_node):
        """Return True if an identifier is a receiver beside a call selector."""
        parent = name_node.parent
        if parent is None:
            return False
        for sibling in parent.children:
            if sibling is name_node:
                continue
            if sibling.type == "selector":
                for child in sibling.children:
                    if child.type == "argument_part":
                        return True
        return False

    def _calculate_complexity(self, node):
        from codegraphcontext.tools.indexing.constants import MAX_AST_DEPTH
        complexity_nodes = {
            "if_statement", "for_statement", "while_statement", "do_statement",
            "switch_statement", "switch_statement_case", "switch_expression",
            "switch_expression_case", "if_element", "for_element",
            "conditional_expression", "logical_and_expression",
            "logical_or_expression", "if_null_expression", "catch_clause"
        }
        count = 1
        skipped = False
        
        def traverse(n, depth=0):
            nonlocal count, skipped
            if depth > MAX_AST_DEPTH:
                skipped = True
                return
            if n.type in complexity_nodes:
                count += 1
            for child in n.children:
                traverse(child, depth + 1)
        
        traverse(node)
        if skipped:
            warning_logger(
                f"AST depth exceeded {MAX_AST_DEPTH} levels; "
                "complexity count may be underestimated."
            )
        return count

    def parse(self, path: Path, is_dependency: bool = False, index_source: bool = False) -> Dict:
        """Parses a Dart file and returns its structure in a standardized dictionary format."""
        self.index_source = index_source
        path = Path(path)
        try:
            with open(path, "r", encoding="utf-8", errors='ignore') as f:
                source_code = f.read()
            
            tree = self.parser.parse(bytes(source_code, "utf8"))
            root_node = tree.root_node

            functions = self._find_functions(root_node)
            
            # Find classes, mixins, extensions, enums
            classes = []
            mixins = []
            extensions = []
            enums = []
            
            for label, query_key in [
                ("Class", "classes"),
                ("Mixin", "mixins"),
                ("Extension", "extensions"),
                ("Enum", "enums")
            ]:
                found = self._find_types(root_node, query_key, label)
                if label == "Class": classes = found
                elif label == "Mixin": mixins = found
                elif label == "Extension": extensions = found
                elif label == "Enum": enums = found

            imports = self._find_imports(root_node, source_code)
            function_calls = self._find_calls(root_node)
            variables = self._find_variables(root_node)
            library_parts = self._parse_library_parts(source_code, path)

            return {
                "path": str(path),
                "functions": functions,
                "classes": classes,
                "mixins": mixins,
                "extensions": extensions,
                "enums": enums,
                "variables": variables,
                "imports": imports,
                "function_calls": function_calls,
                "library_parts": library_parts,
                "is_dependency": is_dependency,
                "lang": self.language_name,
            }
        except Exception as e:
            error_logger(f"Failed to parse Dart file {path}: {e}")
            return {"path": str(path), "error": str(e)}

    def _parse_library_parts(self, source_code: str, path: Path) -> List[Dict[str, str]]:
        parts: List[Dict[str, str]] = []
        # A file may declare multiple `part 'x.dart';` directives.
        # Use a negative lookahead so `part of ...;` is not matched here.
        for part_match in re.finditer(r"^\s*part\s+(?!of\b)['\"]([^'\"]+)['\"]\s*;", source_code, re.MULTILINE):
            parts.append({
                "main_file": str(path),
                "part_file": str((path.parent / part_match.group(1)).resolve()),
                "direction": "part",
            })
        # `part of` may legally appear only once per file, but handle extras gracefully.
        for part_of_match in re.finditer(r"^\s*part\s+of\s+['\"]([^'\"]+)['\"]\s*;", source_code, re.MULTILINE):
            parts.append({
                "main_file": str((path.parent / part_of_match.group(1)).resolve()),
                "part_file": path.resolve().as_posix(),
                "direction": "part_of",
            })
        return parts

    def _find_types(self, root_node, query_key, label):
        found_types = []
        query_str = DART_QUERIES.get(query_key)
        if not query_str: return []
        
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name != "type_node": continue
            
            name_node = node.child_by_field_name('name')
            if not name_node:
                # Fallback to children search for identifier/type_identifier
                for child in node.children:
                    if child.type in ('identifier', 'type_identifier'):
                        name_node = child
                        break
            
            if not name_node: continue
            
            name = self._get_node_text(name_node)
            
            # Bases (implements, extends, with)
            bases = []
            for child in node.children:
                if child.type in ('superclass', 'interfaces', 'mixins', 'mixin_application_clause'):
                    # Recursively find all type_identifiers in these subtrees
                    def collect_bases(n):
                        if n.type in ('type_identifier', 'type_not_void'):
                            bases.append(self._get_node_text(n))
                        for c in n.children:
                            collect_bases(c)
                    collect_bases(child)

            type_data = {
                "name": name,
                "line_number": node.start_point[0] + 1,
                "end_line": node.end_point[0] + 1,
                "bases": list(dict.fromkeys(bases)), # Deduplicate
                "lang": self.language_name,
                "is_dependency": False,
                "node_label": label, # Used by writer
            }
            if self.index_source:
                type_data["source"] = self._get_node_text(node)
            
            found_types.append(type_data)
        return found_types



    def _find_functions(self, root_node):
        functions = []
        seen_nodes = set()
        query_str = DART_QUERIES['functions']
        
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == "function_node":
                node_id = (node.start_byte, node.end_byte)
                if node_id in seen_nodes: continue
                seen_nodes.add(node_id)

                name_node = node.child_by_field_name('name')
                if node.type in ('constructor_signature', 'factory_constructor_signature'):
                    name = self._signature_name(node)
                    if not name:
                        continue
                elif name_node:
                    name = self._get_node_text(name_node)
                elif node.type == 'factory_constructor_signature':
                    # No `name` field; the name is the identifier sequence,
                    # e.g. `factory Foo.create(...)` -> "Foo.create".
                    parts = [self._get_node_text(c) for c in node.children if c.type == 'identifier']
                    if not parts: continue
                    name = '.'.join(parts)
                elif node.type == 'operator_signature':
                    op_node = next((c for c in node.children if c.is_named and 'operator' in c.type), None)
                    if not op_node: continue
                    name = f"operator{self._get_node_text(op_node)}"
                else:
                    continue
                params_node = node.child_by_field_name('parameters') or node.child_by_field_name('formal_parameter_list')
                
                args = []
                if params_node:
                    for child in params_node.children:
                        if child.type == 'formal_parameter':
                            # Extract parameter name
                            # can be 'int x', 'var x', 'final x', 'x', 'this.x'
                            p_name = self._extract_param_name(child)
                            if p_name: args.append(p_name)

                # Find body to get complexity and end_line
                # In Dart, body is often a sibling of signature
                body_node = None
                parent = node.parent
                if parent:
                    # Look for function_body among siblings after the signature
                    found_sig = False
                    for child in parent.children:
                        if child == node:
                            found_sig = True
                            continue
                        if found_sig:
                            if child.type == 'function_body':
                                body_node = child
                                break
                            elif child.type in ('function_signature', 'method_signature', 'declaration', 'class_definition'):
                                # Hit another signature or declaration, stop looking
                                break

                context, context_type, context_line = self._get_parent_context(node)
                # Check if it's in a class
                class_context = None
                curr = node.parent
                while curr:
                    if curr.type == 'class_definition':
                        cn = curr.child_by_field_name('name')
                        class_context = self._get_node_text(cn) if cn else None
                        break
                    curr = curr.parent

                func_data = {
                    "name": name,
                    "line_number": node.start_point[0] + 1,
                    "end_line": (body_node or node).end_point[0] + 1,
                    "args": args,
                    "cyclomatic_complexity": self._calculate_complexity(body_node) if body_node else 1,
                    "context": context,
                    "context_type": context_type,
                    "class_context": class_context,
                    "lang": self.language_name,
                    "is_dependency": False,
                }
                if self.index_source:
                    func_data["source"] = self._get_node_text(node) + (self._get_node_text(body_node) if body_node else "")
                
                functions.append(func_data)
        return functions

    def _extract_param_name(self, param_node) -> Optional[str]:
        # formal_parameter -> normal_parameter -> ... -> identifier
        # or formal_parameter -> constructor_param -> this.identifier
        def find_id(n):
            if n.type == 'identifier':
                return self._get_node_text(n)
            for child in n.children:
                res = find_id(child)
                if res: return res
            return None
        return find_id(param_node)

    def _find_imports(self, root_node, source_code):
        imports = []
        query_str = DART_QUERIES['imports']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == "import":
                # Find URI
                uri_node = None
                def find_uri(n):
                    nonlocal uri_node
                    if n.type == 'uri':
                        uri_node = n
                        return
                    for child in n.children:
                        find_uri(child)
                        if uri_node: return
                
                find_uri(node)
                if uri_node:
                    uri_text = self._get_node_text(uri_node).strip("'\"")
                    
                    # Handle 'as' alias. This grammar has no 'prefix' node
                    # (and no 'identifier' field on one): the alias is the bare
                    # identifier child following the 'as' keyword inside
                    # import_specification — the old lookup always came back
                    # empty, so `math.max(...)` could never be mapped to its
                    # import (#1538).
                    alias = None
                    for child in node.children:
                        if child.type == 'import_specification':
                            saw_as = False
                            for sub in child.children:
                                if sub.type == 'as':
                                    saw_as = True
                                elif saw_as and sub.type == 'identifier':
                                    alias = self._get_node_text(sub)
                                    break
                    
                    imports.append({
                        "name": uri_text,
                        "full_import_name": uri_text,
                        "line_number": node.start_point[0] + 1,
                        "alias": alias,
                        "lang": self.language_name,
                        "is_dependency": False,
                    })
        return imports

    def _find_calls(self, root_node):
        calls = []
        seen_calls = set()
        query_str = DART_QUERIES['calls']
        
        for node, capture_name in execute_query(self.language, query_str, root_node):
            target_node = None
            if capture_name == "call_selector":
                target_node = self._name_node_for_call_selector(node)
            elif capture_name == "name":
                if self._has_call_selector_sibling(node):
                    target_node = node
                else:
                    # Check if parent is a constructor invocation or similar
                    parent = node.parent
                    if parent and parent.type in ("constructor_invocation", "static_method_invocation"):
                        target_node = node

            if not target_node:
                continue

            # Deduplicate by start byte
            node_id = target_node.start_byte
            if node_id in seen_calls: continue
            seen_calls.add(node_id)

            name = self._get_node_text(target_node)
            full_name = name
            receiver_name = self._receiver_name_for_call_selector(node)
            if receiver_name and receiver_name != name:
                full_name = f"{receiver_name}.{name}"

            selector = node if node.type == 'selector' else target_node.next_named_sibling
            part = next((c for c in selector.named_children if c.type == 'argument_part'), None) if selector is not None else None
            arguments = next((c for c in part.named_children if c.type == 'arguments'), None) if part is not None else None
            args = [self._get_node_text(arg) for arg in arguments.named_children] if arguments is not None else []

            context, context_type, context_line = self._get_parent_context(target_node)
            class_name, _, class_line = self._get_parent_context(target_node, types=CONTAINER_TYPES)

            calls.append({
                "name": name,
                "full_name": full_name,
                "line_number": target_node.start_point[0] + 1,
                "start_byte": target_node.start_byte,
                "args": args,
                "context": (context, context_type, context_line),
                "class_context": (class_name, class_line) if class_name else None,
                "base_obj": receiver_name,
                "lang": self.language_name,
                "is_dependency": False,
            })
        
        # Sort by document position
        calls.sort(key=lambda x: x["start_byte"])
        return calls



    def _initializer_type_name(self, init_node: Any) -> Optional[str]:
        if init_node is None:
            return None
        if init_node.type == "initialized_variable_definition":
            seen_equals = False
            for child in init_node.children:
                if child.type == "=":
                    seen_equals = True
                    continue
                if not seen_equals:
                    continue
                if child.type in ("identifier", "type_identifier"):
                    return self._get_node_text(child)
                if child.type == "selector":
                    for sub in child.children:
                        if sub.type in ("identifier", "type_identifier"):
                            return self._get_node_text(sub)
                    break
        if init_node.type in ("identifier", "type_identifier"):
            return self._get_node_text(init_node)
        if init_node.type in ("constructor_invocation", "static_method_invocation"):
            type_node = init_node.child_by_field_name("type")
            if type_node:
                return self._get_node_text(type_node)
            name_node = init_node.child_by_field_name("name")
            if name_node:
                return self._get_node_text(name_node)
        for child in init_node.children:
            inferred = self._initializer_type_name(child)
            if inferred:
                return inferred
        return None

    def _find_variables(self, root_node):
        variables = []
        query_str = DART_QUERIES['variables']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == "name":
                name = self._get_node_text(node)
                context, context_type, context_line = self._get_parent_context(node)
                init_type = None
                var_parent = node.parent
                while var_parent:
                    if var_parent.type in (
                        "initialized_variable_definition",
                        "initialized_identifier",
                        "variable_declaration",
                        "local_variable_declaration",
                    ):
                        if var_parent.type == "initialized_variable_definition":
                            init_type = self._initializer_type_name(var_parent)
                        else:
                            init_node = var_parent.child_by_field_name("initializer")
                            if init_node is None:
                                for child in var_parent.children:
                                    if child.type not in (
                                        "identifier",
                                        "=",
                                        "type_identifier",
                                        "void_type",
                                        "inferred_type",
                                    ):
                                        init_node = child
                                        break
                            init_type = self._initializer_type_name(init_node)
                        break
                    var_parent = var_parent.parent

                variables.append({
                    "name": name,
                    "line_number": node.start_point[0] + 1,
                    "context": (context, context_type, context_line),
                    "initializer_inferred_type": init_type,
                    "lang": self.language_name,
                    "is_dependency": False,
                })
        return variables

def pre_scan_dart(files: List[Path], parser_wrapper) -> Dict[str, List[str]]:
    """Scans Dart files to create a map of class/function names to their file paths."""
    name_to_files: Dict[str, List[str]] = {}
    parser = DartTreeSitterParser(parser_wrapper)

    def register(name: str, file_path: str) -> None:
        if not name:
            return
        paths = name_to_files.setdefault(name, [])
        if file_path not in paths:
            paths.append(file_path)

    for path in files:
        try:
            resolved = str(Path(path).resolve())
            parsed = parser.parse(path)
            if parsed.get("error"):
                continue
            for label in ("classes", "mixins", "extensions", "enums"):
                for item in parsed.get(label, []):
                    register(item.get("name"), resolved)
            for fn in parsed.get("functions", []):
                register(fn.get("name"), resolved)
        except Exception as e:
            warning_logger(f"Error pre-scanning Dart file {path}: {e}")
    return name_to_files
