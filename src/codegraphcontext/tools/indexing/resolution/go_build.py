# src/codegraphcontext/tools/indexing/resolution/go_build.py
"""Which of the build-tagged twins of a Go declaration, `read_linux.go` or `read_windows.go`, a file is built with.

A graph shows no single platform. A file that is for one is linked to the declarations for the same
one, any other file to those a build for linux/amd64 has.
"""

from __future__ import annotations

import re
from itertools import chain, combinations, islice
from typing import Dict, FrozenSet, Iterator, List, Optional, Tuple

_UNIX = frozenset(
    "aix android darwin dragonfly freebsd hurd illumos ios linux netbsd openbsd solaris".split()
)
_SYSTEMS = _UNIX | {"js", "nacl", "plan9", "wasip1", "windows", "zos"}
# all that the go command knows, `internal/syslist`; a file name with one of them is a constraint
_MACHINES = frozenset(
    "386 amd64 amd64p32 arm armbe arm64 arm64be loong64 mips mipsle mips64 mips64le mips64p32 mips64p32le ppc ppc64 ppc64le"
    " riscv riscv64 s390 s390x sparc sparc64 wasm".split()
)
# `go tool dist list -broken`, and some of earlier versions. A file that is for several is read for the first of them
_MACHINES_OF = {
    system: machines.split()
    for system, machines in {
        "linux": "amd64 arm64 riscv64 loong64 ppc64le ppc64 s390x mips64le mips64 sparc64 386 arm mipsle mips",
        "darwin": "arm64 amd64 386 arm",
        "windows": "amd64 arm64 386 arm",
        "freebsd": "amd64 arm64 riscv64 386 arm",
        "netbsd": "amd64 arm64 386 arm",
        "openbsd": "amd64 arm64 riscv64 ppc64 mips64 386 arm",
        "dragonfly": "amd64",
        "solaris": "amd64",
        "aix": "ppc64",
        "plan9": "amd64 386 arm",
        "js": "wasm",
        "wasip1": "wasm",
        "hurd": "amd64 386",
        "nacl": "amd64p32 386 arm",
        "zos": "s390x",
        # last: `read_solaris.go` is for solaris first, though illumos takes it as well
        "android": "arm64 amd64 386 arm",
        "illumos": "amd64",
        "ios": "arm64 amd64",
    }.items()
}
# `go help buildconstraint`: a build for the first also takes what is for the second
_ALSO = {"android": "linux", "illumos": "solaris", "ios": "darwin"}
_TOKEN = re.compile(r"&&|\|\||[!()]|[\w.]+")


def _tags(system: str, machine: str) -> FrozenSet[str]:
    return frozenset({system, _ALSO.get(system, system), machine, "gc", "cgo", *({"unix"} if system in _UNIX else ())})


_DEFAULT = _tags("linux", "amd64")
_BUILDS = (
    *(_tags("linux", machine) for machine in _MACHINES_OF["linux"]),
    *(_tags(system, machines[0]) for system, machines in _MACHINES_OF.items() if system != "linux"),
    *(_tags(system, machine) for system, machines in _MACHINES_OF.items() if system != "linux" for machine in machines[1:]),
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
        mentioned = {token for token in self.tokens if token[0].isalnum() or token[0] == "_"}  # also `386`
        own = sorted(mentioned - _SYSTEMS - _MACHINES - {"cgo", "gc"})
        negated = {tag for before, tag in zip(self.tokens[1:], self.tokens) if before == "!"}
        extras = [frozenset(some) for size in range(3) for some in combinations(own, size)]
        extras += [frozenset(own) - negated, frozenset(own)]
        # not all: there are a million combinations of twenty tags
        larger = (frozenset(some) for size in range(3, len(own)) for some in combinations(own, size))
        tried = set()
        builds: Dict[FrozenSet[str], FrozenSet[str]] = {}  # one of those that differ in nothing the file mentions
        for tags in (*_BUILDS, *_WITHOUT_CGO):
            if self.named <= tags:
                builds.setdefault(tags & mentioned, tags)
        for extra in chain(extras, islice(larger, 1000)):
            for tags in builds.values():
                told = (tags | extra) & mentioned
                if told not in tried:
                    tried.add(told)
                    if self.included(tags | extra):
                        yield tags | extra

    @property
    def tags(self) -> FrozenSet[str]:
        """The tags of a build that has this file, those of linux/amd64 if it does. For a file that no build has those
        that its name tells."""
        if self._tags is None:
            system = next(iter(self.named & _SYSTEMS), "linux")
            machine = next(iter(self.named & _MACHINES), _MACHINES_OF[system][0])
            self._tags = next(self._builds(), _tags(system, machine))
        return self._tags
