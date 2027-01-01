# src/codegraphcontext/tools/languages/typescript.py
from pathlib import Path
from typing import Dict
from codegraphcontext.utils.debug_log import debug_log, info_logger, error_logger, warning_logger, debug_logger
from codegraphcontext.utils.tree_sitter_manager import execute_query
from .js_dynamic_imports import extract_dynamic_import_call, extract_dynamic_import_record
from .js_reexports import extract_reexports
from .js_module_scope import module_scope_names, nested_function_scopes, rebound_import_scopes
from .js_wails_functions import names_of_lists, wails_property_functions

TS_QUERIES = {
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

        (parenthesized_expression [(arrow_function) (function_expression)] @cast_function)

        (method_definition
            name: (property_identifier) @name
            parameters: (formal_parameters) @params
        ) @function_node
        (abstract_method_signature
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
    """,
    "classes": """
        (class_declaration) @class
        (abstract_class_declaration) @class
        (class) @class
    """,
    "interfaces": """
        (interface_declaration
            name: (type_identifier) @name
        ) @interface_node
    """,
    "type_aliases": """
        (type_alias_declaration
            name: (type_identifier) @name
        ) @type_alias_node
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
        (call_expression function: (await_expression (identifier) @name))
        (call_expression function: (member_expression property: (property_identifier) @name))
        (call_expression function: (parenthesized_expression (as_expression . (identifier) @name)))
        (call_expression function: (await_expression
            (member_expression property: (property_identifier) @name)))
        (new_expression constructor: (identifier) @name)
        (new_expression constructor: (member_expression property: (property_identifier) @name))
    """,
    "variables": """
        (variable_declarator) @variable
    """,
    "docstrings": """
        (comment) @docstring_comment
    """,
}

def is_typescript_file(path: Path) -> bool:
    return path.suffix in {".ts", ".tsx", ".d.ts"}

_CASTS = ("as_expression", "satisfies_expression")


def _outside_cast(function):
    """What holds *function*, without a cast around it: the declarator in `const f = ((…) => …) as Type`."""
    holder = function.parent
    if holder and holder.type == "parenthesized_expression" and holder.parent and holder.parent.type in _CASTS:
        while holder.type == "parenthesized_expression" or holder.type in _CASTS:
            holder = holder.parent
    return holder


class TypescriptTreeSitterParser:
    """A TypeScript-specific parser using tree-sitter, encapsulating language-specific logic."""

    def __init__(self, generic_parser_wrapper):
        self.generic_parser_wrapper = generic_parser_wrapper
        self.language_name = generic_parser_wrapper.language_name
        self.language = generic_parser_wrapper.language
        self.parser = generic_parser_wrapper.parser

    def _get_node_text(self, node) -> str:
        return node.text.decode('utf-8')

    def _get_parent_context(self, node, types=('function_declaration', 'generator_function_declaration', 'generator_function', 'class_declaration', 'abstract_class_declaration', 'method_definition', 'abstract_method_signature', 'function_expression', 'arrow_function')):
        curr = node.parent
        while curr:
            if curr.type in types:
                name_node = curr.child_by_field_name('name')
                if not name_node and curr.type in ('function_expression', 'arrow_function', 'generator_function'):
                    holder = _outside_cast(curr)
                    # Try to find name from variable declaration
                    if holder and holder.type == 'variable_declarator':
                        name_node = holder.child_by_field_name('name')
                    elif holder and holder.type == 'assignment_expression':
                        left = holder.child_by_field_name('left')
                        if left and left.type == 'member_expression':
                            name_node = left.child_by_field_name('property') or left
                        else:
                            name_node = left
                    elif holder and holder.type == 'pair': # property: function
                        name_node = holder.child_by_field_name('key')
                    elif holder and holder.type in ('public_field_definition', 'field_definition', 'property_definition'):
                        name_node = holder.child_by_field_name('name') or holder.child_by_field_name('property')

                if name_node:
                    name_text = self._get_node_text(name_node)
                    if name_text:
                        return name_text, curr.type, curr.start_point[0] + 1
            curr = curr.parent
        return None, None, None

    def _calculate_complexity(self, node):
        from codegraphcontext.tools.indexing.constants import MAX_AST_DEPTH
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
        return None

    def _same_node(self, left, right) -> bool:
        return (
            left.start_byte == right.start_byte
            and left.end_byte == right.end_byte
            and left.type == right.type
        )

    def _collect_preceding_decorators(self, node) -> list:
        """Collect decorator siblings immediately before a class or method node."""
        parent = node.parent
        if not parent:
            return []
        decorators = []
        for child in parent.children:
            if self._same_node(child, node):
                return decorators
            if child.type == "decorator":
                decorators.append(self._get_node_text(child))
            elif child.type in ("export", "default", "async", "comment"):
                continue
            else:
                decorators = []
        return []

    def parse(self, path: Path, is_dependency: bool = False, index_source: bool = False) -> Dict:
        self.index_source = index_source
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                source_code = f.read()
            tree = self.parser.parse(bytes(source_code, "utf8"))
            root_node = tree.root_node

            functions = self._find_functions(root_node)
            classes = self._find_classes(root_node)
            interfaces = self._find_interfaces(root_node)
            type_aliases = self._find_type_aliases(root_node)
            imports = self._find_imports(root_node)
            function_calls = self._find_calls(root_node)
            variables = self._find_variables(root_node)

            return {
                "path": str(path),
                "functions": functions,
                "classes": classes,
                "interfaces": interfaces,
                "type_aliases": type_aliases,
                "variables": variables,
                "imports": imports,
                "function_calls": function_calls,
                "module_scope_names": module_scope_names(root_node),
                "nested_function_scopes": nested_function_scopes(root_node),
                "rebound_import_scopes": rebound_import_scopes(root_node, names_of_lists(root_node)),
                "is_dependency": is_dependency,
                "lang": self.language_name,
            }
        except Exception as e:
            error_logger(f"Failed to parse TypeScript file {path}: {e}")
            return {"path": str(path), "error": str(e)}


    def _find_functions(self, root_node):
        functions = []
        query_str = TS_QUERIES['functions']
        def _fn_for_name(name_node):
            current = name_node.parent
            while current:
                if current.type in ('function_declaration', 'generator_function_declaration', 'generator_function', 'function', 'arrow_function', 'method_definition', 'abstract_method_signature', 'function_expression'):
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
                if current.type in ('function_declaration', 'generator_function_declaration', 'generator_function', 'function', 'arrow_function', 'method_definition', 'abstract_method_signature', 'function_expression'):
                    return current
                current = current.parent
            return None
        def _key(n):
            return (n.start_byte, n.end_byte, n.type)
        captures_by_function = {}
        def _bucket_for(node):
            fid = _key(node)
            return captures_by_function.setdefault(fid, {
                'node': node, 'name': None, 'params': None, 'single_param': None
            })
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'function_node':
                _bucket_for(node)
            elif capture_name == 'cast_function':
                holder = _outside_cast(node)
                declared = holder.child_by_field_name('name') if holder.type == 'variable_declarator' else None
                if declared and declared.type == 'identifier':
                    b = _bucket_for(node)
                    b['name'] = self._get_node_text(declared)
                    b['params'] = node.child_by_field_name('parameters')
                    b['single_param'] = node.child_by_field_name('parameter')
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
        for _, data in captures_by_function.items():
            func_node = data['node']
            name = data.get('name')
            if not name and func_node.type in ('method_definition', 'abstract_method_signature'):
                nm = func_node.child_by_field_name('name')
                if nm:
                    name = self._get_node_text(nm)
            if not name:
                continue
            args = []
            if data.get('params'):
                args = self._extract_parameters(data['params'])
            elif data.get('single_param'):
                args = [self._get_node_text(data['single_param'])]
            context, context_type, _ = self._get_parent_context(func_node)
            class_context = context if context_type in ('class_declaration', 'abstract_class_declaration') else None
            docstring = None
            decorators = self._collect_preceding_decorators(func_node)
            func_data = {
                "name": name,
                "line_number": func_node.start_point[0] + 1,
                "end_line": func_node.end_point[0] + 1,
                "args": args,
                "cyclomatic_complexity": self._calculate_complexity(func_node),
                "context": context,
                "context_type": context_type,
                "class_context": class_context,
                "decorators": decorators,
                "lang": self.language_name,
                "is_dependency": False,
            }

            if data.get('object') is not None:
                func_data["object"] = data['object']  # which it is called through, `backend` in `backend.login()`

            if self.index_source:
                func_data["source"] = self._get_node_text(func_node)
                func_data["docstring"] = docstring
            functions.append(func_data)
        return functions

    def _extract_parameters(self, params_node):
        params = []
        if params_node.type == 'formal_parameters':
            for child in params_node.children:
                if child.type == 'identifier':
                    params.append(self._get_node_text(child))
                elif child.type == 'required_parameter':
                    # required_parameter -> pattern (identifier) + type_annotation
                    pattern = child.child_by_field_name('pattern')
                    if pattern:
                         params.append(self._get_node_text(pattern))
                    else:
                        # Fallback: first child that is an identifier or pattern
                        for sub in child.children:
                            if sub.type in ('identifier', 'object_pattern', 'array_pattern'):
                                params.append(self._get_node_text(sub))
                                break
                elif child.type == 'optional_parameter':
                    pattern = child.child_by_field_name('pattern')
                    if pattern:
                         params.append(self._get_node_text(pattern))
                elif child.type == 'assignment_pattern':
                    left_child = child.child_by_field_name('left')
                    if left_child and left_child.type == 'identifier':
                        params.append(self._get_node_text(left_child))
                elif child.type == 'rest_pattern':
                    argument = child.child_by_field_name('argument')
                    if argument and argument.type == 'identifier':
                        params.append(f"...{self._get_node_text(argument)}")
        return params

    def _find_classes(self, root_node):
        classes = []
        query_str = TS_QUERIES['classes']
        for class_node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'class':
                name_node = class_node.child_by_field_name('name')
                if not name_node: continue
                name = self._get_node_text(name_node)
                bases = []
                heritage_node = next((child for child in class_node.children if child.type == 'class_heritage'), None)
                if heritage_node:
                    for child in heritage_node.children:
                        if child.type == 'extends_clause':
                            # extends_clause -> extends identifier
                            for sub in child.children:
                                if sub.type in ('identifier', 'type_identifier', 'member_expression'):
                                    bases.append(self._get_node_text(sub))
                        elif child.type == 'implements_clause':
                            # implements_clause -> implements identifier, identifier...
                            for sub in child.children:
                                if sub.type in ('identifier', 'type_identifier', 'member_expression'):
                                    bases.append(self._get_node_text(sub))
                class_data = {
                    "name": name,
                    "line_number": class_node.start_point[0] + 1,
                    "end_line": class_node.end_point[0] + 1,
                    "bases": bases,
                    "context": None,
                    "decorators": self._collect_preceding_decorators(class_node),
                    "lang": self.language_name,
                    "is_dependency": False,
                }
                if self.index_source:
                    class_data["source"] = self._get_node_text(class_node)
                    class_data["docstring"] = self._get_docstring(class_node)
                classes.append(class_data)
        return classes
    
    def _find_interfaces(self, root_node):
        interfaces = []
        query_str = TS_QUERIES['interfaces']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'interface_node':
                name_node = node.child_by_field_name('name')
                if not name_node: continue
                
                name = self._get_node_text(name_node)
                interface_data = {
                    "name": name,
                    "line_number": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
                if self.index_source:
                    interface_data["source"] = self._get_node_text(node)
                interfaces.append(interface_data)
        return interfaces

    def _find_type_aliases(self, root_node):
        type_aliases = []
        query_str = TS_QUERIES['type_aliases']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name == 'type_alias_node':
                name_node = node.child_by_field_name('name')
                if not name_node: continue

                name = self._get_node_text(name_node)
                type_alias_data = {
                    "name": name,
                    "line_number": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
                if self.index_source:
                    type_alias_data["source"] = self._get_node_text(node)
                type_aliases.append(type_alias_data)
        return type_aliases

    def _find_imports(self, root_node):
        imports = []
        query_str = TS_QUERIES['imports']
        for node, capture_name in execute_query(self.language, query_str, root_node):
            if capture_name != 'import':
                continue
            line_number = node.start_point[0] + 1
            if node.type == 'export_statement':
                imports.extend(extract_reexports(node, self.language_name))
            elif node.type == 'import_statement':
                # Import-equals keeps its source inside import_require_clause,
                # rather than on import_statement like an ES import (#1845).
                require_clause = next(
                    (c for c in node.named_children if c.type == 'import_require_clause'), None
                )
                if require_clause:
                    source_node = require_clause.child_by_field_name('source')
                    alias_node = next(
                        (c for c in require_clause.named_children if c.type == 'identifier'), None
                    )
                    if source_node and source_node.type == 'string' and alias_node:
                        source = self._get_node_text(source_node).strip('\'"')
                        imports.append({'name': source, 'source': source,
                                        'alias': self._get_node_text(alias_node),
                                        'line_number': line_number, 'lang': self.language_name})
                    continue
                source_node = node.child_by_field_name('source')
                if not source_node:
                    # Incomplete imports are normal while a watcher is active.
                    continue
                source = self._get_node_text(source_node).strip('\'"')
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
            elif node.type == 'call_expression':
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

    def _find_calls(self, root_node):
        calls = []
        query_str = TS_QUERIES['calls']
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
                awaited = None
                if call_node:
                    func_node = call_node.child_by_field_name('function')
                    if func_node and func_node.type == 'import':
                        continue
                    # tree-sitter-typescript reads `await f<T>(x)` as a call whose
                    # function is `await f`; the call is to `f`.
                    if func_node and func_node.type == 'await_expression':
                        awaited = func_node.named_children[0]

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

                full_name = self._get_node_text(call_node) if call_node else name
                if awaited:
                    full_name = call_node.text[awaited.start_byte - call_node.start_byte:].decode('utf-8')
                elif node.parent.type == 'as_expression':  # `(load as Loader)(x)`
                    full_name = name + call_node.text[func_node.end_byte - call_node.start_byte:].decode('utf-8')
                call_data = {
                    "name": name,
                    "full_name": full_name,
                    "line_number": node.start_point[0] + 1,
                    "args": args,
                    "inferred_obj_type": None,
                    "context": self._get_parent_context(node),
                    "class_context": self._get_parent_context(node, types=('class_declaration', 'abstract_class_declaration')),
                    "lang": self.language_name,
                    "is_dependency": False,
                }
                calls.append(call_data)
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
        for var_node, capture in execute_query(self.language, TS_QUERIES['variables'], root_node):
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
                    "class_context": context if context_type in ('class_declaration', 'abstract_class_declaration') else None,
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
        has_jsx = len(execute_query(self.language, TS_QUERIES['jsx_elements'], root_node)) > 0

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



def pre_scan_typescript(files: list[Path], parser_wrapper) -> dict:
    """Scans TypeScript files to create a map of class/function names to their file paths."""
    imports_map = {}
    
    # Simplified queries that capture the parent nodes, then extract names manually
    query_strings = [
        "(class_declaration) @class",
        "(abstract_class_declaration) @class",
        "(function_declaration) @function",
        "(generator_function_declaration) @function",
        "(variable_declarator) @var_decl",
        "(method_definition) @method",
        "(interface_declaration) @interface",
        "(type_alias_declaration) @type_alias",
    ]
    
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                source_code = f.read()
                tree = parser_wrapper.parser.parse(bytes(source_code, "utf8"))
            
            for name, _, _ in wails_property_functions(tree.root_node):
                paths = imports_map.setdefault(name, [])
                if path.resolve().as_posix() not in paths:
                    paths.append(path.resolve().as_posix())

            # Run each query separately
            for query_str in query_strings:
                try:
                    
                    for node, capture_name in execute_query(parser_wrapper.language, query_str, tree.root_node):
                        name = None
                        
                        # Extract name based on node type
                        if capture_name == 'class':
                            name_node = node.child_by_field_name('name')
                            if name_node:
                                name = name_node.text.decode('utf-8')
                        
                        elif capture_name == 'function':
                            name_node = node.child_by_field_name('name')
                            if name_node:
                                name = name_node.text.decode('utf-8')
                        
                        elif capture_name == 'var_decl':
                            # Check if it's a function or arrow function
                            name_node = node.child_by_field_name('name')
                            value_node = node.child_by_field_name('value')
                            if name_node and value_node:
                                while value_node.type in ('parenthesized_expression', *_CASTS) and value_node.named_children:
                                    value_node = value_node.named_children[0]
                                if value_node.type in ('function', 'function_expression', 'arrow_function', 'generator_function'):
                                    name = name_node.text.decode('utf-8')
                        
                        elif capture_name == 'method':
                            name_node = node.child_by_field_name('name')
                            if name_node:
                                name = name_node.text.decode('utf-8')
                        
                        elif capture_name == 'interface':
                            name_node = node.child_by_field_name('name')
                            if name_node:
                                name = name_node.text.decode('utf-8')
                        
                        elif capture_name == 'type_alias':
                            name_node = node.child_by_field_name('name')
                            if name_node:
                                name = name_node.text.decode('utf-8')
                        
                        # Add to imports map if we found a name
                        if name:
                            if name not in imports_map:
                                imports_map[name] = []
                            file_path_str = path.resolve().as_posix()
                            if file_path_str not in imports_map[name]:
                                imports_map[name].append(file_path_str)
                                
                except Exception as query_error:
                    warning_logger(f"Query failed for pattern '{query_str}': {query_error}")
                    
        except Exception as e:
            warning_logger(f"Tree-sitter pre-scan failed for {path}: {e}")
    
    return imports_map
