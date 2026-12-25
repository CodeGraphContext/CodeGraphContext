# src/codegraphcontext/tools/indexing/resolution/go_calls.py
"""CALLS edges of Go code, from the types `go_types.py` tells.

A call has an edge to the function, method or bound closure it runs, a call of a parameter to the
functions passed for it, and nothing else: conversions, builtins, methods of an interface and
functions of packages that are not indexed make none. `cgo.py` tells what `C.name(...)` runs.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from .cgo import Cgo
from .go_interfaces import GoInterfaces
from .go_types import GoTypes
from .python_import_targets import _resolved_posix

Target = Tuple[str, str, int]  # (path, name, line)

# `C.name` as an argument, maybe converted: C.visit(C.name), (*[0]byte)(unsafe.Pointer(C.name))
_POINTER_TO_C = re.compile(r"((?:\(?[\w.*\[\]]+\)?\()*)C\.(\w+)\)*")
_CONVERSION_OF_C = re.compile(r"C\.(\w+)\)?\(")


class GoCalls:
    def __init__(self, all_file_data: List[Dict[str, Any]], cgo: Optional[Cgo] = None):
        self.types, self.cgo = GoTypes(all_file_data), cgo
        self.interfaces = GoInterfaces(self.types)
        self.files = [data for data in all_file_data if data.get("lang") == "go"]
        self._passed: Optional[Dict[Tuple[str, int, str], Dict[Target, None]]] = None
        self._passed_to_c: Optional[Dict[Tuple[str, str, str], Dict[Target, None]]] = None

    def expression(self, path: str, call: Dict[str, Any]) -> Optional[tuple]:
        """("call", callee, arguments) of *call*, None for a call in C code."""
        number = call.get("go_call")
        return None if number is None else self.types.body(self.types.files[path])["calls"][number]

    def _callee(self, path: str, call: Dict[str, Any]) -> Optional[tuple]:
        expression = self.expression(path, call)
        return expression and expression[1]

    def targets(self, path: str, call: Dict[str, Any]) -> Tuple[List[Target], int, str]:
        """(the functions *call* in *path* runs, resolution tier, why there are none)."""
        callee = self._callee(path, call)
        if self.cgo and self._is_of_c(path, call):
            caller = (call.get("context") or (None,))[0]
            passed = self.passed_to_c().get((path, caller, call["name"])) if call.get("lang") == "c" else None
            if passed:
                return list(passed), 3, ""
            found = self.cgo.target(path, call["name"])
            return ([found[0]], found[1], "") if found else ([], 0, "cgo")
        parameter = self._parameter(path, callee)
        if parameter:
            name, line = parameter
            passed = self._functions_passed().get((path, line, name), ())
            # and `if send == nil { send = func() {...} }`
            return list(dict.fromkeys((*passed, *self.types.closures(path, callee)))), 3, "go_parameter"
        function, reason = self.types.function(path, callee)
        if function is None:
            bound = self.types.closures(path, callee)
            tier = 2 if all(target[0] == path for target in bound) else 5
            return (bound, tier, "") if bound else ([], 0, f"go_{reason}")
        if function.receiver:
            tier = 3
        elif function.file.path == path:
            tier = 2
        else:
            tier = 6 if callee[0] == "sel" else 5
        return [(function.file.path, function.name, function.line)], tier, ""

    def function(self, path: str, call: Dict[str, Any]) -> Optional[Tuple[str, int]]:
        """(path, line) of the declared function *call* names, if the types tell it."""
        function, _ = self.types.function(path, self._callee(path, call))
        return function and (function.file.path, function.line)

    def _is_of_c(self, path: str, call: Dict[str, Any]) -> bool:
        """Whether *call* is `C.name(...)`, or stands in the C code above the import."""
        if call.get("lang") == "c":
            return True
        callee = self._callee(path, call)
        # `import C "example.com/c"` is a package like any other
        return bool(callee and callee[:2] == ("sel", ("id", "C"))) and (None, "C") in self.types.files[path].imports

    def passed_to_c(self) -> Dict[Tuple[str, str, str], Dict[Target, None]]:
        """(path, name, parameter) of a C function -> the functions Go passes for the parameter."""
        if self._passed_to_c is None:
            self._passed_to_c = defaultdict(dict)
            for data in self.files if self.cgo else ():
                path = _resolved_posix(data["path"])
                for call in data["function_calls"] if data.get("cgo") else ():
                    found = self.cgo.target(path, call["name"]) if self._is_of_c(path, call) else None
                    parameters = self.cgo.parameters.get(found[0], ()) if found else ()
                    for name, argument in zip(parameters, call.get("args") or ()):
                        passed = self._pointer(path, argument, call)
                        if name and passed:
                            self._passed_to_c[(found[0][0], found[0][1], name)][passed] = None
        return self._passed_to_c

    def _pointer(self, path: str, argument: str, call: Dict[str, Any]) -> Optional[Target]:
        """The function *argument* points to."""
        if call.get("lang") == "c":
            found = self.cgo.target(path, argument) if argument.isidentifier() else None
            return found and found[0]
        pointer = _POINTER_TO_C.fullmatch(re.sub(r"\s", "", argument))
        if not pointer or any(self.cgo.target(path, name) for name in _CONVERSION_OF_C.findall(pointer[1])):
            return None  # the result of a C function
        found = self.cgo.target(path, pointer[2])
        return found and found[0]

    def _parameter(self, path: str, callee: Optional[tuple]) -> Optional[Tuple[str, int]]:
        """(name, line of the function) if *callee* is a parameter."""
        if callee is None or callee[0] != "var":
            return None
        return self.types.body(self.types.files[path])["params"].get(callee[1])

    def _function_values(self, path: str, argument: Optional[tuple]) -> List[Target]:
        function, _ = self.types.function(path, argument)
        return [(function.file.path, function.name, function.line)] if function else self.types.closures(path, argument)

    def _functions_passed(self) -> Dict[Tuple[str, int, str], Dict[Target, None]]:
        """(path, line of a function, parameter it calls) -> the functions its callers pass there."""
        if self._passed is not None:
            return self._passed
        self._passed = defaultdict(dict)
        calls = [(_resolved_posix(data["path"]), call) for data in self.files for call in data.get("function_calls") or ()]
        called = {(path, *reversed(p)) for path, call in calls if (p := self._parameter(path, self._callee(path, call)))}
        functions = {(path, line) for path, line, _ in called}
        parameters = {
            (_resolved_posix(data["path"]), fn["name"], fn["line_number"]): fn.get("args") or ()
            for data in self.files
            for fn in data.get("functions") or ()
            if (_resolved_posix(data["path"]), fn["line_number"]) in functions
        }
        names = {name for _, name, _ in parameters}
        for path, call in calls:
            expression = self.expression(path, call) if call["name"] in names else None
            if not expression or self._parameter(path, expression[1]):
                continue
            arguments = expression[2]
            if self.types.is_method_expression(path, expression[1]):  # T.Method(receiver, ...)
                arguments = arguments[1:]
            for runs in self.targets(path, call)[0]:
                for name, argument in zip(parameters.get(runs, ()), arguments):
                    if (runs[0], runs[2], name) in called:
                        passed = self._function_values(path, argument)
                        self._passed[(runs[0], runs[2], name)].update(dict.fromkeys(passed))
        return self._passed

    def edges(self, data: Dict[str, Any], call: Dict[str, Any], diagnostics: Optional[list]) -> List[Dict[str, Any]]:
        path = _resolved_posix(data["path"])
        targets, tier, reason = self.targets(path, call)
        caller_name, _, caller_line = call.get("context") or (None, None, None)
        if caller_name is None:
            edge: Dict[str, Any] = {"type": "file", "caller_file_path": path}
        else:
            edge = {
                "type": "function",
                "caller_name": caller_name,
                "caller_file_path": path,
                "caller_line_number": caller_line,
            }
        edge.update(
            called_context=None,
            line_number=call.get("line_number"),
            args=call.get("args", []),
            full_call_name=call.get("full_name", call["name"]),
        )
        found = [
            {**edge, "called_name": name, "called_file_path": declared_in, "called_line_number": line, "resolution_tier": tier}
            for declared_in, name, line in targets
        ]
        if reason == "go_parameter" and caller_name is not None:
            name, line = self._parameter(path, self._callee(path, call))
            if self._functions_passed().get((path, line, name)):
                return found
            return [  # what the callers pass is not known
                *found,
                {
                    **edge,
                    "type": "parameter",
                    "called_name": name,
                    "called_file_path": path,
                    "called_line_number": line,
                    "resolution_tier": 2,
                },
            ]
        if not found and reason == "go_interface_method":
            targets = self.interfaces.implementations(path, self._callee(path, call))
            found = [
                {
                    **edge,
                    "called_name": name,
                    "called_file_path": declared_in,
                    "called_line_number": line,
                    "resolution_tier": 4 if is_the_only_one else 8,  # of several each one may run
                    "resolution_method": "go_interface",
                }
                for (declared_in, name, line), is_the_only_one in targets.items()
            ]
        if not found and diagnostics is not None:
            diagnostics.append(
                {
                    "reason": reason,
                    "caller_name": caller_name,
                    "caller_file_path": path,
                    "line_number": edge["line_number"],
                    "full_call_name": edge["full_call_name"],
                    "call_kind": call.get("call_kind", "call"),
                }
            )
        return found
