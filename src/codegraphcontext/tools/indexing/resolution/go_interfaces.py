# src/codegraphcontext/tools/indexing/resolution/go_interfaces.py
"""Which methods a Go call through an interface may run.

`s.store.Save(u)`, where `store` is a `Store interface{ Save(User) error }`, runs the method of the value
that the field holds at run time. The source tells which values are possible: those of the types that have
every method of the interface with the same signature, their own or promoted ones, as the Go compiler
checks it. Only interfaces that are declared in the index count. `error` or `io.Reader` have implementations
all over a repository and nothing in the call to choose by.

A repository may hold several programs, and a type of one never meets the call in another. If a `main`
package of the index has the call, only the types count that share a program or a test with it, and one that is
the only one in these programs is what runs: the others are there for tests, like a fake that several tests
share. The program of an example does not tell what other users of a library run, and neither do its tests. A
library may meet every type of its module, and those of others that know the interface or share a package with it.

Signatures are compared by what their types are called, not by what `go_types.py` can tell of them, so a
parameter of a package that is not indexed (`*sql.Tx`) still has to be the same type on both sides.

A type may embed one that is not indexed, `struct{ *sql.DB }`, and have methods from there, or have a signature
that cannot be told. If it has the called method itself, it is possible then, and no other type is known to be the only
one. If that method comes from there too, nothing tells of the type. This is rare: 8 of 3752 calls that seemed to have
one implementation in etcd, hugo, traefik, minio, prometheus, syncthing and ollama. To count every type with another
method of the interface would make guesses of 1900 right answers there.

What is compared are keys of types: ("named", package, name, arguments), ("basic", name), ("extern", import path, name,
arguments) for a type that is not indexed, and the rest like the types of `go_types.py`. None is a type that cannot be told,
("untold", ...) one, or the length of an array, that is at least known to be the same as another one with this name.
"""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from .go_build import GoBuild
from .go_types import _ANY, _BASIC, _ERROR, GoTypes, _File, _Function, _Package, _Type, source_of

_SAME = {"byte": "uint8", "rune": "int32"}
_ERROR_METHOD = ("func", (), (("name", None, "string"),), False)
_COMPARABLE = ("basic", "comparable")
_MAX_DEPTH = 40  # `type T interface { Next() T }` never ends
# A call that may run any of more methods than this, `node.Name()`, tells nothing by having an edge to each.
_MAX_IMPLEMENTATIONS = 50

_Target = Tuple[str, str, int]  # path, name, line
_Part = Tuple[_Package, bool]  # a package without its tests, or the tests of it
_ALL, _MAIN = range(2)  # kinds of programs: all packages and tests, and what the go command links
# a `main` package below such a directory shows or tests how a library is used
_SAMPLES = frozenset(
    """example examples _example _examples sample samples demo demos test tests testdata fixture fixtures e2e
    integration bench benchmark benchmarks""".split()
)


class GoInterfaces:
    def __init__(self, types: GoTypes):
        self.types = types
        self._own: Optional[Dict[str, List[_Type]]] = None  # name of a method -> the types that declare it
        self._embedders: Dict[_Type, List[_Type]] = defaultdict(list)
        self._partial: Set[_Type] = set()  # the types with one that is not known embedded in them, at any depth
        self._open: Set[_Type] = set()  # those, and the ones with an interface of which not all methods are known
        self._with: Dict[str, Dict[Optional[str], List[_Type]]] = {}
        self._known: Dict[tuple, List[Tuple[_Target, bool, _Part]]] = {}
        self._witnesses: Dict[_Part, Tuple[FrozenSet[str], ...]] = {}
        self._answers: Dict[tuple, Dict[_Target, bool]] = {}
        self._importers: Optional[Dict[_Part, Set[_Part]]] = None
        self._programs: Dict[_Part, Tuple[FrozenSet[_Part], ...]] = {}
        self._deciding: Dict[_Part, FrozenSet[_Part]] = {}
        self._modules: Dict[_Package, Optional[Path]] = {}
        self._root: Optional[str] = None  # the directory above all packages
        self._aliases: Set[_Type] = set()  # that are being spelled
        self._literals: Set[int] = set()  # the ids of the recorded interfaces without a name that are being told

    def implementations(self, path: str, callee: Optional[tuple]) -> Dict[_Target, bool]:
        """(path, name, line) of the methods that a call of *callee*, a method of an interface, may run -> whether
        it is the only one, in the index or at least in its programs."""
        found = self.types._told(path, callee)
        if not found or found[0] != "interface" or len(found) < 3 or not found[2][2].path:
            return {}
        name, interface, caller = callee[-1], found[2], self.types.files[path]
        _, recorded, file, env = interface  # the interface is declared in *file*
        arguments = tuple(self._key(env[key]) for key in sorted(env, key=lambda key: (key[0].path, key[1])))
        part = caller.package, caller.is_test
        build = caller.build
        constraints = build.tags, build.named, tuple(build.tokens)
        asked = recorded, file, arguments, name, constraints, caller.directory if caller.is_test else None
        if (asked, part) not in self._answers:
            candidates: List[Tuple[_Target, bool, _Part]] = []
            for tests_of in (None, caller.directory) if caller.is_test else (None,):
                key = (*asked[:-1], tests_of)
                if key not in self._known:
                    self._known[key] = self._implementations(name, interface, caller, tests_of)
                candidates.extend(self._known[key])
            self._answers[asked, part] = self._that_may_run(candidates, part, file.package)
        return self._answers[asked, part]

    def _that_may_run(
        self, candidates: List[Tuple[_Target, bool, _Part]], part: _Part, declared_in: _Package
    ) -> Dict[_Target, bool]:
        """Those of the *candidates* that a call in *part* may meet -> whether it is the only one."""
        programs = self._programs_that_decide(part)
        if len(candidates) > 1:
            users = () if programs or part[1] else (part[0], declared_in)
            candidates = self._linked(part, candidates, users) or candidates
        known = {target for target, is_known, _ in candidates if is_known}
        targets = sorted({target for target, _, _ in candidates})
        if len(targets) > _MAX_IMPLEMENTATIONS:
            targets = sorted(known)
        if len(targets) > _MAX_IMPLEMENTATIONS:
            return {}
        in_programs = {target for target, _, of in candidates if not programs.isdisjoint(self._programs_with(of)[_MAIN])}
        # a program with the call and none of the types gets the value from elsewhere
        only = in_programs if programs else {target for target, _, _ in candidates}
        # a method of the standard library has no node, but one that is promoted from there may run as well
        return {target: target in known and only == {target} for target in targets if target[0]}

    def _implementations(
        self, name: str, interface: tuple, caller: _File, tests_of: Optional[str]
    ) -> List[Tuple[_Target, bool, _Part]]:
        """[(method, whether its type is known to have all methods, where the type is)] of the types outside of
        tests, or of those in the tests of the directory *tests_of*."""
        methods, called = self._methods(interface, set(), of_constraint=True), _name_in(name, caller.package)
        if not methods or called not in methods:
            return []
        wanted = {
            method: (self._spelled(signature, file, env), file.package) for method, (signature, file, env) in methods.items()
        }
        # a type has the method that the fewest have, or what is embedded in it may have it
        rarest = set(min((self._types_with(_plain(method)).get(tests_of, ()) for method in methods), key=len))
        types = [type_ for type_ in self._types_with(name).get(tests_of, ()) if type_ in rarest or type_ in self._open]
        found, default_receivers = [], set()
        alternatives: Dict[_Part, Tuple[GoBuild, ...]] = {}
        base = self.types._caller
        try:
            for type_ in types:
                function, is_known = self._in_build(type_, called, wanted, interface, caller.build)
                if function:
                    part = type_.file.package, type_.file.is_test
                    found.append(((function.file.path, function.name, function.line), is_known, part))
                    default_receivers.add((type_.file.package, type_.name))
            for type_ in types:
                part = type_.file.package, type_.file.is_test
                if (part[0], type_.name) in default_receivers:
                    continue  # a project tag may replace a working implementation with an opt-out stub
                if part not in alternatives:
                    alternatives[part] = self._alternatives(part, caller.build)
                for build in alternatives[part]:
                    function, _ = self._in_build(type_, called, wanted, interface, build)
                    if function:
                        found.append(((function.file.path, function.name, function.line), False, part))
        finally:
            self.types._caller = base
        return list(dict.fromkeys(found))

    def _alternatives(self, part: _Part, caller: GoBuild) -> Tuple[GoBuild, ...]:
        if part not in self._witnesses:
            package, is_test = part
            self._witnesses[part] = tuple(dict.fromkeys(file.build.tags for file in package.files if file.is_test == is_test))
        profiles = dict.fromkeys(
            tags for witness in self._witnesses[part] if (tags := caller.alternative(witness)) is not None
        )
        return tuple(GoBuild.for_tags(tags) for tags in profiles)

    def _in_build(self, type_, name, wanted, interface, build: GoBuild) -> Tuple[Optional[_Function], bool]:
        if not type_.file.build.included(build.tags) or not interface[2].build.included(build.tags):
            return None, False
        self.types._caller = build
        try:
            return self._implemented(type_, name, wanted, build.tags, interface)
        except RecursionError:  # types without an end, which no compiler takes
            return None, False

    def implementers(self) -> List[Tuple[_Type, _Type, bool]]:
        """(type, interface, whether that is sure) for the interfaces declared in the index and the types known to have
        all their methods, for whatever platform, but not for the types of another module that has nothing to do with
        the interface. It is not sure if the interface embeds one that is not known: only the types of its package
        that have all the other methods count then."""
        found = []
        interfaces = (
            type_
            for packages in self.types.packages.values()
            for package in packages.values()
            for twins in package.types.values()
            for type_ in twins
            if not type_.is_alias and type_.declared and type_.declared[0] == "iface"
        )
        for interface in interfaces:
            file = interface.file
            self.types._caller = file.build
            env = {(file, name): ("tparam", file, name) for name in interface.tparams}
            unknown: List[Any] = []
            whole = "iface", interface.declared, file, env
            methods = self._methods(whole, set(), unknown=unknown)
            if not methods:
                continue
            wanted = {
                method: (self._spelled(signature, declared_in, env), declared_in.package)
                for method, (signature, declared_in, env) in methods.items()
            }
            having = [set().union(*self._types_with(_plain(method)).values()) for method in methods]
            candidates = []
            for type_ in min(having, key=len):
                if not file.build.included(type_.file.build.tags) or unknown and type_.file.package is not file.package:
                    continue
                try:
                    _, is_known = self._implemented(type_, None, wanted, type_.file.build.tags, None if unknown else whole)
                except RecursionError:  # types without an end, which no compiler takes
                    continue
                if is_known:
                    candidates.append((type_, True, (type_.file.package, type_.file.is_test)))
            linked = self._linked((file.package, file.is_test), candidates, () if file.is_test else (file.package,))
            found.extend((type_, interface, not unknown) for type_, _, _ in linked)
        return found

    def _implemented(
        self,
        type_: _Type,
        wanted: Any,
        methods: Dict[Any, Tuple[Optional[tuple], _Package]],
        tags: FrozenSet[str],
        interface: Optional[tuple] = None,
    ) -> Tuple[Optional[_Function], bool]:
        """(the method *wanted* of *type_* if it has all of *methods*, whether it is known to have them). The types that
        *interface* lists count as well, `interface{ ~int; Save() }`."""
        target, bound, is_known, is_of_value = None, {}, True, True
        named = "named", type_, tuple(("tparam", type_.file, index) for index in type_.tparams)
        for name, (signature, package) in methods.items():
            found = self.types._selected(named, _plain(name), type_.file, package)
            if not found and name != wanted and isinstance(name, str) and type_ in self._partial:
                is_known = False
                continue
            if not found or found[0] == "value":
                return None, False
            if found[0] == "function":
                _, function, own, by_pointer = found
                is_of_value = is_of_value and (by_pointer or not function.by_pointer)
                receiver = function.file.package.types.get(function.receiver)
                if not function.file.build.included(tags) or (
                    receiver and len(function.tparams) > len(receiver[0].tparams)
                ):
                    return None, False  # for another platform, or with type parameters of its own
                declared, file = function.signature, function.file
            elif name == wanted:
                return None, False  # of an interface the type embeds: what is behind it is a type of its own
            else:
                inner = self._methods(found[2], set()) if len(found) > 2 else {name: (_ERROR_METHOD, type_.file, {})}
                if inner is None or name not in inner:
                    is_known = False
                    continue
                function, (declared, file, own) = None, inner[name]
            matches = _matches(self._spelled(declared, file, own), signature, bound)
            if matches is False:
                return None, False
            is_known = is_known and matches is True
            if name == wanted:
                target = function
        checked, answers = set(), []
        while parameters := [parameter for parameter in bound if parameter not in checked]:  # a constraint may bind more
            checked.update(parameters)
            answers += [self._allows(self.types._declared_constraint(p), bound[p], bound) for p in parameters]
        if interface and interface[1][2]:
            own = "named", type_.file.package, type_.name, tuple(bound.get(tparam, tparam) for tparam in named[2])
            either = (own, ("ptr", own)) if is_of_value else (("ptr", own),)  # `interface{ ~int; Save() }` and func (*T) Save
            answers.append(_any([self._allows(interface, key, bound, with_methods=False) for key in either]))
        allowed = _all(answers)
        return (None, False) if allowed is False else (target, is_known and allowed is True)

    # --- constraints ---------------------------------------------------------
    def _allows(
        self, type_: Optional[tuple], argument: Any, bound: dict, with_methods: bool = True, depth: int = 0
    ) -> Optional[bool]:
        """Whether the type with the key *argument* satisfies the constraint *type_*; None if that cannot be told. A type
        parameter stands for some type that does. An interface that is not indexed counts as satisfied beside other
        conditions that are, `interface{ *E; Add(*E); encoding.Value }`, for the program compiles."""
        constraint = self.types._underlying(type_)
        if constraint is None or argument is None or depth > _MAX_DEPTH:
            return None
        if argument[0] == "tparam":
            return True
        if constraint == _COMPARABLE:
            return self._is_comparable(argument, depth + 1)
        if constraint == _ERROR:
            message = "func", (), (("basic", "string"),), False
            return not with_methods or self._has(argument, {"Error": (message, None)}, bound)
        if constraint[0] != "iface":  # `[T int]`
            return _matches(argument, self._key(type_), bound)
        _, (_, methods, elements), file, env = constraint
        answers = [
            _any([self._is_of_term(term, file, env, argument, bound, with_methods, depth + 1) for term in terms])
            for terms in elements
        ]
        if with_methods and methods:
            package = file.package if file else None
            signatures = {_name_in(name, package): (self._spelled(signature, file, env), package) for name, signature in methods}
            answers.append(self._has(argument, signatures, bound))
        return False if False in answers else True if True in answers or not answers else None

    def _is_of_term(self, term, file: _File, env: dict, argument: tuple, bound: dict, with_methods: bool, depth: int):
        """Whether a type is the one, or one of those, that a term of a constraint names: `int`, `~int`, `Number`."""
        if term is None:
            return None
        if term[0] == "tilde":
            underlying = self.types._underlying(self.types._type(term[1], file, env))
            return _matches(self._underlying_key(argument, depth), self._key(underlying), bound)
        type_ = self.types._type(term, file, env)
        if type_ is None:  # not indexed, maybe an interface
            return _matches(argument, self._spelled(term, file, env), bound) or None
        return self._allows(type_, argument, bound, with_methods, depth)

    def _declared_as(self, package: _Package, name: str) -> _Type:
        """The type of a key; of twins for several platforms the one that suits the call."""
        return max(package.types[name], key=lambda type_: type_.file.build.preference(self.types._caller, False))

    def _underlying_key(self, key: Optional[tuple], depth: int) -> Optional[tuple]:
        while key and key[0] == "named" and depth < _MAX_DEPTH:
            _, package, name, arguments = key
            type_, depth = self._declared_as(package, name), depth + 1
            env = {(type_.file, tparam): ("key", argument) for tparam, argument in zip(type_.tparams, arguments)}
            key = self._spelled(type_.declared, type_.file, env, depth)
        return None if key and key[0] in ("named", "extern", "untold") else key

    def _is_comparable(self, key: Optional[tuple], depth: int) -> Optional[bool]:
        """Whether `==` is defined for a type."""
        is_standard = bool(key and key[0] == "named" and key[1].standard)
        key = self._underlying_key(key, depth)
        if key is None or depth > _MAX_DEPTH or is_standard and key[0] == "struct":  # which is known without its fields
            return None
        if key[0] == "array":
            return self._is_comparable(key[1], depth + 1)
        if key[0] == "struct":
            return _all([self._is_comparable(type_, depth + 1) for _, type_, _ in key[1]])
        return key[0] not in ("slice", "map", "func")

    def _has(
        self, argument: tuple, methods: Dict[str, Tuple[Optional[tuple], Optional[_Package]]], bound: dict
    ) -> Optional[bool]:
        """Whether a type has *methods*, {name: (key of the signature, package that names it)}."""
        is_pointer = argument[0] == "ptr"
        key = argument[1] if is_pointer else argument
        if key is None or key[0] in ("extern", "struct", "tparam", "untold"):
            return None
        if key == _ERROR and not is_pointer:
            return set(methods) == {"Error"}
        if key[0] == "iface" and not is_pointer:
            own = dict(key[1])
            return _all([name in own and _matches(own[name], signature, bound) for name, (signature, _) in methods.items()])
        if key[0] != "named":
            return False
        type_ = self._declared_as(key[1], key[2])
        answers: List[Optional[bool]] = []
        env = {(type_.file, tparam): ("key", argument) for tparam, argument in zip(type_.tparams, key[3])}
        named = "named", type_, tuple(env.values())
        underlying = self.types._underlying(named)
        if is_pointer and underlying and underlying[0] == "iface":
            return False
        for name, (signature, package) in methods.items():
            found = self.types._selected(named, _plain(name), type_.file, package)
            if not found or found[0] == "value":
                return None if type_ in self._open else False
            if found[0] == "interface":
                answers.append(_matches(self._key(found[1]), signature, bound))
                continue
            _, function, of, by_pointer = found
            if function.by_pointer and not by_pointer and not is_pointer:
                return False
            answers.append(_matches(self._spelled(function.signature, function.file, of), signature, bound))
        return _all(answers)

    # --- the types that may implement an interface ---------------------------
    def _types_with(self, method: str) -> Dict[Optional[str], List[_Type]]:
        """The types with *method*, their own or promoted from an embedded field: directory of the tests that
        declare them, or None -> the types."""
        if self._own is None:
            self._read_types()
        if method not in self._with:
            found: Dict[Optional[str], List[_Type]] = defaultdict(list)
            for type_ in sorted(self._and_embedders(self._own.get(method, ())), key=lambda t: (t.file.path, t.name)):
                found[type_.file.directory if type_.file.is_test else None].append(type_)
            self._with[method] = found
        return self._with[method]

    def _read_types(self) -> None:
        caller, self._own = self.types._caller, defaultdict(list)
        partial, through = set(), set()
        for packages in self.types.packages.values():
            for package in packages.values():
                names: Dict[str, List[str]] = defaultdict(list)
                for receiver, name in package.methods:
                    names[receiver].append(name)
                for type_ in (t for twins in package.types.values() for t in twins if not t.is_alias):
                    for name in names.get(type_.name, ()):
                        self._own[name].append(type_)
                    for field in self._embedded(type_):
                        underlying = self.types._underlying(field)
                        if underlying is None:
                            partial.add(type_)
                        elif underlying[0] == "iface" or underlying == _ERROR:
                            unknown: List[Any] = []
                            promoted = self._methods(underlying, set(), unknown=unknown) if underlying != _ERROR else ("Error",)
                            for name in promoted or ():
                                self._own[_plain(name)].append(type_)
                            if promoted is None or unknown:
                                through.add(type_)
                        if field and field[0] == "named":
                            self._embedders[field[1]].append(type_)
                            if not field[1].file.path:  # of the standard library, `sync.Mutex`
                                for receiver, name in field[1].file.package.methods:
                                    if receiver == field[1].name:
                                        self._own[name].append(type_)
        self.types._caller = caller
        self._partial = self._and_embedders(partial)
        self._open = self._partial | self._and_embedders(through)

    def _embedded(self, type_: _Type) -> List[Optional[tuple]]:
        """The types of the embedded fields of a struct, None for one that is not known."""
        self.types._caller = type_.file.build
        underlying = self.types._underlying(("named", type_, ()))
        if underlying is None or underlying[0] != "struct":
            return []
        _, (_, fields, _), file, env = underlying
        embedded = [self.types._type(declared, file, env) for _, declared, is_embedded in fields if is_embedded]
        return [field[1] if field and field[0] == "ptr" else field for field in embedded]

    def _and_embedders(self, types: Iterable[_Type]) -> Set[_Type]:
        """*types* and those that have one of them embedded, at any depth."""
        found, queue = set(), list(types)
        while queue:
            type_ = queue.pop()
            if type_ not in found:
                found.add(type_)
                queue.extend(self._embedders.get(type_, ()))
        return found

    # --- programs ------------------------------------------------------------
    def _linked(self, part: _Part, candidates: List[Tuple[Any, bool, _Part]], users: Tuple[_Package, ...]) -> List[tuple]:
        """The *candidates* that a package or a test of the index has together with *part*, or that somebody else may
        bring to one of the packages *users* of a library."""
        programs, met = self._programs_with(part)[_ALL], {}
        for of in {of for _, _, of in candidates}:
            met[of] = not programs.isdisjoint(self._programs_with(of)[_ALL]) or self._may_be_used_with(of, users)
        return [candidate for candidate in candidates if met[candidate[2]]]

    def _may_be_used_with(self, part: _Part, packages: Iterable[_Package]) -> bool:
        """Whether a user of the library may bring a type of *part* to one of *packages*: it is of the same module, or
        its package knows the other."""
        return any(
            self._module(part[0]) == self._module(package) or part in self._programs_with((package, False))[_ALL]
            for package in packages
        )

    def _module(self, package: _Package) -> Optional[Path]:
        if package not in self._modules:
            self._modules[package] = self.types.modules.root(Path(package.directory))
        return self._modules[package]

    def _programs_that_decide(self, part: _Part) -> FrozenSet[_Part]:
        """The `main` packages with *part*, for a library without those that only show or test how it is used."""
        if part not in self._deciding:
            mains = self._programs_with(part)[_MAIN]
            if not self._is_sample(part[0]):
                mains = frozenset(main for main in mains if not self._is_sample(main[0]))
            self._deciding[part] = mains
        return self._deciding[part]

    def _is_sample(self, package: _Package) -> bool:
        if self._root is None:
            self._root = os.path.commonpath(self.types.packages)
        return not _SAMPLES.isdisjoint(package.directory[len(self._root) :].split("/"))

    def _programs_with(self, part: _Part) -> Tuple[FrozenSet[_Part], ...]:
        """The packages and tests of the index that contain *part*, itself and what imports it, directly or not:
        all, and those of a `main` package without its tests."""
        if self._importers is None:
            self._importers = self._read_imports()
        if part not in self._programs:
            found, queue = {part}, [part]
            while queue:
                for importer in self._importers.get(queue.pop(), ()):
                    if importer not in found:
                        found.add(importer)
                        queue.append(importer)
            self._programs[part] = frozenset(found), frozenset(p for p in found if self._is_program(p))
        return self._programs[part]

    @staticmethod
    def _is_program(part: _Part) -> bool:
        """Whether the go command links the package: a generator with `//go:build ignore` is run by its name."""
        package, is_test = part
        if package.name != "main" or is_test:
            return False
        return any("ignore" not in file.build.tags for file in package.files if not file.is_test)

    def _read_imports(self) -> Dict[_Part, Set[_Part]]:
        importers: Dict[_Part, Set[_Part]] = defaultdict(set)
        for packages in self.types.packages.values():
            for package in packages.values():
                importers[(package, False)].add((package, True))
                for other in packages.values():
                    # `x` and `x_test` are tested in one program; a `main` with `//go:build ignore` beside is not
                    if other.name.removesuffix("_test") == package.name.removesuffix("_test"):
                        importers[(package, True)].add((other, True))
                for file in package.files:
                    for source in file.sources:
                        imported = self.types._imported(file, source)
                        if imported and imported.directory:
                            importers[(imported, False)].add((package, file.is_test))
        return importers

    # --- the methods of an interface -----------------------------------------
    def _methods(
        self, interface: tuple, seen: Set[tuple], of_constraint: bool = False, unknown: Optional[list] = None
    ) -> Optional[Dict[str, tuple]]:
        """name -> (signature, file, environment) of all methods, see `_name_in`; None if one that is not indexed is embedded, unless
        *unknown* collects these. The types a constraint lists, `~int | ~string`, give None as well, or are left out
        with *of_constraint*."""
        _, (_, methods, elements), file, env = interface
        if interface[1:3] in seen:
            return {}
        seen.add(interface[1:3])
        found = {}
        for terms in elements:
            if len(terms) != 1 or terms[0] and terms[0][0] == "tilde":
                if of_constraint:
                    continue
                return None
            embedded = self.types._underlying(self.types._type(terms[0], file, env))
            if embedded == _ERROR:
                found["Error"] = _ERROR_METHOD, file, {}
                continue
            if embedded == ("basic", "comparable"):
                continue
            if embedded and embedded[0] != "iface" and of_constraint:
                continue
            if embedded is None and unknown is not None:
                unknown.append(terms[0])
                continue
            inner = self._methods(embedded, seen, of_constraint, unknown) if embedded and embedded[0] == "iface" else None
            if inner is None:
                return None
            found.update(inner)
        found.update({_name_in(name, file and file.package): (signature, file, env) for name, signature in methods})
        return found

    # --- identical types -----------------------------------------------------
    def _spelled(self, declared: Optional[tuple], file: _File, env: dict, depth: int = 0) -> Optional[tuple]:
        """A key that recorded types have in common exactly if they are identical."""
        if declared is None or depth > _MAX_DEPTH:
            return None
        kind, depth = declared[0], depth + 1
        if kind == "tparam":
            key = (file, declared[1])
            return _with_names(self._key(env[key], depth), ("untold", *key)) if key in env else (kind, file, declared[1])
        if kind in ("name", "inst"):
            arguments = tuple(self._spelled(a, file, env, depth) for a in declared[2]) if kind == "inst" else ()
            return self._named(declared[1] if kind == "inst" else declared, arguments, file, depth)
        if kind == "func":
            _, parameters, results, variadic = declared
            return (
                kind,
                tuple(self._spelled(p, file, env, depth) for p in parameters),
                tuple(self._spelled(r, file, env, depth) for r in results),
                variadic,
            )
        if kind == "struct":
            _, fields, tags = declared
            names = [_name_in(name, file.package) for name, _, _ in fields]
            types = [(name, self._spelled(t, file, env, depth), embedded) for name, (_, t, embedded) in zip(names, fields)]
            return kind, tuple(types), tags
        if kind == "iface":
            methods = self._methods((kind, declared, file, env), set())
            if methods is None or id(declared) in self._literals:
                return None  # `type A interface { a() interface{ A; B } }`, with a B alike, would be told 2 ** 40 times
            named = sorted(methods.items(), key=lambda item: (_plain(item[0]), item[1][1].package.directory))
            self._literals.add(id(declared))
            try:
                return kind, tuple((name, self._spelled(*method, depth)) for name, method in named)
            finally:
                self._literals.discard(id(declared))
        if kind == "array":
            return kind, self._spelled(declared[1], file, env, depth), self.types._length(declared[2], file)
        if kind == "chan":
            return kind, self._spelled(declared[1], file, env, depth), declared[2]
        return (kind, *(self._spelled(part, file, env, depth) for part in declared[1:]))

    def _named(self, declared: Optional[tuple], arguments: tuple, file: _File, depth: int) -> Optional[tuple]:
        if declared is None or declared[0] != "name":
            return None
        _, qualifier, name = declared
        type_ = self.types._declaration_of_type(declared, file)
        if type_ is not None and type_.is_alias:
            if type_ in self._aliases or len(arguments) != len(type_.tparams):  # `type A = map[A]A` is no type
                return None
            env = {(type_.file, tparam): ("key", argument) for tparam, argument in zip(type_.tparams, arguments)}
            self._aliases.add(type_)
            try:
                return self._spelled(type_.declared, type_.file, env, depth)
            finally:
                self._aliases.discard(type_)
        if type_ is not None:
            return "named", type_.file.package, name, arguments
        if qualifier is None:
            if name == "any":
                return "iface", ()
            if file.package.standard and name not in _BASIC:
                return "extern", file.package.standard, name, arguments
            return ("basic", _SAME.get(name, name)) if name in _BASIC else None
        return "extern", source_of(qualifier, file), name, arguments

    def _key(self, type_: Any, depth: int = 0) -> Optional[tuple]:
        """The same key for a type `go_types.py` has told."""
        if type_ is None or depth > _MAX_DEPTH:
            return None
        kind, depth = type_[0], depth + 1
        if type_ == _ANY:
            return "iface", ()
        if kind == "key":  # told before
            return type_[1]
        if kind == "named":
            return kind, type_[1].file.package, type_[1].name, tuple(self._key(a, depth) for a in type_[2])
        if kind == "basic":
            return kind, _SAME.get(type_[1], type_[1])
        if kind == "tparam":
            return type_
        if kind in ("struct", "iface"):
            return self._spelled(*type_[1:], depth)
        if kind == "func":
            _, parameters, results, variadic = type_
            return kind, tuple(self._key(p, depth) for p in parameters), tuple(self._key(r, depth) for r in results), variadic
        if kind in ("array", "chan"):  # with the length or the direction
            return kind, self._key(type_[1], depth), type_[2]
        return (kind, *(self._key(part, depth) for part in type_[1:]))


def _name_in(name: str, package: Optional[_Package]) -> Any:
    """The name of a field or method in the key of a type: one that is not exported differs from that of another package."""
    return name if name[:1].isupper() else ("of", package, name)


def _plain(name: Any) -> str:
    return name if isinstance(name, str) else name[2]


def _with_names(key: Any, name: tuple) -> Any:
    """The key of a type argument with a name for each part that is not known: it is the same wherever the type parameter
    stands, `Pair[*yaml.Node]` with `Next() Pair[V]` and `Value() V`."""
    if key is None:
        return name
    return tuple(_with_names(part, (*name, at)) for at, part in enumerate(key)) if isinstance(key, tuple) else key


def _all(answers: Iterable[Optional[bool]]) -> Optional[bool]:
    answers = list(answers)
    return False if False in answers else None if None in answers else True


def _any(answers: Iterable[Optional[bool]]) -> Optional[bool]:
    answers = list(answers)
    return True if True in answers else None if None in answers else False


def _matches(has: Any, wanted: Any, bound: Optional[Dict[tuple, Any]]) -> Optional[bool]:
    """Whether the types are identical, None if that is not known, for some types in place of the type parameters,
    which *bound* collects: of the generic type that *has* is of, and of the function around the call."""
    if has is None or wanted is None:
        return None
    if isinstance(has, tuple) and has[:1] == ("untold",) or isinstance(wanted, tuple) and wanted[:1] == ("untold",):
        return True if has == wanted and len(has) > 1 else None
    for parameter, argument in ((has, wanted), (wanted, has)) if bound is not None else ():
        if isinstance(parameter, tuple) and parameter[:1] == ("tparam",):
            if parameter not in bound:
                bound[parameter] = argument
                return True
            return _matches(bound[parameter], argument, None)
    if isinstance(has, tuple) and isinstance(wanted, tuple):
        return _all([_matches(h, w, bound) for h, w in zip(has, wanted)]) if len(has) == len(wanted) else False
    return has == wanted
