# src/codegraphcontext/tools/indexing/resolution/go_build.py
"""Which of the build-tagged twins of a Go declaration, `read_linux.go` or `read_windows.go`, a file is built with.

A graph shows no single platform. A file that is for one is linked to the declarations for the same
one, any other file to those a build for linux/amd64 has.
"""

from __future__ import annotations

import re
from itertools import chain, combinations, islice
from typing import FrozenSet, Iterator, List, Optional, Tuple

_UNIX = frozenset(
    "aix android darwin dragonfly freebsd hurd illumos ios linux netbsd openbsd solaris".split()
)
_SYSTEMS = _UNIX | {"js", "nacl", "plan9", "wasip1", "windows", "zos"}
_MACHINES = frozenset(
    "386 amd64 arm arm64 loong64 mips mips64 mips64le mipsle ppc64 ppc64le riscv64 s390x wasm".split()
)
# `go help buildconstraint`: a build for the first also takes what is for the second
_ALSO = {"android": "linux", "illumos": "solaris", "ios": "darwin"}
_TOKEN = re.compile(r"&&|\|\||[!()]|[\w.]+")


def _tags(system: str, machine: str) -> FrozenSet[str]:
    return frozenset({system, _ALSO.get(system, system), machine, "gc", "cgo", *({"unix"} if system in _UNIX else ())})


_DEFAULT = _tags("linux", "amd64")
_BUILDS = (
    _DEFAULT,
    *(_tags("linux", machine) for machine in sorted(_MACHINES - {"amd64", "wasm"})),
    # `read_solaris.go` is for solaris first, though illumos takes it as well
    *(_tags(system, "amd64") for system in sorted(_SYSTEMS - {"linux", "js", "wasip1"}, key=lambda s: (s in _ALSO, s))),
    _tags("darwin", "arm64"),
    _tags("aix", "ppc64"),
    _tags("js", "wasm"),
    _tags("wasip1", "wasm"),
)
_WITHOUT_CGO = tuple(tags - {"cgo"} for tags in _BUILDS)


def _holds(tokens: List[str], tags: FrozenSet[str]) -> bool:
    """The value of a //go:build expression; consumes *tokens*, which are in reverse order."""

    def operand() -> bool:
        token = tokens.pop() if tokens else ""
        if token == "!":
            return not operand()
        if token == "(":
            value = either()
            if tokens and tokens[-1] == ")":
                tokens.pop()
            return value
        return token in tags or token.startswith("go1.")

    def both() -> bool:
        value = operand()
        while tokens and tokens[-1] == "&&":
            tokens.pop()
            value = operand() and value
        return value

    def either() -> bool:
        value = both()
        while tokens and tokens[-1] == "||":
            tokens.pop()
            value = both() or value
        return value

    return either()


class GoBuild:
    """The build constraints of one file: its name, `x_windows_amd64.go`, and its //go:build line."""

    __slots__ = ("tokens", "named", "for_unix", "_tags")

    def __init__(self, path: str, constraint: Optional[str]):
        parts = path.rpartition("/")[2].removesuffix(".go").removesuffix("_test").split("_")[1:]
        # names people give, without a meaning for the go command
        self.for_unix = not {"linux", "unix", "posix"}.isdisjoint(parts)
        parts = parts[-2:]
        if len(parts) == 2 and not (parts[0] in _SYSTEMS and parts[1] in _MACHINES):
            parts = parts[1:]
        self.named = frozenset(part for part in parts if part in _SYSTEMS or part in _MACHINES)
        self.tokens = _TOKEN.findall(constraint or "")[::-1]
        self._tags: Optional[FrozenSet[str]] = None

    def included(self, tags: FrozenSet[str]) -> bool:
        return self.named <= tags and (not self.tokens or _holds(list(self.tokens), tags))

    def preference(self, caller: "GoBuild", is_same_file: bool) -> Tuple[bool, bool, bool]:
        """Orders the twins of a declaration by how well they suit a file with the build *caller*."""
        return is_same_file, self.included(caller.tags), self.for_unix

    def _builds(self) -> Iterator[FrozenSet[str]]:
        """The builds that have this file, first those with few of the tags a project defines itself."""
        mentioned = {token for token in self.tokens if token[0].isalpha()}
        own = sorted(mentioned - _SYSTEMS - _MACHINES - {"cgo", "gc"})
        negated = {tag for before, tag in zip(self.tokens[1:], self.tokens) if before == "!"}
        extras = [frozenset(some) for size in range(3) for some in combinations(own, size)]
        extras += [frozenset(own) - negated, frozenset(own)]
        # not all: there are a million combinations of twenty tags
        larger = (frozenset(some) for size in range(3, len(own)) for some in combinations(own, size))
        tried = set()
        for extra in chain(extras, islice(larger, 1000)):
            for tags in (*_BUILDS, *_WITHOUT_CGO):
                told = (tags | extra) & mentioned
                if self.named <= tags and told not in tried:
                    tried.add(told)
                    if self.included(tags | extra):
                        yield tags | extra

    @property
    def tags(self) -> FrozenSet[str]:
        """The tags of a build that has this file, those of linux/amd64 if it does."""
        if self._tags is None:
            self._tags = next(self._builds(), _DEFAULT)
        return self._tags
