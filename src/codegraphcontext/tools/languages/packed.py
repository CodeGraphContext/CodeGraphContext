# src/codegraphcontext/tools/languages/packed.py
"""Facts about the inside of functions, kept small between two runs of the resolver.

A watcher keeps the parsed data of every file; what only the resolver of one file reads, and only
while it runs, waits as one compressed string instead of many small tuples.
"""

import marshal
import zlib
from typing import Any


def pack(value: Any) -> str:
    """*value*, made of plain containers, strings and numbers, as text; what is one object in it stays one."""
    return zlib.compress(marshal.dumps(value, 4), 1).decode("latin-1")


def unpack(text: str) -> Any:
    return marshal.loads(zlib.decompress(text.encode("latin-1")))
