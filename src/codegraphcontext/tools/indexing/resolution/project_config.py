"""Project files that are not source, but decide what an import path means.

An edit of one can change the edges of files that were not touched, so the
watcher compares what the resolvers read from them before and after.
"""

import os
import re
from pathlib import Path
from typing import Dict, Iterable

from .go_packages import GoPackages
from .javascript_import_targets import TsPathAliases, package_facts
from .wails_bridge import model_affixes

_NAME = re.compile(r"go\.mod|wails\.json|package\.json|[tj]sconfig(?:\..+)?\.json")


def is_project_config(path) -> bool:
    return bool(_NAME.fullmatch(os.path.basename(path)))


def project_config_facts(root: Path, files: Iterable[Path]) -> Dict[str, str]:
    """What the configuration files in the directories of *files* tell the resolvers, by path. Those above *root* count
    as well, a part of a monorepo can be indexed alone."""
    directories = set(root.parents)
    for file in files:
        for directory in file.resolve().parents:
            if directory in directories:
                break
            directories.add(directory)
            if directory == root:
                break
    packages, aliases = GoPackages(), TsPathAliases()
    manifests = package_facts([d / "package.json" for d in directories if os.path.isfile(d / "package.json")])
    readers = {
        "go.mod": lambda path: packages.facts(path.parent),
        "tsconfig.json": lambda path: repr(aliases.rules(path)),
        "jsconfig.json": lambda path: repr(aliases.rules(path)),
        "package.json": lambda path: repr(manifests[path]),
        "wails.json": lambda path: repr(model_affixes(path)),
    }
    facts = {
        str(directory / name): read(directory / name)
        for directory in directories
        for name, read in readers.items()
        if os.path.isfile(directory / name)
    }
    # a parent config may have any name; what it sets is already told by the config that extends it
    return {**{str(path): "" for path in aliases.configs}, **facts}
