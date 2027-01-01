# src/codegraphcontext/tools/languages/conditionals.py
"""Source code without `#if`, `#else` and `#endif`, for grammars that cannot read across them."""
import re
from typing import List


def blank(text: bytes) -> bytes:
    return re.sub(rb"[^\r\n]", b" ", text)


def _is_complete(branch: bytes, tokens: "re.Pattern[bytes]") -> bool:
    """Whether the code of one branch is whole statements or declarations."""
    code = tokens.sub(
        lambda m: m[0] if m["directive"] is None and m[0][:1] not in b"/\"'R$@" else b" ", branch).strip()
    depth = 0
    for bracket in re.findall(rb"[()\[\]{}]", code):
        depth += 1 if bracket in b"([{" else -1
        if depth < 0:
            return False
    return depth == 0 and not re.match(rb"else\b", code) and code[-1:] in {b"", b";", b"}", b":"}


def blank_conditionals(source: bytes, tokens: "re.Pattern[bytes]") -> bytes:
    """*source* without its conditional directives; no offset changes.

    The code of every branch stays where each of them is complete by itself. Where a condition
    cuts through a statement or a block, only the first branch stays. *tokens* finds the
    comments, strings, brackets and, as the group ``directive``, the directives of the language.
    """
    result = bytearray(source)
    levels: List[List[int]] = []  # for each open #if, where its branches start, then end
    for match in tokens.finditer(source):
        directive = match["directive"]
        if directive in {b"if", b"ifdef", b"ifndef"}:
            levels.append([match.end()])
        elif directive in {b"else", b"elif", b"elifdef", b"elifndef", b"endif"} and levels:
            levels[-1] += [match.start(), match.end()]
        else:
            continue
        if directive == b"endif" and levels:
            spans = levels.pop()
            branches = list(zip(spans[::2], spans[1::2]))
            dropped = []
            if re.search(rb"#[ \t]*if[ \t]+(?:0|false)[ \t]*$", source[max(0, branches[0][0] - 40):branches[0][0]]):
                dropped = [branches.pop(0)]
            if len(branches) > 1 and not all(_is_complete(bytes(result[start:end]), tokens) for start, end in branches):
                dropped += branches[1:]
            for start, end in dropped:
                result[start:end] = blank(source[start:end])
        result[match.start():match.end()] = blank(match[0])
    return bytes(result)
