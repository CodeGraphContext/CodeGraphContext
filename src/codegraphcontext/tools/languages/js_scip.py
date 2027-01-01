# src/codegraphcontext/tools/languages/js_scip.py
"""What scip-typescript does differently from the JavaScript and TypeScript parsers."""

import re
from typing import Optional

#: It lists `const f = () => ...` as a variable and unnamed functions not at all.
SCIP_OMITS_FUNCTIONS = True

_CALLABLE = re.compile(r"(?:`((?:[^`]|``)+)`|([\w$]+))\((?:\+\d+)?\)\.$")
_ACCESSOR = re.compile(r"^<(?:get|set)>")


def scip_function_name(symbol: str) -> Optional[str]:
    """The name in the source of a function symbol: `<get>size` is size, `#run` a private method."""
    match = _CALLABLE.search(symbol)
    if not match:
        return None
    name = match.group(2) or match.group(1).replace("``", "`")
    return "constructor" if name == "<constructor>" else _ACCESSOR.sub("", name)
