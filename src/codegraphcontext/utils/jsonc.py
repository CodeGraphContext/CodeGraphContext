"""JSON with comments and trailing commas, as VS Code settings and tsconfig.json are written."""

import re


def strip_jsonc(text: str) -> str:
    """Drop // and /* */ comments and trailing commas from a JSONC document.

    VS Code and its forks write settings.json as JSONC. json.loads rejects both,
    and treating that rejection as "no settings yet" discards the user's file.
    """
    out = []
    i, n = 0, len(text)
    in_string = escaped = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if text.startswith("//", i):
            i = text.find("\n", i)
            if i == -1:
                break
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        out.append(ch)
        i += 1
    stripped = "".join(out)
    # A trailing comma before } or ] is legal JSONC, not JSON.
    return re.sub(r",(\s*[}\]])", r"\1", stripped)
