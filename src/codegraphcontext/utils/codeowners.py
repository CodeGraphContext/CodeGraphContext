"""GitHub CODEOWNERS discovery, parsing, and ownership resolution.

This module is deliberately database-independent: it resolves ownership from a
local repository's CODEOWNERS file. It is safe to import from both the CLI and
the MCP server without initializing any graph backend.

Matching follows GitHub's documented CODEOWNERS semantics rather than naive
globbing. See:
https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# GitHub rejects CODEOWNERS files larger than this.
MAX_CODEOWNERS_BYTES = 3 * 1024 * 1024

_CODEOWNERS_LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")


@dataclass
class CodeownersDiagnostic:
    line: Optional[int]
    message: str
    raw: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"line": self.line, "message": self.message, "raw": self.raw}


@dataclass
class CodeownersRule:
    pattern: str
    owners: List[str]
    line_number: int
    compiled: Optional[re.Pattern] = None
    compile_error: Optional[str] = None


class CodeownersError(ValueError):
    """Raised for invalid inputs such as repository-root traversal."""


def find_repo_root(start: Path) -> Optional[Path]:
    """Walk upward from *start* looking for a repository root.

    A directory is considered a root if it contains a ``.git`` entry or one of
    the supported CODEOWNERS locations.
    """
    probe = Path(start).resolve()
    if probe.is_file():
        probe = probe.parent
    current = probe
    while True:
        if (current / ".git").exists():
            return current
        for loc in _CODEOWNERS_LOCATIONS:
            if (current / loc).is_file():
                return current
        if current.parent == current:
            return None
        current = current.parent


def discover_codeowners(repo_root: Path) -> Optional[Path]:
    """Return the first CODEOWNERS file in GitHub's precedence order.

    A candidate that is a symlink resolving outside *repo_root* is skipped, so
    an external file cannot be read through CODEOWNERS discovery.
    """
    root = Path(repo_root).resolve()
    for loc in _CODEOWNERS_LOCATIONS:
        candidate = root / loc
        if not candidate.is_file():
            continue
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (ValueError, OSError):
            # External symlink (or unreadable): skip this location.
            continue
        return candidate
    return None


def _is_valid_owner(token: str) -> bool:
    token = token.strip()
    if not token:
        return False
    if token.startswith("@"):
        rest = token[1:]
        if not rest:
            return False
        if "/" in rest:
            org, team = rest.split("/", 1)
            if not org or not team or "/" in team:
                return False
            return bool(re.fullmatch(r"[\w.\-]+", org)) and bool(re.fullmatch(r"[\w.\-]+", team))
        return bool(re.fullmatch(r"[\w.\-]+", rest))
    # email
    if "@" in token:
        local, _, domain = token.partition("@")
        if not local or not domain or "." not in domain:
            return False
        if " " in token:
            return False
        return True
    return False


def _strip_inline_comment(line: str) -> str:
    """Strip a trailing inline comment (unescaped ``#`` preceded by whitespace)."""
    i = 0
    n = len(line)
    # track backslash
    while i < n:
        c = line[i]
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        if c == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
        i += 1
    return line


def _tokenize_rule(line: str) -> List[str]:
    """Tokenize a rule line, honoring backslash-escaped spaces."""
    tokens: List[str] = []
    current: List[str] = []
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c == "\\" and i + 1 < n and line[i + 1] == " ":
            current.append(" ")
            i += 2
            continue
        if c.isspace():
            if current:
                tokens.append("".join(current))
                current = []
            i += 1
            continue
        current.append(c)
        i += 1
    if current:
        tokens.append("".join(current))
    return tokens


def _translate_segment(seg: str) -> str:
    """Translate a single path segment's wildcards into regex.

    CODEOWNERS does not support character ranges (``[...]``); a literal bracket
    is therefore escaped rather than interpreted.
    """
    i, n = 0, len(seg)
    res = ""
    while i < n:
        c = seg[i]
        i += 1
        if c == "*":
            res += "[^/]*"
        elif c == "?":
            res += "[^/]"
        elif c == "\\":
            if i < n:
                res += re.escape(seg[i])
                i += 1
            else:
                res += re.escape("\\")
        else:
            res += re.escape(c)
    return res


def _normalize_double_stars(pat: str) -> str:
    """Normalize consecutive-asterisk runs.

    Only a run of exactly two asterisks that is a standalone path segment
    (bounded by ``/`` or string boundaries) keeps recursive ``**`` semantics.
    Every other run of asterisks collapses to a single ordinary ``*``.
    """
    result: list[str] = []
    i = 0
    n = len(pat)
    while i < n:
        if pat[i] == "*":
            j = i
            while j < n and pat[j] == "*":
                j += 1
            run_len = j - i
            prev_ok = i == 0 or pat[i - 1] == "/"
            next_ok = j == n or pat[j] == "/"
            if run_len == 2 and prev_ok and next_ok:
                result.append("**")
            else:
                result.append("*")
            i = j
            continue
        result.append(pat[i])
        i += 1
    return "".join(result)


def _compile_pattern(pattern: str) -> Tuple[Optional[re.Pattern], Optional[str]]:
    """Compile a CODEOWNERS pattern into a regex. Returns (regex, error)."""
    if not pattern:
        return None, "empty pattern"
    dir_only = pattern.endswith("/")
    pat = pattern[:-1] if dir_only else pattern
    if not pat:
        return None, "empty pattern"
    anchored = pat.startswith("/")
    if anchored:
        pat = pat[1:]
    if not pat:
        return None, "empty pattern"
    # A slash anywhere (other than a stripped trailing one) anchors the pattern.
    if "/" in pat:
        anchored = True

    # Only standalone ** keeps recursive semantics; collapse the rest.
    pat = _normalize_double_stars(pat)

    raw_segments = pat.split("**")
    segments = [s.strip("/") for s in raw_segments]
    translated = [_translate_segment(s) if s else "" for s in segments]

    parts = [translated[0]]
    for left, right in zip(translated, translated[1:]):
        if not left:
            parts.append(r"(?:.*/)?" if right else ".*")
        elif not right:
            parts.append("/.*")
        else:
            parts.append(r"/(?:.*/)?")
        parts.append(right)
    regex_str = "".join(parts)

    if anchored:
        regex_str = r"\A" + regex_str
    else:
        regex_str = r"(?:\A|.*/)" + regex_str

    # Directory-content implication: only explicit directory patterns (trailing
    # slash) and patterns whose final segment is a literal (no wildcard) may
    # also match everything beneath them. A trailing wildcard such as `*` or `?`
    # matches a single path segment and must NOT cross into nested directories
    # (e.g. `docs/*` matches `docs/x.md` but not `docs/a/b.md`).
    stripped = pat.rstrip("/")
    last_segment = stripped.rsplit("/", 1)[-1] if "/" in stripped else stripped
    has_wildcard = any(ch in last_segment for ch in "*?") or "[" in last_segment
    is_explicit_dir = pattern.endswith("/")
    has_double_star = "**" in pattern

    if is_explicit_dir or (not has_wildcard and not has_double_star):
        regex_str = regex_str + r"(/.*)?\Z"
    else:
        regex_str = regex_str + r"\Z"

    try:
        return re.compile(regex_str), None
    except re.error as exc:
        return None, f"invalid pattern: {exc}"


def parse_codeowners(path: Path) -> Tuple[List[CodeownersRule], List[CodeownersDiagnostic]]:
    """Parse a CODEOWNERS file into rules and diagnostics."""
    rules: List[CodeownersRule] = []
    diagnostics: List[CodeownersDiagnostic] = []

    try:
        size = path.stat().st_size
    except OSError as exc:
        diagnostics.append(CodeownersDiagnostic(None, f"cannot stat file: {exc}", ""))
        return rules, diagnostics
    if size > MAX_CODEOWNERS_BYTES:
        diagnostics.append(CodeownersDiagnostic(None, f"CODEOWNERS file exceeds {MAX_CODEOWNERS_BYTES} bytes", ""))
        return rules, diagnostics

    try:
        text = path.read_text(encoding="utf-8-sig", errors="surrogateescape")
    except OSError as exc:
        diagnostics.append(CodeownersDiagnostic(None, f"cannot read file: {exc}", ""))
        return rules, diagnostics

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        if stripped.startswith("\\#"):
            diagnostics.append(
                CodeownersDiagnostic(line_number, "escaped leading hash patterns are not supported", raw_line)
            )
            continue
        # inline comment
        code_part = _strip_inline_comment(raw_line)
        if not code_part.strip():
            continue
        tokens = _tokenize_rule(code_part.strip())
        if not tokens:
            continue
        pattern = tokens[0]
        owner_tokens = tokens[1:]
        valid_owners = [t for t in owner_tokens if _is_valid_owner(t)]
        invalid_owners = [t for t in owner_tokens if not _is_valid_owner(t)]

        if invalid_owners:
            diagnostics.append(
                CodeownersDiagnostic(
                    line_number,
                    f"invalid owner(s): {', '.join(invalid_owners)}; rule skipped",
                    raw_line,
                )
            )
            # skip the entire rule when any owner token is invalid
            continue

        if not pattern:
            diagnostics.append(CodeownersDiagnostic(line_number, "missing pattern", raw_line))
            continue

        if pattern.startswith("!"):
            diagnostics.append(
                CodeownersDiagnostic(
                    line_number,
                    "negation patterns are not supported by CODEOWNERS",
                    raw_line,
                )
            )
            continue

        # An ownerless rule is valid: it explicitly removes inherited ownership.
        # owners=[] is intentional and participates in last-match-wins.

        compiled, err = _compile_pattern(pattern)
        if err:
            diagnostics.append(CodeownersDiagnostic(line_number, err, raw_line))
            # still record rule? skip compilation failure
            rules.append(
                CodeownersRule(
                    pattern=pattern,
                    owners=valid_owners,
                    line_number=line_number,
                    compiled=None,
                    compile_error=err,
                )
            )
            continue

        rules.append(
            CodeownersRule(
                pattern=pattern,
                owners=valid_owners,
                line_number=line_number,
                compiled=compiled,
            )
        )

    return rules, diagnostics


def _resolve_under_root(repo_root: Path, target: Path) -> Path:
    root = repo_root.resolve()
    resolved = target.resolve() if target.is_absolute() else (root / target).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise CodeownersError(f"path escapes repository root: {target}")
    return resolved


def resolve_code_owners(repo_root: Any, target_path: Any) -> Dict[str, Any]:
    """Resolve CODEOWNERS ownership for *target_path* within *repo_root*."""
    try:
        root = Path(repo_root).resolve()
    except (TypeError, ValueError, OSError) as exc:
        return {"path": str(target_path), "error": f"invalid repository root: {exc}"}

    if not root.is_dir():
        return {"path": str(target_path), "error": f"repository root does not exist: {root}"}

    # Validate target path safety.
    try:
        raw_target = Path(target_path)
    except (TypeError, ValueError) as exc:
        return {"path": str(target_path), "error": f"invalid target path: {exc}"}

    # Logical (requested) relative path used for matching. Reject traversal
    # components without resolving symlinks, so the requested path is preserved.
    try:
        if raw_target.is_absolute():
            try:
                logical = raw_target.relative_to(root)
            except ValueError:
                raise CodeownersError("path escapes repository root")
        else:
            logical = raw_target
        parts = [p for p in logical.parts if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise CodeownersError("path traversal is not allowed")
        logical = Path(*parts) if parts else Path(".")
    except CodeownersError as exc:
        return {"path": str(target_path), "error": str(exc)}

    rel = logical.as_posix()
    if rel in ("", "."):
        rel = "."

    # Physical containment check (follows symlinks) to reject external traversal.
    try:
        physical = (root / logical).resolve() if not raw_target.is_absolute() else raw_target.resolve()
        physical.relative_to(root.resolve())
    except (ValueError, OSError):
        return {"path": str(target_path), "error": "path escapes repository root"}

    file_exists = physical.exists()

    # Detect an external CODEOWNERS symlink for a clear diagnostic.
    external_symlink_loc = None
    for loc in _CODEOWNERS_LOCATIONS:
        cand = root / loc
        if cand.is_file() or cand.is_symlink():
            try:
                if cand.is_symlink():
                    resolved = cand.resolve()
                    try:
                        resolved.relative_to(root)
                    except ValueError:
                        external_symlink_loc = loc
                        break
            except OSError:
                external_symlink_loc = loc
                break

    source = discover_codeowners(root)
    if source is None:
        diags = []
        if external_symlink_loc is not None:
            diags.append(
                {
                    "line": None,
                    "message": f"CODEOWNERS at {external_symlink_loc} resolves outside repository root; ignored",
                    "raw": "",
                }
            )
        return {
            "path": rel,
            "owned": False,
            "owners": [],
            "matched_pattern": None,
            "source_file": None,
            "rule_line": None,
            "file_exists": file_exists,
            "diagnostics": diags,
        }

    source_rel = source.relative_to(root).as_posix()
    rules, diagnostics = parse_codeowners(source)

    winning: Optional[CodeownersRule] = None
    for rule in rules:
        if rule.compiled is None:
            continue
        if rule.compiled.search(rel):
            winning = rule

    diag_list = [d.to_dict() for d in diagnostics]

    if winning is None:
        return {
            "path": rel,
            "owned": False,
            "owners": [],
            "matched_pattern": None,
            "source_file": source_rel,
            "rule_line": None,
            "file_exists": file_exists,
            "diagnostics": diag_list,
        }

    is_owned = bool(winning.owners)
    return {
        "path": rel,
        "owned": is_owned,
        "owners": list(winning.owners),
        "matched_pattern": winning.pattern,
        "source_file": source_rel,
        "rule_line": winning.line_number,
        "file_exists": file_exists,
        "diagnostics": diag_list,
    }
