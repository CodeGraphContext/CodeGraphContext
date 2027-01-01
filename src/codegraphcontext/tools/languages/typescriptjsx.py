# src/codegraphcontext/tools/languages/typescriptjsx.py
from pathlib import Path

from typing import Dict, Any
from codegraphcontext.utils.debug_log import warning_logger
from codegraphcontext.utils.tree_sitter_manager import execute_query
from .typescript import TypescriptTreeSitterParser, pre_scan_typescript  # noqa: F401  the same for .tsx
from .js_module_scope import module_scope_names, nested_function_scopes, rebound_import_scopes
from .js_wails_functions import names_of_lists

class TypescriptJSXTreeSitterParser(TypescriptTreeSitterParser):
    """
    A parser for TypeScript JSX (.tsx) files. 
    """
    def __init__(self, generic_parser_wrapper):
        super().__init__(generic_parser_wrapper)
        self.language_name = 'typescript'
        self.jsx_enabled = True 
    def parse(self, path: Path, is_dependency: bool = False, index_source: bool = False) -> Dict[str, Any]:
        """
        Parse a .tsx file, reusing TypeScript logic and ensuring JSX nodes are handled.
        Indexes components, functions, imports, and exports.
        """
        self.index_source = index_source
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            source_code = f.read()
        tree = self.parser.parse(bytes(source_code, "utf8"))
        root_node = tree.root_node

        # Reuse TypeScript logic for functions, classes, interfaces, type aliases, imports, calls, variables
        functions = self._find_functions(root_node)
        classes = self._find_classes(root_node)
        interfaces = self._find_interfaces(root_node)
        type_aliases = self._find_type_aliases(root_node)
        imports = self._find_imports(root_node)
        function_calls = self._find_calls(root_node)
        variables = self._find_variables(root_node)

        # Index React components (function and class components)
        components = self._find_react_components(root_node)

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
            "components": components,
            "is_dependency": is_dependency,
            "lang": self.language_name,
        }

    def _find_react_components(self, root_node):
        """
        Find React components in .tsx files (function and class components).
        """
        components = []
        # Function components: exported arrow/function assigned to const, returning JSX
        # Class components: class extending React.Component or React.PureComponent
        # This is a simplified query, can be extended for more cases
        query_strings = [
            '(class_declaration name: (type_identifier) @name)',
            '(variable_declarator name: (identifier) @name value: (arrow_function) @fn)',
            '(variable_declarator name: (identifier) @name value: (function_expression) @fn)',
            '(function_declaration name: (identifier) @name)',
        ]
        for query_str in query_strings:
            for node, capture_name in execute_query(self.language, query_str, root_node):
                if capture_name == 'name':
                    if not self._is_react_component(node.parent):
                        continue
                    name = node.text.decode('utf-8')
                    line_number = node.start_point[0] + 1
                    component_data = {
                        "name": name,
                        "line_number": line_number,
                        "type": "component",
                        "lang": self.language_name,
                    }

                    if self.index_source:
                        # Assuming node is the name node, we might want the parent declaration node for source
                        # The query captures 'name', so node is the identifier.
                        # We need the parent node.
                        # (class_declaration ... name: (identifier) @name) -> parent is class_declaration
                        # (variable_declarator name: (identifier) @name ...) -> parent is variable_declarator
                        # (function_declaration name: (identifier) @name) -> parent is function_declaration
                        parent = node.parent
                        component_data["source"] = parent.text.decode('utf-8')

                    components.append(component_data)
        return components

    def _is_react_component(self, declaration):
        """Require JSX return evidence or a React component base, not just a name."""
        function_types = {'function_declaration', 'function_expression', 'arrow_function', 'method_definition'}

        def returns_jsx(function):
            body = function.child_by_field_name('body')
            if body is None:
                return False
            if body.type in ('jsx_element', 'jsx_self_closing_element', 'jsx_fragment'):
                return True
            stack = [body]
            while stack:
                node = stack.pop()
                if node.type in function_types or node.type in ('class', 'class_declaration'):
                    continue
                if node.type == 'return_statement':
                    values = list(node.named_children)
                    while values:
                        value = values.pop()
                        if value.type in ('jsx_element', 'jsx_self_closing_element', 'jsx_fragment'):
                            return True
                        if value.type not in function_types:
                            values.extend(value.named_children)
                    continue
                stack.extend(node.named_children)
            return False

        if declaration.type == 'class_declaration':
            heritage = next((n for n in declaration.named_children if n.type == 'class_heritage'), None)
            if heritage is not None:
                for clause in heritage.named_children:
                    base = clause.child_by_field_name('value')
                    if base is not None and self._get_node_text(base) in (
                        'Component', 'PureComponent', 'React.Component', 'React.PureComponent'
                    ):
                        return True
            body = declaration.child_by_field_name('body')
            return body is not None and any(
                n.type == 'method_definition' and n.child_by_field_name('name') is not None
                and self._get_node_text(n.child_by_field_name('name')) == 'render' and returns_jsx(n)
                for n in body.named_children
            )
        function = declaration.child_by_field_name('value') if declaration.type == 'variable_declarator' else declaration
        return function is not None and returns_jsx(function)
