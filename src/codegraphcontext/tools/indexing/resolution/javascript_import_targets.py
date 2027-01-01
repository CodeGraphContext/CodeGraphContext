"""Resolve ES module bindings (classes and called functions) within the indexed repository.

Module lookup is restricted to indexed files; other package imports are external.
A non-relative specifier is mapped through the nearest tsconfig.json or
jsconfig.json (`compilerOptions.paths`, `baseUrl`), as the TypeScript compiler
and bundlers do, else it may name a package of the repository that the importer
depends on. It is accepted only when it lands on an indexed file.
Export traversal is bounded and never falls back to a global namesake.
"""

import json
import os
import re
from functools import lru_cache
from pathlib import Path

from ....utils.jsonc import strip_jsonc
from ...languages.js_module_scope import Declarations, declared_names
from ...languages.js_reexports import binding_imports
from ...languages.sfc_common import _find_script_blocks, _script_content_and_offset, _script_lang
from .js_markup import code_in_markup, shows_script
from .python_import_targets import External, Found, Unresolved, _resolved_posix

JS_LANGS = frozenset({"javascript", "typescript", "tsx"})
# with the single-file components whose scripts are JavaScript or TypeScript
JS_FAMILY = JS_LANGS | {"vue", "svelte"}
EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_KINDS = (".native", ".ios", ".android", ".web")
_FUNCTIONS = ("function_declaration", "generator_function_declaration")
# `bun:test`, `astro:content`, `https://...`, and the modules SvelteKit makes
_NO_FILE = re.compile(r"[a-z][\w+.-]*:|\$(?:app|env)(?:/|$)|\$service-worker$")
_CONFIG_NAMES = ("tsconfig.json", "jsconfig.json")
# modules of Node.js that an import may name without `node:`
_NODE = frozenset(
    "assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events "
    "fs http http2 https inspector module net os path perf_hooks process punycode querystring readline repl stream "
    "string_decoder timers tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)


def _json_object(path, parse=json.loads):
    """The JSON object in *path*; {} when it cannot be read or holds anything else."""
    try:
        data = parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _paths_in(value):
    """The usable path strings of a configuration value that should be a list of them."""
    return [v for v in value if isinstance(v, str) and v and "\0" not in v] if isinstance(value, list) else []


def package_entries(manifest_path):
    """The entries a package.json names for its directory: `module`, then `main`."""
    manifest = _json_object(manifest_path)
    return _paths_in([manifest.get("module"), manifest.get("main")])


def _dependencies(manifest):
    """The names of the packages a package.json depends on, in any way."""
    fields = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
    return {name for field in fields if isinstance(manifest.get(field), dict) for name in manifest[field]}


def package_facts(manifest_paths):
    """path -> all that the resolution of imports reads from these package.json files of a repository."""
    manifests = {path: _json_object(path) for path in manifest_paths}
    return {
        path: (
            package_entries(path),
            manifest.get("name"),
            manifest.get("exports"),
            manifest.get("imports"),
            sorted(_dependencies(manifest)),  # one from outside of the repository leads calls out of the graph
        )
        for path, manifest in manifests.items()
    }


def _arguments_in(call):
    """The names that a call is given, also inside of others: `load` of `memo(trace(load, 1))`."""
    names = set()
    for argument in call.child_by_field_name("arguments").named_children:
        if argument.type == "identifier":
            names.add(argument.text.decode("utf8", errors="ignore"))
        elif argument.type == "call_expression":
            names |= _arguments_in(argument)
    return names


class TsPathAliases:
    """Non-relative specifier -> candidate stems from the nearest TS/JS config.

    `paths` substitutions are relative to `baseUrl` when one is set, else to the
    config that declares them; `extends` is followed and a solution-style config
    without `paths` contributes the `paths` of its `references` (the Vite layout).
    """

    def __init__(self):
        self.dir_config = {}
        self.config_rules = {}
        self.configs = set()  # every file read, with the parents that `extends` names

    def nearest_config(self, directory):
        """The tsconfig.json or jsconfig.json of *directory* or of its closest parent that has one."""
        if directory in self.dir_config:
            return self.dir_config[directory]
        found = None
        for name in _CONFIG_NAMES:
            if os.path.isfile(directory / name):
                found = directory / name
                break
        if found is None and directory.parent != directory:
            found = self.nearest_config(directory.parent)
        self.dir_config[directory] = found
        return found

    def _options(self, config, root=None, chain=()):
        """(baseUrl, paths, paths_base, references, rootDirs) after `extends`; an option left unset is None.

        *root* is the config being resolved: `${configDir}` names its directory in every parent.
        """
        root = root or config
        self.configs.add(config)
        data = _json_object(config, lambda text: json.loads(strip_jsonc(text)))
        base_url, paths, paths_base, root_dirs = None, None, config.parent, []
        extends = data.get("extends")
        for spec in _paths_in([extends] if isinstance(extends, str) else extends):
            parent = self._config_path(config.parent, spec, package=True)
            if parent is None or parent == config or parent in chain:
                continue
            inherited = self._options(parent, root, (*chain, config))
            # a later parent overrides only the options it sets
            base_url, root_dirs = inherited[0] or base_url, inherited[4] or root_dirs
            if inherited[1] is not None:
                paths, paths_base = inherited[1], inherited[2]
        options = data.get("compilerOptions")
        options = options if isinstance(options, dict) else {}
        for value in _paths_in([options.get("baseUrl")]):
            base_url = config.parent / value.replace("${configDir}", str(root.parent))
        if isinstance(options.get("paths"), dict):
            paths_base = config.parent
            paths = {
                pattern: [t.replace("${configDir}", str(root.parent)) for t in _paths_in(targets)]
                for pattern, targets in options["paths"].items()
            }
        own = [d.replace("${configDir}", str(root.parent)) for d in _paths_in(options.get("rootDirs"))]
        root_dirs = [Path(os.path.normpath(config.parent / directory)) for directory in own] or root_dirs
        references = data.get("references")
        specs = [r.get("path") for r in references if isinstance(r, dict)] if isinstance(references, list) else []
        found = [self._config_path(config.parent, spec) for spec in _paths_in(specs)]
        return base_url, paths, paths_base, [r for r in found if r], root_dirs

    @staticmethod
    def _config_path(directory, spec, package=False):
        """The config file *spec* names from *directory*: a path, or with *package* also a shared package.

        `os.path` checks: unlike those of `Path`, they take a name the system rejects for a missing file.
        """
        if package and not spec.startswith((".", "/")):
            # e.g. "@vue/tsconfig/tsconfig.dom.json"
            installed = (d / "node_modules" / spec for d in (directory, *directory.parents))
            candidate = next((path for path in installed if os.path.exists(path)), None)
            if candidate is None:
                return None
        else:
            candidate = (directory / spec).resolve()
        if os.path.isdir(candidate):
            candidate = candidate / "tsconfig.json"
        elif not os.path.exists(candidate) and candidate.suffix != ".json":
            candidate = candidate.with_name(candidate.name + ".json")
        return candidate if os.path.isfile(candidate) else None

    def rules(self, config):
        """([(pattern, targets, directory the targets start from)], baseUrl, rootDirs) in force for *config*."""
        if config in self.config_rules:
            return self.config_rules[config]
        base_url, paths, paths_base, references, root_dirs = self._options(config)
        rules = [(pattern, targets, base_url or paths_base) for pattern, targets in (paths or {}).items()]
        if not rules:
            for ref in references:
                ref_url, ref_paths, ref_base, *_ = self._options(ref)
                rules += [(pattern, targets, ref_url or ref_base) for pattern, targets in (ref_paths or {}).items()]
        self.config_rules[config] = (rules, base_url, root_dirs)
        return self.config_rules[config]

    def stems(self, importer, specifier):
        """The paths, extension not yet decided, a non-relative *specifier* may mean in *importer*."""
        config = self.nearest_config(Path(importer).resolve().parent)
        if config is None:
            return []
        rules, base_url, _ = self.rules(config)
        best, best_len = None, -1
        for pattern, targets, base in rules:
            if "*" in pattern:
                prefix, _, suffix = pattern.partition("*")
                if (
                    specifier.startswith(prefix)
                    and specifier.endswith(suffix)
                    and len(specifier) >= len(prefix) + len(suffix)
                    and len(prefix) > best_len
                ):
                    star = specifier[len(prefix) : len(specifier) - len(suffix)]
                    best = [base / t.replace("*", star, 1) for t in targets]
                    best_len = len(prefix)
            elif pattern == specifier:
                best = [base / t for t in targets]
                break
        stems = list(best or [])
        if base_url is not None:
            stems.append(base_url / specifier)
        return stems

    def same_in_root_dirs(self, importer, path):
        """*path* in the other `rootDirs`, which a build puts together into one directory."""
        config = self.nearest_config(Path(importer).resolve().parent)
        directories = self.rules(config)[2] if config else ()
        inside = next((path.relative_to(d) for d in directories if d in path.parents), None)
        return [directory / inside for directory in directories] if inside else []


class WorkspacePackages:
    """Specifier -> candidate stems in a package of the repository, `@scope/name/sub` of a monorepo.

    A package manager links such a package into `node_modules` of those that depend on it, so the closest
    package.json above the importer that names it as a dependency decides, or the package's own one.
    """

    def __init__(self, files):
        self.files = files
        self.manifests = {}  # directory -> its package.json, {} without one
        self.directories = None  # package name -> the directories of the packages called so
        self.indexed = set()  # the directories with files of the index, at any depth

    def _manifest(self, directory):
        if directory not in self.manifests:
            path = directory / "package.json"
            self.manifests[directory] = _json_object(path) if os.path.isfile(path) else {}
        return self.manifests[directory]

    def _directories(self):
        if self.directories is None:
            self.directories, seen = {}, self.indexed
            for path, data in self.files.items():
                root = Path(data.get("repo_path") or Path(path).parent)
                for directory in Path(path).parents:
                    if directory in seen:
                        break
                    seen.add(directory)
                    name = self._manifest(directory).get("name")
                    if isinstance(name, str) and name:
                        self.directories.setdefault(name, []).append(directory)
                    if directory == root:
                        break
        return self.directories

    def _depends(self, importer, name):
        for directory in importer.parents:
            manifest = self._manifest(directory)
            if manifest.get("name") == name or name in _dependencies(manifest):
                return True
        return False

    def is_external(self, importer, specifier):
        """Whether *specifier* names what is not in the repository: a module of Node.js or of another tool, or a
        declared dependency."""
        if _NO_FILE.match(specifier):
            return True
        name = "/".join(specifier.split("/")[: 2 if specifier.startswith("@") else 1])
        if name in self._directories():
            return False
        return name in _NODE or self._depends(Path(importer), name)

    def stems(self, importer, specifier):
        """The paths *specifier* may mean, in the order in which the package offers them."""
        if specifier.startswith("#"):  # the `imports` of the importer's own package
            directory = next((d for d in Path(importer).parents if self._manifest(d)), None)
            own = self._manifest(directory).get("imports") if directory else None
            targets = self._offered(own, specifier) if isinstance(own, dict) else []
            return [directory / target for target in targets] + self._sources(directory, targets) if targets else []
        parts = specifier.split("/")
        size = 2 if specifier.startswith("@") else 1
        name, subpath = "/".join(parts[:size]), "/".join([".", *parts[size:]])
        found = self._directories().get(name, ())
        if len(found) != 1 or not self._depends(Path(importer), name):
            return []
        directory, exports = found[0], self._manifest(found[0]).get("exports")
        if exports is None:
            entries = [] if parts[size:] else package_entries(directory / "package.json")
            return self._sources(directory, entries) + [directory / subpath]
        if not isinstance(exports, dict) or not any(key.startswith(".") for key in exports):
            exports = {".": exports}  # `"exports": "./index.js"`, or only conditions
        targets = self._offered(exports, subpath)
        return [directory / target for target in targets] + self._sources(directory, targets)

    def _offered(self, table, name):
        """The paths that `exports` or `imports` of a package.json have for *name*, by itself or by a pattern."""
        if name in table:
            return self._targets(table[name])
        targets, matched = [], (-1, -1)
        for pattern, value in table.items():
            before, star, after = pattern.partition("*")
            fits = star and name.startswith(before) and name.endswith(after) and len(name) >= len(pattern)
            # the most specific pattern decides, in Node.js the longer one of two with one beginning: `./*.js` before `./*`
            if fits and (len(before), len(pattern)) > matched:
                inside, matched = name[len(before) : len(name) - len(after)], (len(before), len(pattern))
                targets = [target.replace("*", inside) for target in self._targets(value)]
        return targets

    def _sources(self, directory, targets):
        """What a build makes the *targets* of: for `dist/index.js`, if nothing in `dist` is indexed, `src/index` or
        `index`. The compiler leaves the directory that all sources are in away, if they are in one."""
        parts = [Path(target).parts for target in targets]
        built = [p[1:] for p in parts if len(p) > 1 and directory / p[0] not in self.indexed]
        return [directory.joinpath(*root, *p) for root in (("src",), ()) for p in built]

    def sources_of(self, path):
        """Where the source of a file is that a build makes at *path*, see `_sources`."""
        directory = next((d for d in path.parents if self._manifest(d)), None)
        if directory is None or path == directory:
            return []
        self._directories()  # which reads what is indexed
        target = path.relative_to(directory)
        return self._sources(directory, [target / "index" if len(target.parts) == 1 else target])

    def _targets(self, value):
        """All paths under the conditions of an export: which of them hold is up to the tool that reads it, and
        those of a build are not in the index."""
        if isinstance(value, dict):
            return [target for inner in value.values() for target in self._targets(inner)]
        if isinstance(value, list):
            return [target for inner in value for target in self._targets(inner)]
        return _paths_in([value])


class JavascriptImportTargets:
    def __init__(self, files):
        self.files = {
            _resolved_posix(f["path"]): f for f in files if f.get("lang") in JS_FAMILY
        }
        self.surfaces = {}
        self.declared = {}  # path -> names the module exports with a declaration of its own
        self.namespaces = {}
        self.classes = {}
        self.members = {}  # (module, name, member) -> what `name.member()` runs, see `_js_import_call_target`
        self.default_expressions = {}  # module with `export default trace(load)` -> {"load"}
        self.aliases = TsPathAliases()
        self.packages = WorkspacePackages(self.files)
        self.modules = {}
        self.trees = lru_cache(maxsize=64)(self._read_trees)
        self.declarations = lru_cache(maxsize=64)(lambda path: Declarations(self.trees(path)))
        self.markup = lru_cache(maxsize=64)(lambda path: code_in_markup(self.files[path]["lang"], self._source(path)))
        self._depth = 0  # of the walk in `function`

    def _read_trees(self, path):
        """The syntax trees of a file, one for each script of a component; their places are those of the file."""
        from ....utils.tree_sitter_manager import get_tree_sitter_manager

        manager, lang = get_tree_sitter_manager(), self.files[path]["lang"]
        source = self._source(path).decode()
        scripts = [("tsx" if path.endswith(".tsx") else lang, source)]  # the grammar of TypeScript knows no JSX
        if lang in ("vue", "svelte"):
            blocks = _find_script_blocks(manager.create_parser(lang).parse(source.encode()).root_node)
            scripts = []
            for block in blocks:
                found = _script_content_and_offset(block)
                if found:
                    column = next(child.start_point[1] for child in block.children if child.type == "raw_text")
                    scripts.append((_script_lang(block), "\n" * found[1] + " " * column + found[0]))
        return [manager.create_parser(script).parse(text.encode()).root_node for script, text in scripts]

    @staticmethod
    def _source(path):
        try:
            return Path(path).read_text(encoding="utf-8", errors="ignore").encode()
        except OSError:
            return b""

    def markup_with_script(self, path):
        """The code in the markup of a component where its names may mean what the script declares."""
        lang = self.files[path]["lang"]
        return list(self.markup(path)) if lang in ("vue", "svelte") and shows_script(lang, self._source(path)) else []

    def module(self, importer, source):
        """The indexed file *source* names when imported from *importer*, else None."""
        if not source or "\0" in source:
            return None
        directory = Path(importer).parent
        key = (directory, source)
        if key not in self.modules:
            relative = source.startswith(".")
            plain = source.partition("?")[0]  # `./worker?v=2` of Vite
            stems = [directory / source, directory / plain] if relative else self.aliases.stems(importer, source)
            hit = next((hit for hit in map(self._indexed, stems) if hit), None)
            if hit is None and relative:
                stem = Path(os.path.normpath(directory / plain))
                stems = self.aliases.same_in_root_dirs(importer, stem) + self.packages.sources_of(stem)
                hit = next((hit for hit in map(self._indexed, stems) if hit), None)
            elif hit is None:
                hit = next((hit for hit in map(self._indexed, self.packages.stems(importer, source)) if hit), None)
            self.modules[key] = hit
        return self.modules[key]

    def _indexed(self, stem, read_manifest=True):
        """The indexed file a path without its extension, or a directory, stands for, else None: a file, then what the
        package.json of the directory names, then its index file."""
        candidates = [stem]
        if stem.suffix in (".js", ".jsx", ".mjs", ".cjs"):
            # TS commonly spells the emitted extension in a source import.
            candidates += [
                stem.with_suffix(ext) for ext in (".ts", ".tsx", ".mts", ".cts")
            ]
        if stem.suffix not in EXTENSIONS:
            # extensionless, or a dotted stem such as `./user.service`
            candidates += [Path(str(stem) + ext) for ext in EXTENSIONS]
        hit = next((path for path in map(_resolved_posix, candidates) if path in self.files), None)
        if hit is None:  # `Button.ios.tsx` of React Native: any will do, they stand for each other
            stem_ = _resolved_posix(stem)
            hit = next((path for kind in _KINDS for ext in EXTENSIONS if (path := stem_ + kind + ext) in self.files), None)
        if hit is None and read_manifest and os.path.isfile(stem / "package.json"):
            entries = package_entries(stem / "package.json")
            hit = next((hit for hit in (self._indexed(stem / e, read_manifest=False) for e in entries) if hit), None)
        if hit is None and stem.suffix not in EXTENSIONS:
            index = _resolved_posix(stem / "index")
            hit = next((path for ext in EXTENSIONS if (path := index + ext) in self.files), None)
        return hit

    def surface(self, path):
        if path in self.surfaces:
            return self.surfaces[path]

        def text(n):
            return n.text.decode("utf8", errors="ignore") if n else ""

        definitions, exports, stars = {}, {}, []
        declared = self.declared[path] = set()
        for node in (node for root in self.trees(path) for node in root.named_children):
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
            if declaration and not is_default:
                declared.update(declared_names(declaration))
            if declaration and declaration.type in (
                "class_declaration",
                "abstract_class_declaration",
                "interface_declaration",
            ):
                name = text(declaration.child_by_field_name("name"))
                if name:
                    exports["default" if is_default else name] = (None, name)
            if is_default and declaration and declaration.type in _FUNCTIONS:
                exports["default"] = (None, text(declaration.child_by_field_name("name")))
            value = node.child_by_field_name("value")
            if is_default and value and value.type == "identifier":
                exports["default"] = (None, text(value))
            elif is_default and value and value.type == "call_expression":
                self.default_expressions[path] = _arguments_in(value)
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
            space = next((c for c in node.named_children if c.type == "namespace_export"), None)
            if space and specifier and space.named_children:  # `export * as ns from`
                exports[text(space.named_children[0])] = (specifier, "*")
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
            if original == "*":
                return Unresolved(name)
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

    def function(self, path, name, is_defined, seen=None):
        """The module and name of the function that module *path* exports as *name*.

        *is_defined(path, name)* tells whether a module has that function itself. External if the
        name comes from a module outside of the index, None if it is no function or not to be told.
        """
        seen = set() if seen is None else seen  # of one walk: modules may export each other
        if (path, name) in seen or self._depth >= 200:
            return None
        seen.add((path, name))
        self._depth += 1
        try:
            return self._function(path, name, is_defined, seen)
        finally:
            self._depth -= 1

    def _function(self, path, name, is_defined, seen):
        _, exports, stars = self.surface(path)
        if name in exports:
            source, original = exports[name]
            if source is None:
                return self._local_function(path, original, is_defined, seen)
            if original == "*":
                return None
            module = self.module(path, source)
            return self.function(module, original, is_defined, seen) if module else External(original)
        if name == "default":
            return None
        # a function that an ES module keeps to itself is not the one that `export *` of an index file offers
        is_private = (exports or stars or self.declared[path]) and name not in self.declared[path]
        if is_defined(path, name) and not is_private:
            return path, name
        modules = [self.module(path, source) for source in stars]
        found = {self.function(module, name, is_defined, seen) for module in modules if module}
        found = [target for target in found if isinstance(target, tuple)]
        return found[0] if len(found) == 1 else None

    def exported(self, path, name):
        """(the class that module *path* exports as *name*, its own one or another module's, or None; [(module, name
        there)] of all that is declared under it, a function, a class or a value)."""
        if (path, name) not in self.classes:
            found, seen, todo, declaring = set(), set(), [(path, name)], []
            while todo:
                key = todo.pop()
                if key in seen:  # modules may export each other
                    continue
                seen.add(key)
                at, exported = key
                definitions, exports, stars = self.surface(at)
                if exported in self.declared[at]:
                    declaring.append(key)
                if exported in exports:
                    source, original = exports[exported]
                    if source is None and original in definitions:
                        found.add(definitions[original])
                        continue
                    if source is None:
                        source, original = self._imported(at, original)
                    module = self.module(at, source) if source else None
                    if module and original != "*":
                        todo.append((module, original))
                elif exported != "default" and exported not in self.declared[at]:
                    todo.extend((module, exported) for module in (self.module(at, star) for star in stars) if module)
            self.classes[(path, name)] = found.pop() if len(found) == 1 else None, declaring
        return self.classes[(path, name)]

    def namespace(self, path, name):
        """The module whose namespace module *path* exports as *name*, None if that is anything else."""
        if (path, name) not in self.namespaces:
            found, seen, todo = set(), set(), [(path, name)]
            while todo:
                key = todo.pop()
                if key in seen:  # modules may export each other
                    continue
                seen.add(key)
                at, exported = key
                _, exports, stars = self.surface(at)
                if exported in exports:
                    source, original = exports[exported]
                    if source is None:
                        source, original = self._imported(at, original)
                    module = self.module(at, source)
                    if module and original == "*":
                        found.add(module)
                    elif module:
                        todo.append((module, original))
                elif exported != "default" and exported not in self.declared[at]:
                    todo.extend((module, exported) for module in (self.module(at, star) for star in stars) if module)
            self.namespaces[(path, name)] = found.pop() if len(found) == 1 else None
        return self.namespaces[(path, name)]

    def _imported(self, path, name):
        """(module specifier, name there) of what an ES import binds to *name* in module *path*, else (None, None)."""
        imports = [i for i in binding_imports(self.files[path]) if (i.get("alias") or i.get("name")) == name]
        if len(imports) != 1 or imports[0].get("name") == imports[0].get("source"):
            return None, None
        return imports[0].get("source"), imports[0]["name"]

    def _local_function(self, path, name, is_defined, seen):
        """The function *name* stands for inside of module *path*, which may import it."""
        if is_defined(path, name):
            return path, name
        imports = [i for i in binding_imports(self.files[path]) if (i.get("alias") or i.get("name")) == name]
        if len(imports) != 1 or imports[0].get("name") in ("*", imports[0].get("source")):
            return None
        module = self.module(path, imports[0].get("source"))
        return self.function(module, imports[0]["name"], is_defined, seen) if module else External(name)

    def resolve(self, file_data, base):
        path = _resolved_posix(file_data["path"])
        return self.local(path, base, set())
