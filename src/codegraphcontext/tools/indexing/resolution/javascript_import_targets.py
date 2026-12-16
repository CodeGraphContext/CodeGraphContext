"""Resolve ES module class bindings within the indexed repository.

Module lookup is restricted to indexed files; package imports are external.
Export traversal is bounded and never falls back to a global namesake.
"""

from pathlib import Path

from ...languages.js_reexports import binding_imports
from .python_import_targets import External, Found, Unresolved, _resolved_posix

JS_LANGS = frozenset({"javascript", "typescript", "tsx"})
EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")


class JavascriptImportTargets:
    def __init__(self, files):
        self.files = {
            _resolved_posix(f["path"]): f for f in files if f.get("lang") in JS_LANGS
        }
        self.surfaces = {}

    def module(self, importer, source):
        if not source or not source.startswith("."):
            return None
        stem = Path(importer).parent / source
        candidates = [stem]
        if stem.suffix in (".js", ".jsx", ".mjs", ".cjs"):
            # TS commonly spells the emitted extension in a source import.
            candidates += [
                stem.with_suffix(ext) for ext in (".ts", ".tsx", ".mts", ".cts")
            ]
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
        parser = get_tree_sitter_manager().create_parser(fd["lang"])
        try:
            source = Path(path).read_bytes()
        except OSError:
            self.surfaces[path] = ({}, {}, [])
            return self.surfaces[path]
        root = parser.parse(source).root_node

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
            ):
                name = text(declaration.child_by_field_name("name"))
                if name:
                    definitions[name] = Found(
                        path,
                        name,
                        (
                            "Interface"
                            if declaration.type == "interface_declaration"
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
                    if value and value.type in ("class", "class_expression") and name:
                        definitions[name] = Found(
                            path, name, "Class", value.start_point[0] + 1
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
        return self.local(path, base, set())
