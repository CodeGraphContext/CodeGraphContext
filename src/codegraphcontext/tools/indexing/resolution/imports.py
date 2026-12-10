"""Repository-local import edges, derived independently of raw File -> Module records.

Every refresh rebuilds these rows from current parsed facts. Imports of external,
missing or ambiguous modules never bind to a repository-wide namesake.
"""

from .python_import_targets import Found, Module, PythonImportTargets, _resolved_posix


def build_resolved_import_links(all_file_data: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (File -> File, File -> definition) import payloads.

    Namespace packages without a file have no file edge. A re-export keeps the
    statement's source module as its file target and the actual definition as
    its symbol target. An imported submodule is itself the file target.
    """
    _resolved_posix.cache_clear()
    files = [fd for fd in all_file_data if fd.get("path") and "error" not in fd]
    python = PythonImportTargets(files)
    file_links, symbol_links = [], []
    from .java_targets import JavaTargets
    java_files, java_symbols = JavaTargets(files).import_links()
    file_links.extend(java_files)
    symbol_links.extend(java_symbols)
    from .javascript_import_targets import JavascriptImportTargets
    js_files, js_symbols = JavascriptImportTargets(files).import_links()
    file_links.extend(js_files)
    symbol_links.extend(js_symbols)
    from .path_import_targets import path_import_links
    file_links.extend(path_import_links(files))
    for fd in files:
        if fd.get("lang") != "python":
            continue
        source_path = _resolved_posix(fd["path"])
        for imp in fd.get("imports") or ():
            name = imp.get("imported_name") or imp.get("name")
            if not name or name == "*":
                continue
            source = imp.get("source")
            target = python.resolve_import(fd, imp)
            module = target if isinstance(target, Module) else python.module(fd, source or imp.get("name") or "")
            row = dict(source_path=source_path, line_number=imp.get("line_number") or 0,
                       imported_name=name, alias=imp.get("alias") or "", lang="python")
            if isinstance(module, Module) and len(module.files) == 1:
                file_links.append(dict(row, target_path=module.files[0]))
            if isinstance(target, Found) and target.line is not None:
                symbol_links.append(dict(row, target_path=target.path, target_name=target.name,
                                         target_label=target.label, target_line=target.line,
                                         target_occurrence_index=0))
        for spec in fd.get("py_star_imports") or ():
            module = python.module(fd, spec)
            if isinstance(module, Module) and len(module.files) == 1:
                file_links.append(dict(source_path=source_path, target_path=module.files[0],
                                       line_number=0, imported_name="*", alias="", lang="python"))
    return file_links, symbol_links
