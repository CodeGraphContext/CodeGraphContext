# src/codegraphcontext/tools/indexing/resolution/c_conditions.py
"""Which lines of a C file a build compiles, by its `#if` directives.

System headers are not read, so an unknown macro counts as undefined; what this tells may only
rank definitions of one name against each other, never rule one out.
"""

from __future__ import annotations

import bisect
import re
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

_DIRECTIVE = re.compile(
    r"^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif|define|undef|include)\b((?:\\\r?\n|[^\n])*)",
    re.MULTILINE,
)
_TOKEN = re.compile(r"defined\b|\d\w*|\w+|&&|\|\||[<>=!]=|[-+*/%<>!()]")
_COMMENT_OR_STRING = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.DOTALL)
_PREDEFINED = {
    "linux": "__linux__ __linux linux __gnu_linux__ __ELF__",
    "android": "__ANDROID__ __linux__ __linux linux __ELF__",
    "windows": "_WIN32 WIN32 __WIN32__ _WIN64 __MINGW32__ __MINGW64__",
    "darwin": "__APPLE__ __MACH__",
    "ios": "__APPLE__ __MACH__",
    "freebsd": "__FreeBSD__",
    "netbsd": "__NetBSD__",
    "openbsd": "__OpenBSD__",
    "dragonfly": "__DragonFly__",
    "solaris": "__sun __sun__",
    "unix": "__unix__ __unix unix",
    "amd64": "__x86_64__ __x86_64 __amd64__ __LP64__ _LP64 __SSE2__",
    "arm64": "__aarch64__ __LP64__ _LP64 __ARM_NEON",
    "386": "__i386__ __i386",
    "arm": "__arm__",
}
_LEVELS = (("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"), ("*", "/", "%"))
_OPERATIONS: Dict[str, Callable[[int, int], int]] = {
    "||": lambda a, b: int(bool(a or b)),
    "&&": lambda a, b: int(bool(a and b)),
    "==": lambda a, b: int(a == b),
    "!=": lambda a, b: int(a != b),
    "<": lambda a, b: int(a < b),
    ">": lambda a, b: int(a > b),
    "<=": lambda a, b: int(a <= b),
    ">=": lambda a, b: int(a >= b),
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
    "/": lambda a, b: a // b if b else 0,
    "%": lambda a, b: a % b if b else 0,
}


def without_comments(code: str) -> str:
    """*code* with its comments blank; every line keeps its number."""
    return _COMMENT_OR_STRING.sub(
        lambda found: "\n" * found[0].count("\n") + " " if found[0].startswith("/") else found[0], code
    )


def _number(text: str) -> int:
    digits = re.match(r"0[xX][0-9a-fA-F]+|\d+", text)
    try:
        return int(digits[0], 0) if digits else 0
    except ValueError:  # 0755
        return int(digits[0], 8) if set(digits[0]) <= set("01234567") else 0


def _value(expression: str, macros: Dict[str, str], within: int = 0) -> Optional[int]:
    """The value of an `#if` expression, None where it is not a plain one."""
    tokens = _TOKEN.findall(expression.replace("\\\n", " "))[::-1]

    def operand() -> int:
        token = tokens.pop()
        if token == "!":
            return int(not operand())
        if token in "+-":
            return operand() * (-1 if token == "-" else 1)
        if token == "(":
            value = binary(0)
            if tokens.pop() != ")":
                raise ValueError(expression)
            return value
        if token == "defined":
            name = tokens.pop()
            if name == "(":
                name = tokens.pop()
                tokens.pop()
            return int(name in macros)
        if token[0].isdigit():
            return _number(token)
        if not (token[0].isalpha() or token[0] == "_") or (tokens and tokens[-1] == "("):
            raise ValueError(expression)  # a macro with arguments
        if token not in macros:
            return 0
        value = _value(macros[token], macros, within + 1) if within < 8 else None  # `#define A B`, `#define B A`
        if value is None:
            raise ValueError(expression)
        return value

    def binary(level: int) -> int:
        if level == len(_LEVELS):
            return operand()
        value = binary(level + 1)
        while tokens and tokens[-1] in _LEVELS[level]:
            operation = _OPERATIONS[tokens.pop()]
            value = operation(value, binary(level + 1))
        return value

    try:
        value = binary(0)
    except (IndexError, ValueError, RecursionError):
        return None
    return None if tokens else value


class CompiledLines:
    """The lines that a compiler reads for one C file, or the C code of a Go file, and what it includes.

    *text* gives the code of a file without its comments, *include* the file an `#include` of a file means.
    """

    def __init__(
        self,
        path: str,
        tags: FrozenSet[str],
        defines: Dict[str, str],
        text: Callable[[str], str],
        include: Callable[[str, str], Optional[str]],
    ):
        self._text, self._include = text, include
        self.macros = {"__GNUC__": "13", "__STDC__": "1", "__STDC_VERSION__": "201710"}
        if not path.endswith((".c", ".go")):
            self.macros["__cplusplus"] = "201703"
        for tag in tags - {"linux"} if "android" in tags else tags:  # which has a macro of the GNU library
            self.macros.update(dict.fromkeys(_PREDEFINED.get(tag, "").split(), "1"))
        self.macros.update(defines)
        # a file may be included for its declarations and again for its code
        self._changes: Dict[str, List[Tuple[List[int], List[bool]]]] = {}
        self._read(path)

    def __contains__(self, place: Tuple[str, int]) -> bool:
        """Whether line *place[1]* of the file *place[0]* is compiled."""
        path, line = place
        return any(compiled[bisect.bisect_right(lines, line) - 1] for lines, compiled in self._changes.get(path, ()))

    def _read(self, path: str) -> None:
        text, lines, compiled = self._text(path), [1], [True]
        self._changes.setdefault(path, []).append((lines, compiled))
        # of every open `#if`: whether the code around is compiled, and whether a branch was taken
        around: List[List[bool]] = []
        now, line, offset = True, 1, 0
        for match in _DIRECTIVE.finditer(text):
            word, rest = match.group(1), match.group(2)
            line += text.count("\n", offset, match.start())
            offset = match.start()
            if word in ("if", "ifdef", "ifndef"):
                value = self._holds(word, rest) if now else 0
                around.append([now, value == 1])
                now = now and value != 0
            elif word in ("elif", "else") and around:
                outer, taken = around[-1]
                value = 0 if not outer or taken else 1 if word == "else" else self._holds("if", rest)
                around[-1][1] = taken or value == 1
                now = value != 0
            elif word == "endif" and around:
                now = around.pop()[0]
            elif now:
                self._act(word, rest, path)
                continue
            else:
                continue
            lines.append(line)
            compiled.append(now)

    def _holds(self, word: str, rest: str) -> int:
        """1 or 0, and -1 where it cannot be told: then both branches count as compiled."""
        if word == "if":
            value = _value(rest, self.macros)
            return -1 if value is None else int(value != 0)
        names = rest.split(None, 1)
        return int((bool(names) and names[0] in self.macros) == (word == "ifdef"))

    def _act(self, word: str, rest: str, path: str) -> None:
        if word == "include":
            file = self._include(path, rest.strip().strip('<>"'))
            times = len(self._changes.get(file, ())) if file else 3
            if times == 0 or (times < 3 and "#pragma once" not in self._text(file)[:4096]):
                self._read(file)
            return
        name = re.match(r"\s*(\w+)(.*)", rest, re.DOTALL)
        if name and word == "define":
            self.macros[name[1]] = name[2].strip()
        elif name:
            self.macros.pop(name[1], None)
