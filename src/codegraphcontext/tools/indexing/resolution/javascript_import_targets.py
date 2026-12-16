"""Resolve ES module bindings within the indexed repository.

Module lookup is restricted to indexed files; package imports are external.
Export traversal is bounded and never falls back to a global namesake.
"""

from pathlib import Path
import re

from ...languages.js_reexports import binding_imports
from .python_import_targets import External, Found, Unresolved, _resolved_posix

JS_LANGS = frozenset({"javascript", "typescript", "tsx"})
SFC_LANGS = frozenset({"vue", "svelte"})
EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")


class JavascriptImportTargets:
    def __init__(self, files):
        self.files = {
            _resolved_posix(f["path"]): f for f in files if f.get("lang") in JS_LANGS | SFC_LANGS
        }
        self.surfaces = {}
        self.bindings = {}

    def module(self, importer, source):
        if not source or not source.startswith("."):
            return None
        stem = Path(importer).parent / source
        candidates = [stem]
        if self.files.get(_resolved_posix(importer), {}).get("lang") in {"typescript", "tsx"} and stem.suffix in (".js", ".jsx", ".mjs", ".cjs"):
            # TS commonly spells the emitted extension in a source import.
            substitutions = {".js": (".ts", ".tsx", ".d.ts"), ".jsx": (".tsx", ".d.ts"),
                             ".mjs": (".mts", ".d.mts"), ".cjs": (".cts", ".d.cts")}
            candidates = [stem.with_suffix(ext) for ext in substitutions[stem.suffix]] + candidates
        if stem.suffix not in EXTENSIONS:
            # extensionless, or a dotted stem such as `./user.service`
            candidates += [Path(str(stem) + ext) for ext in EXTENSIONS]
            candidates += [stem / ("index" + ext) for ext in EXTENSIONS]
        hits = [
            _resolved_posix(p) for p in candidates if _resolved_posix(p) in self.files
        ]
        return hits[0] if hits else None

    def surface(self, path):
        if path in self.surfaces:
            return self.surfaces[path]
        from ....utils.tree_sitter_manager import get_tree_sitter_manager

        fd = self.files[path]
        if fd.get("lang") in SFC_LANGS:
            # The generated component export has no explicit declaration node.
            # Keep its file dependency without inventing a class/function.
            self.surfaces[path] = ({}, {}, [])
            return self.surfaces[path]
        parser = get_tree_sitter_manager().create_parser(fd["lang"])
        try:
            source = Path(path).read_bytes()
        except OSError:
            self.surfaces[path] = ({}, {}, [])
            return self.surfaces[path]
        root = parser.parse(source).root_node
        from .javascript_bindings import collect_bindings
        self.bindings[path] = collect_bindings(path, root)

        def text(n):
            return source[n.start_byte : n.end_byte].decode("utf8") if n else ""

        definitions, exports, stars = {}, {}, []
        for node in root.named_children:
            declaration = (
                node.child_by_field_name("declaration")
                if node.type == "export_statement"
                else node
            )
            if declaration and declaration.type in (
                "class_declaration",
                "abstract_class_declaration",
                "interface_declaration",
                "function_declaration",
                "generator_function_declaration",
                "function_signature",
            ):
                name = text(declaration.child_by_field_name("name"))
                if name:
                    definitions[name] = Found(
                        path,
                        name,
                        (
                            "Interface"
                            if declaration.type == "interface_declaration"
                            else "Function" if declaration.type in {"function_declaration", "generator_function_declaration", "function_signature"}
                            else "Class"
                        ),
                        declaration.start_point[0] + 1,
                    )
            if declaration and declaration.type in (
                "lexical_declaration",
                "variable_declaration",
            ):
                for variable in declaration.named_children:
                    if variable.type != "variable_declarator":
                        continue
                    value = variable.child_by_field_name("value")
                    name = text(variable.child_by_field_name("name"))
                    if value and name and variable.child_by_field_name("name").type == "identifier":
                        label = ("Class" if value.type in {"class", "class_expression"} else
                                 "Function" if value.type in {"arrow_function", "function_expression", "generator_function"} else "Variable")
                        definitions[name] = Found(
                            path, name, label, (value if label in {"Function", "Class"} else variable).start_point[0] + 1
                        )
                        if node.type == "export_statement":
                            exports[name] = (None, name)
            if node.type != "export_statement":
                continue
            source_node = node.child_by_field_name("source")
            specifier = text(source_node).strip("\"'") if source_node else None
            is_default = any(c.type == "default" for c in node.children)
            if declaration and declaration.type in (
                "class_declaration",
                "abstract_class_declaration",
                "interface_declaration",
                "function_declaration",
                "generator_function_declaration",
                "function_signature",
            ):
                name = text(declaration.child_by_field_name("name"))
                if name:
                    exports["default" if is_default else name] = (None, name)
            value = node.child_by_field_name("value")
            if is_default and value and value.type == "identifier":
                exports["default"] = (None, text(value))
            clause = next(
                (c for c in node.named_children if c.type == "export_clause"), None
            )
            if clause:
                for entry in clause.named_children:
                    if entry.type == "export_specifier":
                        original = text(entry.child_by_field_name("name"))
                        exported = text(entry.child_by_field_name("alias")) or original
                        exports[exported] = (specifier, original)
            elif specifier and any(c.type == "*" for c in node.children):
                stars.append(specifier)
        self.surfaces[path] = definitions, exports, stars
        return self.surfaces[path]

    def local(self, path, name, seen):
        definitions, _, _ = self.surface(path)
        if name in definitions:
            return definitions[name]
        parts = name.split(".")
        imports = [
            i
            for i in binding_imports(self.files[path])
            if (i.get("alias") or i.get("name")) == parts[0]
        ]
        if not imports and len(parts) == 1 and any(
            item.get("name") == name
            for key in ("classes", "interfaces")
            for item in self.files[path].get(key) or ()
        ):
            # A class nested in a namespace, function or `declare` block of this
            # file: the surface only sees top-level statements.
            return Found(path, name)
        if len(imports) != 1:
            return Unresolved(name)
        imp = imports[0]
        if imp.get("name") == imp.get("source"):
            # CommonJS `require` binding: not resolved; keep the declared name.
            return Unresolved(name)
        original = parts[1] if imp["name"] == "*" and len(parts) == 2 else imp["name"]
        if len(parts) > 1 and imp["name"] != "*":
            return Unresolved(name)
        module = self.module(path, imp.get("source"))
        return self.export(module, original, seen) if module else External(original)

    def export(self, path, name, seen):
        key = path, name
        if key in seen or len(seen) >= 32:
            return Unresolved(name)
        seen = seen | {key}
        _, exports, stars = self.surface(path)
        if name in exports:
            source, original = exports[name]
            if source is None:
                return self.local(path, original, seen)
            module = self.module(path, source)
            return self.export(module, original, seen) if module else External(original)
        hits = []
        if name != "default":
            for source in stars:
                module = self.module(path, source)
                if module:
                    target = self.export(module, name, seen)
                    if isinstance(target, Found) and target not in hits:
                        hits.append(target)
                else:
                    return Unresolved(name)
        return hits[0] if len(hits) == 1 else Unresolved(name)

    def resolve(self, file_data, base):
        path = _resolved_posix(file_data["path"])
        target = self.local(path, base, set())
        # This entry point is the inheritance resolver. A local variable or a
        # callable export is not an indexed class, even if it has that name.
        return Unresolved(base) if isinstance(target, Found) and target.label not in {None, "Class", "Interface"} else target

    def import_links(self):
        """Derived file and definition links, without external-name fallback."""
        file_links, symbol_links = [], []
        for path, fd in self.files.items():
            for imp in fd.get("imports") or ():
                source = imp.get("source")
                module = self.module(path, source)
                if not module:
                    continue
                name = imp.get("name") or source
                row = dict(source_path=path, line_number=imp.get("line_number") or 0,
                           imported_name=name, alias=imp.get("alias") or "", lang=fd["lang"])
                file_links.append(dict(row, target_path=module))
                # require() and namespace bindings identify modules, not a
                # same-named declaration. CommonJS export evaluation is separate.
                if name in {source, "*"}:
                    continue
                target = self.export(module, name, set())
                if isinstance(target, Found) and target.line is not None:
                    symbol_links.append(dict(row, target_path=target.path, target_name=target.name,
                                             target_label=target.label, target_line=target.line,
                                             target_occurrence_index=0))
        return file_links, symbol_links

    def resolve_call(self, fd, call):
        expression = call.get('callee_expression') or ''
        match = re.fullmatch(r'([A-Za-z_$][\w$]*)(?:\.([A-Za-z_$][\w$]*))?', expression)
        if not match or fd.get('lang') not in JS_LANGS:
            return None
        head, member = match.groups()
        # Re-exports create no local binding, so they must not resolve a bare
        # call -- only binding import records can (#1973).
        imports = [i for i in binding_imports(fd) if (i.get('alias') or i.get('name')) == head]
        if not imports:
            return None
        path = _resolved_posix(fd['path'])
        self.surface(path)
        offset = call.get('callee_offset')
        if offset is None:
            return None  # partial/legacy metadata cannot establish lexical scope
        shadows = [b for b in self.bindings.get(path, []) if b[0] == head and b[1] <= offset < b[2]]
        if shadows:
            nearest = min(shadows, key=lambda b: b[2]-b[1])
            return Unresolved(head) if member else nearest[3]
        if len(imports) != 1:
            return Unresolved(head)
        imp = imports[0]
        name = imp.get('name')
        if member:
            if name != '*' and name != imp.get('source'):
                return None  # imported class/object member: typed resolver handles it
            name = member
        elif name in {'*', imp.get('source')}:
            return Unresolved(head)  # module objects are not callable declarations
        module = self.module(path, imp.get('source'))
        return self.export(module, name, set()) if module else External(name)
