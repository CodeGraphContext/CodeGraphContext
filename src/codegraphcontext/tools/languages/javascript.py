# src/codegraphcontext/tools/languages/javascript.py
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import re
from codegraphcontext.utils.debug_log import debug_log, info_logger, error_logger, warning_logger
from codegraphcontext.utils.tree_sitter_manager import execute_query
from .js_commonjs import commonjs_facts
from .js_dynamic_imports import extract_dynamic_import_call, extract_dynamic_import_record
from .js_reexports import extract_reexports
from .js_module_scope import module_scope_names, nested_function_scopes, rebound_import_scopes
from .js_wails_functions import names_of_lists, wails_property_functions

# --- Helpers to classify JS methods ---
_GETTER_RE = re.compile(r"^\s*(?:static\s+)?get\b")
_SETTER_RE = re.compile(r"^\s*(?:static\s+)?set\b")
_STATIC_RE = re.compile(r"^\s*static\b")


def _first_line_before_body(text: str) -> str:
    """
    Best-effort header extraction: take text before the first '{'
    (covers class/object methods). Fallback to the first line.
    """
    head = text.split("{", 1)[0]
    if not head.strip():
        return text.splitlines()[0] if text.splitlines() else text
    return head


def _classify_method_kind(header: str) -> Optional[str]:
    """
    Return 'getter' | 'setter' | 'static' | None.
    Prefer 'getter'/'setter' over 'static' when both appear.
    """
    if _GETTER_RE.search(header):
        return "getter"
    if _SETTER_RE.search(header):
        return "setter"
    if _STATIC_RE.search(header):
        return "static"
    return None


JS_QUERIES = {
    "functions": """
        (generator_function_declaration
            name: (identifier) @name
            parameters: (formal_parameters) @params
        ) @function_node

        (variable_declarator
            name: (identifier) @name
            value: (generator_function
                parameters: (formal_parameters) @params
            ) @function_node
        )

        (function_declaration 
            name: (identifier) @name
            parameters: (formal_parameters) @params
        ) @function_node
        
        (variable_declarator 
            name: (identifier) @name 
            value: (function_expression 
                parameters: (formal_parameters) @params
            ) @function_node
        )
        
        (variable_declarator 
            name: (identifier) @name 
            value: (arrow_function 
                parameters: (formal_parameters) @params
            ) @function_node
        )
        
        (variable_declarator 
            name: (identifier) @name 
            value: (arrow_function 
                parameter: (identifier) @single_param
            ) @function_node
        )
        
        (method_definition 
            name: (property_identifier) @name
            parameters: (formal_parameters) @params
        ) @function_node
        
        (assignment_expression
            left: (member_expression 
                property: (property_identifier) @name
            )
            right: (function_expression
                parameters: (formal_parameters) @params
            ) @function_node
        )
        
        (assignment_expression
            left: (member_expression 
                property: (property_identifier) @name
            )
            right: (arrow_function
                parameters: (formal_parameters) @params
            ) @function_node
        )
        
        (assignment_expression
            left: (member_expression 
                property: (property_identifier) @name
            )
            right: (arrow_function
                parameter: (identifier) @single_param
            ) @function_node
        )
    """,
    "classes": """
        (class_declaration) @class
        (class) @class
    """,
    "imports": """
        (import_statement) @import
        (export_statement source: (string)) @import
        (call_expression
            function: (identifier) @require_call (#eq? @require_call "require")
        ) @import
    """,
    "calls": """
        (call_expression function: (import)) @dynamic_import
        (call_expression function: (identifier) @name)
        (call_expression function: (member_expression property: (property_identifier) @name))
        (new_expression constructor: (identifier) @name)
        (new_expression constructor: (member_expression property: (property_identifier) @name))
    """,
    "variables": """
        (variable_declarator) @variable
    """,
    "docstrings": """
        (comment) @docstring_comment
    """,
    "jsx_elements": """
        (jsx_element) @jsx
        (jsx_self_closing_element) @jsx
    """,
}


# Tree-sitter node types that define a class: declarations and class
# expressions (``const X = class {...}``, #1864).
_CLASS_NODE_TYPES = ('class_declaration', 'class')


class JavascriptTreeSitterParser:
    """A JavaScript-specific parser using tree-sitter, encapsulating language-specific logic."""

    def __init__(self, generic_parser_wrapper):
        self.generic_parser_wrapper = generic_parser_wrapper
        self.language_name = generic_parser_wrapper.language_name
        self.language = generic_parser_wrapper.language
        self.parser = generic_parser_wrapper.parser

    def _get_node_text(self, node) -> str:
        return node.text.decode('utf-8')

    def _class_name_node(self, class_node):
        """Name node for a class declaration or class expression.

        A class expression is named by its binding (``const X = class {}``,
        ``X = class {}``, ``obj.X = class {}``), since that is the name callers
        use; an unbound named expression falls back to its own name.
        """
        if class_node.type == 'class':
            parent = class_node.parent
            if parent is not None and parent.type == 'variable_declarator':
                if parent.child_by_field_name('value') == class_node:
                    binding = parent.child_by_field_name('name')
                    if binding is not None and binding.type == 'identifier':
                        return binding
            elif parent is not None and parent.type == 'assignment_expression':
                if parent.child_by_field_name('right') == class_node:
                    left = parent.child_by_field_name('left')
                    if left is not None and left.type == 'identifier':
                        return left
                    if left is not None and left.type == 'member_expression':
                        prop = left.child_by_field_name('property')
                        if prop is not None and prop.type == 'property_identifier':
                            return prop
        return class_node.child_by_field_name('name')

    def _get_parent_context(self, node, types=('function_declaration', 'generator_function_declaration', 'generator_function', 'class_declaration', 'class', 'function_expression', 'method_definition', 'arrow_function')):
        # JS specific context types
        curr = node.parent
        while curr:
            if curr.type in types:
                if curr.type in _CLASS_NODE_TYPES:
                    name_node = self._class_name_node(curr)
                else:
                    name_node = curr.child_by_field_name('name')
                if not name_node and curr.type in ('function_expression', 'arrow_function', 'generator_function'):
                    # Try to find name from variable declaration
                    if curr.parent and curr.parent.type == 'variable_declarator':
                        name_node = curr.parent.child_by_field_name('name')
                    elif curr.parent and curr.parent.type == 'assignment_expression':
                        left = curr.parent.child_by_field_name('left')
                        if left and left.type == 'member_expression':
                            name_node = left.child_by_field_name('property') or left
                        else:
                            name_node = left
                    elif curr.parent and curr.parent.type == 'pair': # property: function
                        name_node = curr.parent.child_by_field_name('key')
                    elif curr.parent and curr.parent.type in ('public_field_definition', 'field_definition', 'property_definition'):
                        name_node = curr.parent.child_by_field_name('name') or curr.parent.child_by_field_name('property')
                
                if name_node:
                    name_text = self._get_node_text(name_node)
                    if name_text:
                        return name_text, curr.type, curr.start_point[0] + 1
            curr = curr.parent
        return None, None, None

    def _call_class_context(self, node):
        """``(class name, class line)`` of the class enclosing a call.

        The resolver reads the second slot as the owning class's line to tell
        same-named classes in one file apart, as for Java and Kotlin calls.
        """
        name, _, line = self._get_parent_context(node, types=_CLASS_NODE_TYPES)
        return (name, line)

    def _calculate_complexity(self, node):
        from codegraphcontext.tools.indexing.constants import MAX_AST_DEPTH
        # JS specific complexity nodes
        complexity_nodes = {
            "if_statement", "for_statement", "for_in_statement", "while_statement",
            "do_statement", "switch_statement", "switch_case", "ternary_expression",
            "logical_expression", "catch_clause"
        }
        count = 1
        skipped = False

        def traverse(n, depth=0):
            nonlocal count, skipped
            if depth > MAX_AST_DEPTH:
                skipped = True
                return
            if n.type == "binary_expression":
                # Arithmetic and comparisons do not branch.
                operator = n.child_by_field_name("operator")
                if operator and self._get_node_text(operator) in ("&&", "||", "??"):
                    count += 1
            elif n.type in complexity_nodes:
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

    def _get_docstring(self, body_node):
        # JS specific docstring extraction (e.g., JSDoc comments)
        # This is a placeholder and needs more sophisticated logic
        return None

    def parse(self, path: Path, is_dependency: bool = False, index_source: bool = False) -> Dict[str, Any]:
        """Parses a file and returns its structure in a standardized dictionary format."""
        self.index_source = index_source
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                source_code = f.read()

            tree = self.parser.parse(bytes(source_code, "utf8"))
            root_node = tree.root_node

            functions = self._find_functions(root_node)
            classes = self._find_classes(root_node)
            imports = self._find_imports(root_node)
            commonjs = commonjs_facts(self.language, root_node, source_code, functions, classes)
            function_calls = self._find_calls(root_node, commonjs)
            variables = self._find_variables(root_node)
            components = self._find_react_components(root_node)

            commonjs_exports = commonjs.exports() if commonjs else None

            return {
                "path": str(path),
                "functions": functions,
                "classes": classes,
                "variables": variables,
                "imports": imports,
                "function_calls": function_calls,
                **({"commonjs_exports": commonjs_exports} if commonjs_exports else {}),
                "module_scope_names": module_scope_names(root_node),
                "nested_function_scopes": nested_function_scopes(root_node),
                "rebound_import_scopes": rebound_import_scopes(root_node, names_of_lists(root_node)),
                "components": components,
                "is_dependency": is_dependency,
                "lang": self.language_name,
            }
        except Exception as e:
            error_logger(f"Failed to parse JavaScript file {path}: {e}")
            return {"path": str(path), "error": str(e)}

    def _find_functions(self, root_node):
        functions = []
        query_str = JS_QUERIES['functions']

        # Local helpers so we don't depend on class attrs being present
        def _fn_for_name(name_node):
            current = name_node.parent
            while current:
                if current.type in ('function_declaration', 'generator_function_declaration', 'generator_function', 'function', 'arrow_function', 'method_definition', 'function_expression'):
                    return current
                elif current.type in ('variable_declarator', 'assignment_expression'):
                    for child in current.children:
                        if child.type in ('function', 'arrow_function', 'function_expression', 'generator_function'):
                            return child
                current = current.parent
            return None

        def _fn_for_params(params_node):
            current = params_node.parent
            while current:
                if current.type in ('function_declaration', 'generator_function_declaration', 'generator_function', 'function', 'arrow_function', 'method_definition', 'function_expression'):
                    return current
                current = current.parent
            return None
        # stable keys so the same function only gets one bucket
        def _key(n):  # start/end byte + type is stable across captures
            return (n.start_byte, n.end_byte, n.type)

        # Collect captures grouped by function node
        captures_by_function = {}
        def _bucket_for(node):
            fid = _key(node)
            return captures_by_function.setdefault(fid, {
                'node': node, 'name': None, 'params': None, 'single_param': None
            })

        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'function_node':
                _bucket_for(node)
            elif capture_name == 'name':
                fn = _fn_for_name(node)
                if fn:
                    b = _bucket_for(fn)
                    b['name'] = self._get_node_text(node)
            elif capture_name == 'params':
                fn = _fn_for_params(node)
                if fn:
                    b = _bucket_for(fn)
                    b['params'] = node
            elif capture_name == 'single_param':
                fn = _fn_for_params(node)
                if fn:
                    b = _bucket_for(fn)
                    b['single_param'] = node

        for name, node, within in wails_property_functions(root_node):
            b = _bucket_for(node)
            b['name'], b['params'], b['object'] = name, node.child_by_field_name('parameters'), within
            b['single_param'] = node.child_by_field_name('parameter')

        # Build Function entries
        for _, data in captures_by_function.items():
            func_node = data['node']

            # Backfill name for method_definition if query didn't capture it
            name = data.get('name')
            if not name and func_node.type == 'method_definition':
                nm = func_node.child_by_field_name('name')
                if nm:
                    name = self._get_node_text(nm)
            if not name:
                continue  # skip nameless functions

            # Parameters
            args = []
            if data.get('params'):
                args = self._extract_parameters(data['params'])
            elif data.get('single_param'):
                args = [self._get_node_text(data['single_param'])]

            # Context & docstring
            context, context_type, context_line = self._get_parent_context(func_node)
            is_class_member = context_type in _CLASS_NODE_TYPES
            class_context = context if is_class_member else None
            docstring = self._get_jsdoc_comment(func_node)

            # Classify getter/setter/static (methods only)
            js_kind = None
            if func_node.type == 'method_definition':
                header = _first_line_before_body(self._get_node_text(func_node))
                js_kind = _classify_method_kind(header)

            func_data = {
                "name": name,
                "line_number": func_node.start_point[0] + 1,
                "end_line": func_node.end_point[0] + 1,
                "args": args,
                "class_context": class_context,
                # context/context_type were computed and then dropped, so a
                # nested function never got a CONTAINS edge to its enclosing
                # function (#1538). Function rows carry context as a BARE NAME
                # plus separate type/line fields — the tuple shape belongs to
                # call rows only (python.py is the reference).
                "context": context,
                "context_type": context_type,
                "context_line": context_line,
                "lang": self.language_name,
                "is_dependency": False,
                "cyclomatic_complexity": self._calculate_complexity(func_node),
            }

            if data.get('object') is not None:
                func_data["object"] = data['object']  # which it is called through, `backend` in `backend.login()`

            if self.index_source:
                func_data["source"] = self._get_node_text(func_node)
                func_data["docstring"] = docstring
            if js_kind is not None:
                func_data["type"] = js_kind
            if is_class_member:
                # Two classes bound to the same name in one file are kept
                # apart by line, so their methods don't merge (#1864).
                func_data["class_context_line"] = context_line

            functions.append(func_data)

        return functions



    def _find_function_node_for_name(self, name_node):
        """Find the function node that contains this name node."""
        current = name_node.parent
        while current:
            if current.type in ('function_declaration', 'generator_function_declaration', 'generator_function', 'function', 'arrow_function', 'method_definition'):
                return current
            elif current.type in ('variable_declarator', 'assignment_expression'):
                # Check if this declarator/assignment contains a function
                for child in current.children:
                    if child.type in ('function', 'arrow_function'):
                        return child
            current = current.parent
        return None


    def _find_function_node_for_params(self, params_node):
        """Find the function node that contains this parameters node."""
        current = params_node.parent
        while current:
            if current.type in ('function_declaration', 'generator_function_declaration', 'generator_function', 'function', 'arrow_function', 'method_definition'):
                return current
            current = current.parent

        return None


    def _extract_parameters(self, params_node):
        """Extract parameter names from formal_parameters node."""
        params = []
        if params_node.type == 'formal_parameters':
            for child in params_node.children:
                if child.type == 'identifier':
                    params.append(self._get_node_text(child))
                elif child.type == 'assignment_pattern':
                    # Default parameter: param = defaultValue
                    left_child = child.child_by_field_name('left')
                    if left_child and left_child.type == 'identifier':
                        params.append(self._get_node_text(left_child))
                elif child.type in ('rest_element', 'rest_pattern'):
                    # Rest parameter: ...args
                    # Try named field first, then direct identifier child
                    name_node = (child.child_by_field_name('name') or
                                 child.child_by_field_name('argument'))
                    if name_node is None:
                        name_node = next(
                            (c for c in child.children if c.type == 'identifier'), None
                        )
                    if name_node:
                        params.append(f"...{self._get_node_text(name_node)}")
                elif child.type == 'object_pattern':
                    # Destructured object: {a}, {a: renamed}, {a = 1}
                    names = self._pattern_binding_names(child)
                    params.append("{" + ", ".join(names) + "}" if names else "{...}")
                elif child.type == 'array_pattern':
                    # Destructured array: [a, b]
                    names = self._pattern_binding_names(child)
                    params.append("[" + ", ".join(names) + "]" if names else "[...]")
        return params

    def _pattern_binding_names(self, pattern_node):
        """Local names a destructuring pattern binds, in source order.

        Recorded rather than collapsed to a placeholder because the binding is
        what later code refers to — `function Button({label})` is the dominant
        React idiom, and `label` is the name that appears in the body. One
        entry is still emitted per *parameter position* so arity, which call
        resolution matches on, is unchanged.
        """
        names = []

        def walk(node):
            for child in node.named_children:
                if child.type == 'shorthand_property_identifier_pattern':
                    # { a }
                    names.append(self._get_node_text(child))
                elif child.type == 'pair_pattern':
                    # { a: local } — the binding is the value, not the key
                    value = child.child_by_field_name('value')
                    if value is not None and value.type == 'identifier':
                        names.append(self._get_node_text(value))
                    elif value is not None:
                        walk(value)  # nested destructuring
                elif child.type == 'object_assignment_pattern':
                    # { a = 1 }
                    target = child.child_by_field_name('left') or (
                        child.named_children[0] if child.named_children else None
                    )
                    if target is not None:
                        if target.type in (
                            'identifier', 'shorthand_property_identifier_pattern'
                        ):
                            names.append(self._get_node_text(target))
                        else:
                            walk(target)
                elif child.type == 'identifier':
                    # [ a, b ]
                    names.append(self._get_node_text(child))
                elif child.type in ('object_pattern', 'array_pattern'):
                    walk(child)
                elif child.type in ('rest_element', 'rest_pattern'):
                    inner = next(
                        (c for c in child.children if c.type == 'identifier'), None
                    )
                    if inner is not None:
                        names.append(f"...{self._get_node_text(inner)}")

        walk(pattern_node)
        return names


    def _get_jsdoc_comment(self, func_node):
        """Extract JSDoc comment preceding the function."""
        # Look for comments before the function
        prev_sibling = func_node.prev_sibling
        while prev_sibling and prev_sibling.type in ('comment', '\n', ' '):
            if prev_sibling.type == 'comment':
                comment_text = self._get_node_text(prev_sibling)
                if comment_text.startswith('/**') and comment_text.endswith('*/'):
                    return comment_text.strip()
            prev_sibling = prev_sibling.prev_sibling
        return None


    def _find_classes(self, root_node):
        classes = []
        query_str = JS_QUERIES['classes']
        for class_node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'class':
                name_node = self._class_name_node(class_node)
                if not name_node: continue
                name = self._get_node_text(name_node)

                bases = []
                heritage_node = next((child for child in class_node.children if child.type == 'class_heritage'), None)
                if heritage_node:
                    if heritage_node.named_child_count > 0:
                        base_expr_node = heritage_node.named_child(0)
                        bases.append(self._get_node_text(base_expr_node))
                    elif heritage_node.child_count > 0:
                        # Fallback for anonymous nodes
                        base_expr_node = heritage_node.child(heritage_node.child_count - 1)
                        bases.append(self._get_node_text(base_expr_node))

                class_data = {
                    "name": name,
                    "line_number": class_node.start_point[0] + 1,
                    "end_line": class_node.end_point[0] + 1,
                    "bases": bases,
                    "context": None,
                    "decorators": [],
                    "lang": self.language_name,
                    "is_dependency": False,
                }

                if self.index_source:
                    class_data["source"] = self._get_node_text(class_node)
                    class_data["docstring"] = self._get_docstring(class_node)

                classes.append(class_data)
        return classes


    def _find_imports(self, root_node):
        imports = []
        query_str = JS_QUERIES['imports']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name != 'import':
                continue

            line_number = node.start_point[0] + 1

            if node.type == 'export_statement':
                imports.extend(extract_reexports(node, self.language_name))
            elif node.type == 'import_statement':
                source = self._get_node_text(node.child_by_field_name('source')).strip('\'"')

                # `import_clause` is an unnamed child of import_statement, not a
                # field, so child_by_field_name('import') always returned None and
                # every ES import collapsed into the bare-module fallback (#1526).
                import_clause = next(
                    (c for c in node.children if c.type == 'import_clause'), None
                )
                if not import_clause:
                    # Side-effect import: import 'polyfill';
                    imports.append({'name': source, 'source': source, 'alias': None, 'line_number': line_number,
                                    'lang': self.language_name})
                    continue

                # One clause can carry several bindings at once
                # (import Def, { a as b } from 'mod'), so walk its children.
                for binding in import_clause.children:
                    # Default import: import defaultExport from '...'
                    if binding.type == 'identifier':
                        alias = self._get_node_text(binding)
                        imports.append({'name': 'default', 'source': source, 'alias': alias, 'line_number': line_number,
                                        'lang': self.language_name})

                    # Namespace import: import * as name from '...' — the alias
                    # is the identifier child (there is no 'alias' field).
                    elif binding.type == 'namespace_import':
                        alias = next(
                            (self._get_node_text(c) for c in binding.children if c.type == 'identifier'),
                            None,
                        )
                        if alias:
                            imports.append({'name': '*', 'source': source, 'alias': alias, 'line_number': line_number,
                                            'lang': self.language_name})

                    # Named imports: import { name, name as alias } from '...'
                    elif binding.type == 'named_imports':
                        for specifier in binding.children:
                            if specifier.type == 'import_specifier':
                                name_node = specifier.child_by_field_name('name')
                                alias_node = specifier.child_by_field_name('alias')
                                original_name = self._get_node_text(name_node)
                                alias = self._get_node_text(alias_node) if alias_node else None
                                imports.append(
                                    {'name': original_name, 'source': source, 'alias': alias, 'line_number': line_number,
                                     'lang': self.language_name})

            elif node.type == 'call_expression':  # require('...')
                args = node.child_by_field_name('arguments')
                if not args or args.named_child_count == 0: continue
                source_node = args.named_child(0)
                if not source_node or source_node.type != 'string': continue
                source = self._get_node_text(source_node).strip('\'"')

                alias = None
                if node.parent.type == 'variable_declarator':
                    alias_node = node.parent.child_by_field_name('name')
                    if alias_node:
                        alias = self._get_node_text(alias_node)
                imports.append({'name': source, 'source': source, 'alias': alias, 'line_number': line_number,
                                'lang': self.language_name})

        for node, _ in execute_query(self.language, "(call_expression function: (import)) @dynamic_import", root_node):
            record = extract_dynamic_import_record(self, node)
            if record is not None:
                imports.append(record)

        return imports


    def _find_calls(self, root_node, commonjs=None):
        calls = []
        query_str = JS_QUERIES['calls']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'dynamic_import':
                call = extract_dynamic_import_call(self, node)
                if call is not None:
                    calls.append(call)
            elif capture_name == 'name':
                # Traverse up to find the call/new expression
                call_node = node.parent
                while call_node and call_node.type not in ('call_expression', 'new_expression') and call_node.type != 'program':
                    call_node = call_node.parent
                
                name = self._get_node_text(node)

                # Improved args extraction
                args = []
                arguments_node = None
                if call_node and call_node.type in ('call_expression', 'new_expression'):
                    arguments_node = call_node.child_by_field_name('arguments')
                
                if arguments_node:
                    for arg in arguments_node.children:
                        if arg.type not in ('(', ')', ','):
                            args.append(self._get_node_text(arg))

                call_data = {
                    "name": name,
                    "full_name": self._get_node_text(call_node),
                    "line_number": node.start_point[0] + 1,
                    "args": args,
                    "inferred_obj_type": None,
                    "context": self._get_parent_context(node),
                    "class_context": self._call_class_context(node),
                    "lang": self.language_name,
                    "is_dependency": False,
                }
                calls.append(call_data)
                if commonjs is None or not call_node:
                    continue
                callee = call_node.child_by_field_name('function') or call_node.child_by_field_name('constructor')
                target = commonjs.require_target(callee)
                if target:
                    call_data["require_target"] = target
                # `require('./routes')(app)` also calls what it loads.
                target = commonjs.require_target(call_node) if name == 'require' else None
                outer = call_node.parent
                if target and outer.type == 'call_expression' and outer.child_by_field_name('function') == call_node:
                    calls.append({
                        **call_data,
                        "full_name": self._get_node_text(outer),
                        "args": [
                            self._get_node_text(arg)
                            for arg in outer.child_by_field_name('arguments').named_children
                            if arg.type != 'comment'
                        ],
                        "require_target": target,
                    })
        return calls


    def _binding_nodes(self, pattern):
        """Only declaration targets; keys/default expressions are not bindings."""
        if pattern is None:
            return
        if pattern.type in ('identifier', 'shorthand_property_identifier_pattern'):
            yield pattern
        elif pattern.type == 'pair_pattern':
            yield from self._binding_nodes(pattern.child_by_field_name('value'))
        elif pattern.type in ('assignment_pattern', 'object_assignment_pattern'):
            yield from self._binding_nodes(pattern.child_by_field_name('left'))
        elif pattern.type in ('object_pattern', 'array_pattern', 'rest_pattern', 'rest_element'):
            for child in pattern.named_children:
                yield from self._binding_nodes(child)

    def _find_variables(self, root_node):
        variables = []
        for var_node, capture in execute_query(self.language, JS_QUERIES['variables'], root_node):
            if capture != 'variable':
                continue
            value_node = var_node.child_by_field_name('value')
            if value_node is not None and ('function' in value_node.type or 'arrow' in value_node.type):
                continue
            value = None
            if value_node is not None:
                callee = value_node.child_by_field_name('function') if value_node.type == 'call_expression' else None
                value = self._get_node_text(callee if callee is not None else value_node)
            for node in self._binding_nodes(var_node.child_by_field_name('name')):
                context, context_type, _ = self._get_parent_context(node)
                variables.append({
                    "name": self._get_node_text(node),
                    "line_number": node.start_point[0] + 1,
                    "value": value,
                    "type": None,
                    "context": context,
                    "class_context": context if context_type in _CLASS_NODE_TYPES else None,
                    "lang": self.language_name,
                    "is_dependency": False,
                })
        return variables

    def _find_react_components(self, root_node):
        """Find React components in JavaScript/JSX files."""
        components = []
        # Similar logic to typescriptjsx but for JS
        query_strings = [
            '(class_declaration name: (identifier) @name)',
            '(variable_declarator name: (identifier) @name value: (arrow_function) @fn)',
            '(variable_declarator name: (identifier) @name value: (function_expression) @fn)',
            '(function_declaration name: (identifier) @name)',
        ]
        
        # We only treat it as a component if it's in a .jsx file or contains JSX
        # For simplicity, if we find JSX elements in the file, we're more likely to treat these as components
        has_jsx = len(execute_query(self.language, JS_QUERIES['jsx_elements'], root_node)) > 0
        
        if not has_jsx:
            return []

        for query_str in query_strings:
            for node, capture_name in execute_query(self.language, query_str, root_node):
                if capture_name == 'name':
                    name = self._get_node_text(node)
                    # React components usually start with uppercase
                    if name and name[0].isupper():
                        components.append({
                            "name": name,
                            "line_number": node.start_point[0] + 1,
                            "type": "component",
                            "lang": self.language_name,
                        })
        return components


def pre_scan_javascript(files: list[Path], parser_wrapper) -> dict:
    """Scans JavaScript files to create a map of class/function names to their file paths."""
    imports_map = {}
    query_str = """
        (class_declaration name: (identifier) @name)
        (function_declaration name: (identifier) @name)
        (generator_function_declaration name: (identifier) @name)
        (variable_declarator name: (identifier) @name value: (generator_function))
        (variable_declarator name: (identifier) @name value: (function_expression))
        (variable_declarator name: (identifier) @name value: (arrow_function))
        (variable_declarator name: (identifier) @name value: (class))
        (method_definition name: (property_identifier) @name)
        (assignment_expression
            left: (member_expression 
                property: (property_identifier) @name
            )
            right: (function_expression)
        )
        (assignment_expression
            left: (member_expression 
                property: (property_identifier) @name
            )
            right: (arrow_function)
        )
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
            for name, _, _ in wails_property_functions(tree.root_node):
                imports_map.setdefault(name, []).append(path.resolve().as_posix())
        except Exception as e:
            warning_logger(f"Tree-sitter pre-scan failed for {path}: {e}")
    return imports_map
