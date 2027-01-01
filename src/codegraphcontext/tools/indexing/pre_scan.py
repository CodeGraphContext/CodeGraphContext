# src/codegraphcontext/tools/indexing/pre_scan.py
"""Build global imports_map via language-specific pre-scan (registry dispatch)."""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# (extension -> callable(files, get_parser_for_ext) -> dict updates)
_PreScanFn = Callable[[List[Path], Callable[[str], Any]], dict]


def _register_prescans() -> Dict[str, _PreScanFn]:
    from ..languages import python as python_lang_module
    from ..languages import javascript as js_lang_module
    from ..languages import go as go_lang_module
    from ..languages import typescript as ts_lang_module
    from ..languages import typescriptjsx as tsx_lang_module
    from ..languages import cpp as cpp_lang_module
    from ..languages import rust as rust_lang_module
    from ..languages import c as c_lang_module
    from ..languages import java as java_lang_module
    from ..languages import ruby as ruby_lang_module
    from ..languages import csharp as csharp_lang_module
    from ..languages import kotlin as kotlin_lang_module
    from ..languages import scala as scala_lang_module
    from ..languages import swift as swift_lang_module
    from ..languages import dart as dart_lang_module
    from ..languages import perl as perl_lang_module
    from ..languages import php as php_lang_module
    from ..languages import lua as lua_lang_module
    from ..languages import haskell as haskell_lang_module
    from ..languages import elixir as elixir_lang_module
    from ..languages import elisp as elisp_lang_module
    from ..languages import solidity as solidity_lang_module
    from ..languages import html as html_lang_module
    from ..languages import css as css_lang_module
    from ..languages import svelte as svelte_lang_module
    from ..languages import vue as vue_lang_module
    from ..languages import hcl as hcl_lang_module

    def make_py(ext: str) -> _PreScanFn:
        def scan(files: List[Path], gp: Callable[[str], Any]) -> dict:
            return python_lang_module.pre_scan_python(files, gp(ext))

        return scan

    def make_js(ext: str) -> _PreScanFn:
        def scan(files: List[Path], gp: Callable[[str], Any]) -> dict:
            return js_lang_module.pre_scan_javascript(files, gp(ext))

        return scan

    return {
        ".py": make_py(".py"),
        ".ipynb": make_py(".ipynb"),
        ".js": make_js(".js"),
        ".jsx": make_js(".jsx"),
        ".mjs": make_js(".mjs"),
        ".cjs": make_js(".cjs"),
        ".go": lambda files, gp: go_lang_module.pre_scan_go(files, gp(".go")),
        ".ts": lambda files, gp: ts_lang_module.pre_scan_typescript(files, gp(".ts")),
        ".mts": lambda files, gp: ts_lang_module.pre_scan_typescript(files, gp(".mts")),
        ".cts": lambda files, gp: ts_lang_module.pre_scan_typescript(files, gp(".cts")),
        ".d.ts": lambda files, gp: ts_lang_module.pre_scan_typescript(files, gp(".d.ts")),
        ".tsx": lambda files, gp: tsx_lang_module.pre_scan_typescript(files, gp(".tsx")),
        ".cpp": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".cpp")),
        ".cc": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".cc")),
        ".cxx": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".cxx")),
        ".h": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".h")),
        ".hpp": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".hpp")),
        ".hh": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".hh")),
        ".hxx": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".hxx")),
        ".h++": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".h++")),
        ".c++": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".c++")),
        ".inl": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".inl")),
        ".ipp": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".ipp")),
        ".tcc": lambda files, gp: cpp_lang_module.pre_scan_cpp(files, gp(".tcc")),
        ".rs": lambda files, gp: rust_lang_module.pre_scan_rust(files, gp(".rs")),
        ".c": lambda files, gp: c_lang_module.pre_scan_c(files, gp(".c")),
        ".java": lambda files, gp: java_lang_module.pre_scan_java(files, gp(".java")),
        ".rb": lambda files, gp: ruby_lang_module.pre_scan_ruby(files, gp(".rb")),
        ".cs": lambda files, gp: csharp_lang_module.pre_scan_csharp(files, gp(".cs")),
        ".kt": lambda files, gp: kotlin_lang_module.pre_scan_kotlin(files, gp(".kt")),
        ".scala": lambda files, gp: scala_lang_module.pre_scan_scala(files, gp(".scala")),
        ".sc": lambda files, gp: scala_lang_module.pre_scan_scala(files, gp(".sc")),
        ".swift": lambda files, gp: swift_lang_module.pre_scan_swift(files, gp(".swift")),
        ".dart": lambda files, gp: dart_lang_module.pre_scan_dart(files, gp(".dart")),
        ".pl": lambda files, gp: perl_lang_module.pre_scan_perl(files, gp(".pl")),
        ".pm": lambda files, gp: perl_lang_module.pre_scan_perl(files, gp(".pm")),
        ".php": lambda files, gp: php_lang_module.pre_scan_php(files, gp(".php")),
        ".lua": lambda files, gp: lua_lang_module.pre_scan_lua(files, gp(".lua")),
        ".hs": lambda files, gp: haskell_lang_module.pre_scan_haskell(files, gp(".hs")),
        ".ex": lambda files, gp: elixir_lang_module.pre_scan_elixir(files, gp(".ex")),
        ".exs": lambda files, gp: elixir_lang_module.pre_scan_elixir(files, gp(".exs")),
        ".el": lambda files, gp: elisp_lang_module.pre_scan_elisp(files, gp(".el")),
        ".sol": lambda files, gp: solidity_lang_module.pre_scan_solidity(files, gp(".sol")),
        ".html": lambda files, gp: html_lang_module.pre_scan_html(files, gp(".html")),
        ".css": lambda files, gp: css_lang_module.pre_scan_css(files, gp(".css")),
        ".svelte": lambda files, gp: svelte_lang_module.pre_scan_svelte(files, gp(".svelte")),
        ".vue": lambda files, gp: vue_lang_module.pre_scan_vue(files, gp(".vue")),
        ".tf": lambda files, gp: hcl_lang_module.pre_scan_hcl(files, gp(".tf")),
        ".tfvars": lambda files, gp: hcl_lang_module.pre_scan_hcl(files, gp(".tfvars")),
        ".hcl": lambda files, gp: hcl_lang_module.pre_scan_hcl(files, gp(".hcl")),
    }


_PRESCAN_REGISTRY: Optional[Dict[str, _PreScanFn]] = None


def _get_registry() -> Dict[str, _PreScanFn]:
    global _PRESCAN_REGISTRY
    if _PRESCAN_REGISTRY is None:
        _PRESCAN_REGISTRY = _register_prescans()
    return _PRESCAN_REGISTRY


def pre_scan_for_imports(
    files: List[Path],
    parsers_keys: Any,
    get_parser: Callable[[str], Any],
) -> dict:
    """Dispatch pre-scan by file extension; *parsers_keys* is the set of supported extensions (e.g. graph_builder.parsers.keys())."""
    imports_map: dict = {}
    files_by_ext: Dict[str, List[Path]] = {}
    for file in files:
        ext = file.suffix
        if file.name.endswith(".d.ts"):
            ext = ".d.ts"
            
        if ext in parsers_keys:
            files_by_ext.setdefault(ext, []).append(file)

    registry = _get_registry()
    for ext, file_list in files_by_ext.items():
        scanner = registry.get(ext)
        if not scanner:
            continue
        # dict.update() *replaces* the value list, so in a polyglot repo a
        # symbol defined in two languages kept only the last-scanned
        # language's paths — e.g. a Java `Widget` disappeared behind a Python
        # `Widget`, and cross-file CALLS/INHERITS resolution for it then fell
        # to a lower-confidence tier or failed outright. Merge instead.
        for name, paths in scanner(file_list, get_parser).items():
            if not paths:
                imports_map.setdefault(name, [])
                continue
            bucket = imports_map.setdefault(name, [])
            seen = set(bucket)
            bucket.extend(p for p in paths if not (p in seen or seen.add(p)))

    return imports_map
