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

# The Pico/Pico 2 targets inherit RP2040/RP2350, then the Cortex-M base.
# Keep chip profiles too: chip-only files can belong to more than one board.
_TINYGO_COMMON = frozenset({"tinygo", "purego", "osusergo", "math_big_pure_go"})
_TINYGO_RP = _tags("linux", "arm") | _TINYGO_COMMON | {"cortexm", "baremetal", "rp"}
_TINYGO_TARGETS = {
    name: _TINYGO_RP | tags
    for name, tags in {
        "rp2040": {"rp2040"},
        "rp2350": {"rp2350"},
        "pico": {"rp2040", "pico"},
        "pico2": {"rp2350", "pico2"},
    }.items()
}
_TINYGO_TARGET_TAGS = frozenset(_TINYGO_TARGETS)


_NON_PROJECT = _SYSTEMS | _MACHINES | {
    "unix", "gc", "gccgo", "cgo", "ignore", "race", "msan", "asan",
} | _TINYGO_COMMON | _TINYGO_TARGET_TAGS


def _project_tags(tags: FrozenSet[str]) -> FrozenSet[str]:
    return frozenset(
        tag for tag in tags - _NON_PROJECT
        if not tag.startswith(("go1.", "goexperiment.", "tinygo.", "gc.", "scheduler.", "serial.")) and tag.partition(".")[0] not in _MACHINES
    )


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

    __slots__ = ("tokens", "named", "for_unix", "_tags", "_implicit_tags")

    def __init__(self, path: str, constraint: Optional[str], *, tinygo: bool = False):
        parts = path.rpartition("/")[2].removesuffix(".go").removesuffix("_test").split("_")[1:]
        # names people give, without a meaning for the go command
        self.for_unix = not {"linux", "unix", "posix"}.isdisjoint(parts)
        parts = parts[-2:]
        if len(parts) == 2 and not (parts[0] in _SYSTEMS and parts[1] in _MACHINES):
            parts = parts[1:]
        self.named = frozenset(part for part in parts if part in _SYSTEMS or part in _MACHINES)
        self.tokens = _TOKEN.findall(constraint or "")[::-1]
        self._tags: Optional[FrozenSet[str]] = None
        self._implicit_tags = _TINYGO_COMMON if tinygo else frozenset()

    def included(self, tags: FrozenSet[str]) -> bool:
        return self._implicit_tags <= tags and self.named <= tags and (not self.tokens or _holds(list(self.tokens), tags))

    def preference(self, caller: "GoBuild", is_same_file: bool) -> Tuple[bool, bool, bool]:
        """Orders the twins of a declaration by how well they suit a file with the build *caller*."""
        return is_same_file, self.included(caller.tags), self.for_unix

    @classmethod
    def for_tags(cls, tags: FrozenSet[str]) -> GoBuild:
        """A build context whose full tag set is already known."""
        build = cls("", None)
        build._tags = tags
        return build

    def alternative(self, witness: FrozenSet[str]) -> Optional[FrozenSet[str]]:
        """Use project tags witnessed by another file in this platform's build."""
        if "ignore" in witness or "ignore" in self.tags:
            return None
        if "tinygo" in witness:
            tags = witness | _project_tags(self.tags)
        else:
            tags = self.tags | _project_tags(witness)
        return tags if tags != self.tags and self.included(tags) else None

    def _builds(self) -> Iterator[FrozenSet[str]]:
        """The builds that have this file, first those with few of the tags a project defines itself."""
        mentioned = {token for token in self.tokens if token[0].isalnum() or token[0] == "_"}  # also `386`
        targets = [tags for name, tags in _TINYGO_TARGETS.items() if name in mentioned]
        # Board and chip tags come from a single target profile. Ordinary
        # project tags can extend it without constructing a different board.
        own = sorted(mentioned - _SYSTEMS - _MACHINES - _TINYGO_TARGET_TAGS - {"cgo", "gc"})
        negated = {tag for before, tag in zip(self.tokens[1:], self.tokens) if before == "!"}
        extras = [frozenset(some) for size in range(3) for some in combinations(own, size)]
        extras += [frozenset(own) - negated, frozenset(own)]
        # not all: there are a million combinations of twenty tags
        larger = (frozenset(some) for size in range(3, len(own)) for some in combinations(own, size))
        tried = set()
        builds: Dict[FrozenSet[str], FrozenSet[str]] = {}  # one of those that differ in nothing the file mentions
        tinygo = (tags | _TINYGO_COMMON for tags in chain(_BUILDS, _WITHOUT_CGO)) if "tinygo" in mentioned else ()
        for tags in chain(_BUILDS, _WITHOUT_CGO, targets, tinygo):
            tags |= self._implicit_tags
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
            self._tags = next(self._builds(), _tags(system, machine) | self._implicit_tags)
        return self._tags
