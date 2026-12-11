"""Conservative literal file imports for languages with explicit path syntax.

Only indexed, repository-local files participate. C/C++ include search paths,
Ruby load paths, Dart package maps and Solidity remappings are not guessed.
The Solidity parser may provide an explicitly resolved remapping target.
"""

from pathlib import Path

from .python_import_targets import _resolved_posix


def path_import_links(files):
    indexed = {_resolved_posix(fd["path"]): fd for fd in files}
    rows = []
    for path, fd in indexed.items():
        lang = fd.get("lang")
        if lang not in {"c", "cpp", "ruby", "dart", "solidity", "html", "css"}:
            continue
        for imp in fd.get("imports") or ():
            source = imp.get("source") or imp.get("name")
            if not source:
                continue
            candidates = []
            if lang in {"c", "cpp"}:
                if imp.get("include_kind") != "quoted":
                    continue
                candidates = [Path(path).parent / source]
            elif lang == "ruby":
                if imp.get("import_kind") != "require_relative":
                    continue
                stem = Path(path).parent / source
                # require_relative resolves Ruby source, not a basename found
                # elsewhere in the repository or a native shared object.
                candidates = [stem] if stem.suffix == ".rb" else [Path(str(stem) + ".rb")]
            elif lang == "dart":
                if ":" in source or source.startswith("/"):
                    continue
                candidates = [Path(path).parent / source]
            elif lang in {"html", "css"}:
                if ":" in source or source.startswith(("/", "#")):
                    continue
                candidates = [Path(path).parent / source.split("?", 1)[0].split("#", 1)[0]]
            else:
                resolved = imp.get("resolved_path")
                if resolved:
                    candidates = [Path(resolved)]
                elif source.startswith("."):
                    candidates = [Path(path).parent / source]
            hits = [_resolved_posix(p) for p in candidates if _resolved_posix(p) in indexed]
            compatible = (
                {"c", "cpp"}
                if lang in {"c", "cpp"}
                else {"css", "javascript", "typescript", "tsx", "html"}
                if lang == "html"
                else {lang}
            )
            hits = [p for p in hits if indexed[p].get("lang") in compatible]
            if len(hits) != 1:
                continue
            row = dict(
                source_path=path,
                target_path=hits[0],
                imported_name=imp.get("name") or source,
                line_number=imp.get("line_number") or 0,
                alias=imp.get("alias") or "",
                lang=lang,
            )
            rows.append(row)
    return rows
