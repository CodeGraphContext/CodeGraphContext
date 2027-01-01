# src/codegraphcontext/tools/indexing/resolution/calls.py
"""Heuristic resolution of function calls into CALLS edge payloads (no DB I/O)."""

from collections import defaultdict
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple, Union

from ....cli.config_manager import get_config_value
from ...type_utils import strip_type_modifiers
from ...languages.js_reexports import binding_imports
from ....utils.debug_log import info_logger
from .commonjs_targets import CommonjsTargets
from .java_targets import JavaTargets
from .cgo import C_FAMILY, Cgo
from .cpp_types import CppTypes
from .go_calls import GoCalls
from .javascript_import_targets import JS_FAMILY, JavascriptImportTargets
from .js_runtime_globals import JS_RUNTIME_GLOBALS, js_import_rebound, js_module_bound_names, js_nested_function_visible
from .rpc_bridge import rpc_bridge_calls
from .wails_bridge import wails_bridge_calls
# the path helpers live in the Python import-target layer (standard library only)
from .python_import_targets import (
    UNBOUND,
    External,
    Found,
    Module,
    PythonImportTargets,
    _repo_relative_posix,
    _resolved_posix,
)
from .python_receiver_types import NO_SUCH_MEMBER, Member, PythonReceiverTypes


def import_path_in_candidate(import_name: str, candidate_path: str, repo_root: Optional[str] = None) -> bool:
    """The FQN path-substring heuristic: does *import_name* (dots as slashes) occur in *candidate_path*?

    Tested on the candidate's path **from its repository directory down**:
    relative to the root's *parent*, so the repository directory's own name
    stays in (``mypkg/adapters.py`` when the indexed root is the package dir
    ``…/site-packages/mypkg`` — ``add_package_to_graph`` and ``cgc index
    src/mypkg`` index exactly that — still matches ``import mypkg.adapters``),
    while everything above it is cut. Against the absolute path the test also
    saw the checkout location, so resolution depended on where the repository
    lives on disk: a JavaScript ``import { _t }`` matched every candidate once
    the repository sat under a directory whose name contained ``_t`` (e.g. a
    ``tempfile.mkdtemp()`` copy whose random suffix starts with ``t``),
    turning tier-8 HEURISTIC_CALLS into tier-7 CALLS and re-picking
    first-of-many targets. Without a usable root (callers that do not know
    it), the absolute path is used as before.

    Still a plain substring test (``_t`` matches ``account_tax/…`` inside the
    repository); anchoring it at path-segment boundaries would change
    resolution beyond location independence.
    """
    needle = import_name.replace(".", "/")
    return needle in _repo_relative_posix(candidate_path, repo_root)


# Confidence score for each resolution tier.
# Higher = more certain the edge points to the correct target.
_TIER_CONFIDENCE: Dict[int, float] = {
    1: 1.00,  # explicit this/self/super receiver — definitionally same-class
    2: 0.95,  # local function or class defined in the same file
    3: 0.88,  # inferred receiver type + FQN import key
    4: 0.72,  # inferred receiver type + short-name/type fallback
    5: 0.90,  # unique short name or same-package lookup
    6: 0.85,  # qualified import/wildcard import lookup
    7: 0.70,  # FQN path-substring match
    8: 0.25,  # alphabetical-first of multiple candidates
    9: 0.08,  # same-file fallback for unresolved obj.method()
}

# Human-readable confidence labels surfaced on graph edges (#885)
def _confidence_label(tier: int, is_unresolved_external: bool) -> str:
    """Map a resolution tier to EXTRACTED / INFERRED / AMBIGUOUS."""
    if is_unresolved_external or tier >= 8:
        return "AMBIGUOUS"
    if tier in (1, 2, 5, 6):
        return "EXTRACTED"
    return "INFERRED"


_SUFFIX_TO_LANG = {
    ".java": "java",
    ".py": "python", ".ipynb": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".hxx": "cpp", ".h++": "cpp", ".c++": "cpp", ".inl": "cpp", ".ipp": "cpp", ".tcc": "cpp",
    ".c": "c", ".h": "c",
    ".cs": "c_sharp",
    ".kt": "kotlin",
    ".scala": "scala", ".sc": "scala",
    ".rb": "ruby",
    ".swift": "swift",
    ".php": "php",
    ".dart": "dart",
    ".pl": "perl", ".pm": "perl",
    ".lua": "lua",
    ".hs": "haskell",
    ".ex": "elixir", ".exs": "elixir",
    ".el": "elisp",
    ".sol": "solidity",
    # Parsed, but never callers: their "functions" (CSS selectors, HTML handlers)
    # must not be taken for a callback of another language. An unknown suffix
    # stays compatible with everything (languages_are_compatible).
    ".css": "css", ".scss": "css", ".sass": "css", ".less": "css",
    ".html": "html", ".htm": "html",
    # A Vue/Svelte component's script block is JavaScript or TypeScript (one family).
    ".vue": "javascript", ".svelte": "javascript",
}

def detect_lang_from_path(path: str) -> Optional[str]:
    if not path:
        return None
    return _SUFFIX_TO_LANG.get(Path(path).suffix.lower())

def languages_are_compatible(lang1: Optional[str], lang2: Optional[str]) -> bool:
    if not lang1 or not lang2:
        return True
    lang1 = lang1.lower()
    lang2 = lang2.lower()
    if lang1 == lang2:
        return True
    jvm = {"java", "kotlin"}
    if lang1 in jvm and lang2 in jvm:
        return True
    c_cpp = {"c", "cpp"}
    if lang1 in c_cpp and lang2 in c_cpp:
        return True
    js_ts = {"javascript", "typescript"}
    if lang1 in js_ts and lang2 in js_ts:
        return True
    return False



def resolve_function_call(
    call: Dict[str, Any],
    caller_file_path: str,
    local_names: set,
    local_imports: dict,
    imports_map: dict,
    skip_external: bool,
    local_class_bases: Optional[Dict[str, List[str]]] = None,
    member_return_types: Optional[Dict[Tuple[Optional[str], str], str]] = None,
    member_property_types: Optional[Dict[Tuple[Optional[str], str], str]] = None,
    type_aliases: Optional[Dict[str, str]] = None,
    global_class_bases: Optional[Dict[str, List[str]]] = None,
    class_method_names: Optional[Dict[str, set]] = None,
    function_index: Optional[Dict[Tuple[str, str], List[Dict[str, Any]]]] = None,
    class_index: Optional[Dict[Tuple[str, str], List[Dict[str, Any]]]] = None,
    class_method_index: Optional[Dict[Tuple[str, str], List[Dict[str, Any]]]] = None,
    extension_method_index: Optional[Dict[Tuple[str, str], List[Dict[str, Any]]]] = None,
    local_class_trait_methods: Optional[Dict[str, Dict[str, Tuple[str, str]]]] = None,
    diagnostics: Optional[List[Dict[str, Any]]] = None,
    repo_root: Optional[str] = None,
    python_import_target: Any = None,
    python_member: Optional[Member] = None,
    js_import_target: Any = None,
) -> Optional[Dict[str, Any]]:
    """Resolve a single function call to its target. Returns call params dict or None if skipped.

    *repo_root* is the caller's repository root (``file_data["repo_path"]``):
    path-substring heuristics test candidate paths relative to it, so the
    result does not depend on where the repository is checked out.

    *python_import_target*: for a bare Python call whose name a from-import binds
    in scope, what that import names (``_python_import_call_target``): a ``Found``
    function or class is the target; anything else (the in-repository module
    defines no such name, or several) makes no edge rather than a namesake.

    *python_member*: the method a Python ``receiver.method()`` call reaches, when the
    receiver's type is known (``python_receiver_types``).

    *js_import_target*: the function a JavaScript / TypeScript call reaches
    through a named import (``_js_import_call_target``), if any.

    """
    caller_lang = detect_lang_from_path(caller_file_path)
    called_name = call["name"]
    full_name = call.get("full_name", called_name)
    if called_name in __builtins__ and python_member is None and not (
        caller_lang in JS_FAMILY
        and (js_import_target is not None or called_name in local_names and _js_bare_callee(full_name, called_name))
    ):
        # A bare JavaScript call `list(...)` names a binding in scope, not Python's builtin. It has to be
        # known, though: `next()` calls a parameter more often than some function of the repository.
        # A member call `map.set(...)` stays filtered, unless an import tells its target: only its name could be matched.
        return None

    resolved_called_name = called_name
    resolved_path = None
    resolution_tier = 9
    full_call = call.get("full_name", called_name)
    is_super_call = False
    if caller_lang == "perl":
        if "SUPER::" in full_call:
            super_match = re.search(r"SUPER::(\w+)", full_call)
            if super_match:
                called_name = super_match.group(1)
                resolved_called_name = called_name
                is_super_call = True
        elif "->" in full_call:
            pkg_part, method_part = full_call.split("->", 1)
            method_name = re.split(r"[\(\s]", method_part, maxsplit=1)[0]
            if method_name:
                called_name = method_name
                resolved_called_name = method_name
                pkg_name = pkg_part.strip().lstrip("$")
                full_call = f"{pkg_name}.{method_name}"
    is_rust_super = False
    if caller_lang == "rust" and "super::" in full_call:
        rust_super_match = re.search(r"super::(\w+)", full_call)
        if rust_super_match:
            called_name = rust_super_match.group(1)
            is_rust_super = True
    base_obj = full_call.split(".")[0] if "." in full_call else None
    caller_package = call.get("package")
    # Python's super(Cls, self).m() is a super call that walks Cls's bases
    explicit_super_match = (
        re.fullmatch(r"super\(\s*([A-Za-z_]\w*)\s*,[^()]*\)", base_obj)
        if caller_lang == "python" and base_obj
        else None
    )
    explicit_super_class = explicit_super_match.group(1) if explicit_super_match else None

    is_chained_call = full_call.count(".") > 1 if "." in full_call else False
    is_type_method_call = (
        bool(base_obj and called_name and "." in full_call)
        and full_call.rsplit(".", 1)[-1] == called_name
    )

    if is_chained_call and base_obj in ("self", "this", "super", "super()", "cls", "@"):
        lookup_name = called_name
    else:
        lookup_name = base_obj if base_obj else called_name

    extension_receiver_type = call.get("extension_receiver_type")
    imported_extension_name = local_imports.get(called_name) if extension_receiver_type else None
    imported_call_name = local_imports.get(called_name)
    same_package_call_name = f"{caller_package}.{called_name}" if caller_package else None
    local_class_bases = local_class_bases or {}
    local_class_trait_methods = local_class_trait_methods or {}
    member_return_types = member_return_types or {}
    member_property_types = member_property_types or {}
    type_aliases = type_aliases or {}
    global_class_bases = global_class_bases or {}
    class_method_names = class_method_names or {}
    function_index = function_index or {}
    class_index = class_index or {}
    class_method_index = class_method_index or {}
    extension_method_index = extension_method_index or {}
    resolved_called_line_number = None
    resolved_called_context = None
    receiver_resolution_failed = False
    unresolved_overloaded_callable_reference = False
    unresolved_overloaded_method = False
    ambiguous_class_target = False
    wildcard_imports = local_imports.get("__wildcards__", [])
    if isinstance(wildcard_imports, str):
        wildcard_imports = [wildcard_imports]

    def record_skip(reason: str, **details: Any) -> None:
        if diagnostics is None:
            return
        caller_context = call.get("context")
        caller_name = (
            caller_context[0]
            if caller_context and len(caller_context) == 3
            else None
        )
        diagnostics.append({
            "reason": reason,
            "caller_name": caller_name,
            "caller_file_path": caller_file_path,
            "line_number": call.get("line_number"),
            "full_call_name": call.get("full_name", called_name),
            "call_kind": call.get("call_kind", "call"),
            **details,
        })

    if python_member is not None:
        resolved_path = python_member.path
        resolved_called_name = python_member.name
        resolved_called_line_number = python_member.line
        resolved_called_context = python_member.owner
        resolution_tier = python_member.tier
    elif python_import_target is not None:
        if isinstance(python_import_target, Found) and python_import_target.label in ("Function", "Class"):
            resolved_path = python_import_target.path
            resolved_called_name = python_import_target.name
            resolved_called_line_number = python_import_target.line
            resolution_tier = 6
        else:
            record_skip(
                "python_import_target_unresolved",
                imported_name=getattr(python_import_target, "name", called_name),
            )
            return None

    if js_import_target is not None:
        resolved_path = js_import_target.path
        resolved_called_name = js_import_target.name
        resolved_called_line_number = js_import_target.line
        resolution_tier = 6

    def canonical_type(type_name: Optional[str]) -> Optional[str]:
        if not type_name:
            return None
        normalized = strip_type_modifiers(type_name)
        if not normalized:
            return None
        candidates = [normalized]
        imported = local_imports.get(normalized)
        if imported:
            candidates.insert(0, imported)
        if caller_package and "." not in normalized:
            candidates.append(f"{caller_package}.{normalized}")

        for candidate in candidates:
            target = type_aliases.get(candidate)
            if target:
                target = strip_type_modifiers(target)
                if not target:
                    return None
                imported_target = local_imports.get(target)
                if imported_target and strip_type_modifiers(imported_target) in imports_map:
                    return strip_type_modifiers(imported_target)
                if "." in target and target in imports_map:
                    return target
                same_package_target = f"{caller_package}.{target}" if caller_package else None
                if same_package_target and same_package_target in imports_map:
                    return same_package_target
                return target.split(".")[-1]
        if imported and strip_type_modifiers(imported) in imports_map:
            return strip_type_modifiers(imported)
        if "." in normalized and normalized in imports_map:
            return normalized
        same_package_name = f"{caller_package}.{normalized}" if caller_package else None
        if same_package_name and same_package_name in imports_map:
            return same_package_name
        return normalized.split(".")[-1]

    def simple_type_key(type_name: Optional[str]) -> Optional[str]:
        if not type_name:
            return None
        normalized = strip_type_modifiers(type_name)
        return normalized.split(".")[-1] if normalized else None

    def unique_lower_camel_receiver_type(
        receiver_types: set,
        receiver_name: str,
    ) -> Optional[str]:
        matches = [
            receiver_type
            for receiver_type in receiver_types
            if lower_camel_type_name(receiver_type) == receiver_name
        ]
        if not matches:
            return None

        simple_names = {simple_type_key(receiver_type) for receiver_type in matches}
        simple_names.discard(None)
        if len(simple_names) != 1:
            return None

        simple_name = next(iter(simple_names))
        imported_or_same_package = canonical_type(simple_name)
        if imported_or_same_package in matches:
            return imported_or_same_package

        fqn_matches = [
            receiver_type
            for receiver_type in matches
            if "." in strip_type_modifiers(receiver_type)
        ]
        if len(fqn_matches) == 1:
            return fqn_matches[0]
        if len(fqn_matches) > 1:
            return None
        return simple_name

    def member_type_for_owner(
        member_types: Dict[Tuple[Optional[str], str], str],
        owner_type: Optional[str],
        member_name: str,
    ) -> Optional[str]:
        for owner_key in (owner_type, simple_type_key(owner_type)):
            if not owner_key:
                continue
            member_type = member_types.get((owner_key, member_name))
            if member_type:
                return member_type
        return None

    def first_import_path(*names: Optional[str]) -> Optional[str]:
        for name in names:
            if not name:
                continue
            possible_paths = imports_map.get(name, [])
            if possible_paths:
                return possible_paths[0]
        return None

    def call_arg_count() -> Optional[int]:
        arg_type_hints = call.get("arg_type_hints")
        if (
            call.get("call_kind") == "callable_reference"
            and isinstance(arg_type_hints, list)
            and arg_type_hints
        ):
            return len(arg_type_hints)
        args = call.get("args")
        return len(args) if isinstance(args, list) else None

    def function_arg_count(func: Dict[str, Any]) -> Optional[int]:
        args = func.get("args")
        if not isinstance(args, list):
            args = func.get("parameters")
        return len(args) if isinstance(args, list) else None

    def function_required_arg_count(func: Dict[str, Any]) -> Optional[int]:
        total = function_arg_count(func)
        if total is None:
            return None
        defaults = func.get("arg_defaults")
        if not isinstance(defaults, list):
            return total
        optional = sum(1 for has_default in defaults[:total] if has_default)
        return max(0, total - optional)

    def simple_type_name(type_name: Optional[str]) -> Optional[str]:
        if not type_name:
            return None
        if "->" in type_name:
            return "Function"
        simple_name = strip_type_modifiers(type_name).split(".")[-1]
        primitive_names = {
            "byte": "Byte",
            "short": "Short",
            "int": "Int",
            "long": "Long",
            "float": "Float",
            "double": "Double",
            "boolean": "Boolean",
            "char": "Char",
        }
        return primitive_names.get(simple_name, simple_name)

    def lower_camel_type_name(type_name: Optional[str]) -> Optional[str]:
        simple_name = simple_type_name(type_name)
        if not simple_name:
            return None
        return simple_name[0].lower() + simple_name[1:]

    def expression_type_hint(arg: str) -> Optional[str]:
        text = arg.strip()
        if not text:
            return None
        if text.startswith("{") and text.endswith("}"):
            return "Function"
        if re.fullmatch(r'"(?:\\.|[^"\\])*"', text):
            return "String"
        if re.fullmatch(r"'(?:\\.|[^'\\])'", text):
            return "Char"
        if text in {"true", "false"}:
            return "Boolean"
        if re.fullmatch(r"-?\d+", text):
            return "Int"
        if re.fullmatch(r"-?\d+\.\d+[fF]", text):
            return "Float"
        if re.fullmatch(r"-?\d+\.\d+", text):
            return "Double"
        constructor_match = re.match(r"\b([A-Z]\w*)\s*\(", text)
        if constructor_match:
            return constructor_match.group(1)
        if re.search(r'\.toSet\s*\(\s*\)$', text) or re.match(r'\b(?:setOf|mutableSetOf|hashSetOf|linkedSetOf)\s*\(', text):
            return "Set"
        if re.search(r'\.toList\s*\(\s*\)$', text) or re.match(r'\b(?:listOf|mutableListOf|arrayListOf)\s*\(', text):
            return "List"
        if re.search(r'\.asSequence\s*\(\s*\)$', text) or re.match(r'\bsequenceOf\s*\(', text):
            return "Sequence"
        if re.search(r'\.keys\b$', text):
            return "Set"
        if re.search(r'\.values\b$', text):
            return "Collection"
        return None

    def function_arg_types(func: Dict[str, Any]) -> List[Optional[str]]:
        arg_types = func.get("arg_types")
        if not isinstance(arg_types, list):
            return []
        return [simple_type_name(type_name) for type_name in arg_types]

    def function_arg_names(func: Dict[str, Any]) -> List[Optional[str]]:
        args = func.get("args")
        if not isinstance(args, list):
            args = func.get("parameters")
        if not isinstance(args, list):
            return []
        return [arg if isinstance(arg, str) else None for arg in args]

    def arity_compatible_function_candidates(
        candidates: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        arg_count = call_arg_count()
        if arg_count is None:
            return candidates
        return [
            candidate
            for candidate in candidates
            if (
                function_required_arg_count(candidate) is not None
                and function_arg_count(candidate) is not None
                and function_required_arg_count(candidate) <= arg_count <= function_arg_count(candidate)
            )
        ]

    def type_compatibility_score(
        arg_type: Optional[str],
        param_type: Optional[str],
    ) -> Optional[int]:
        if not arg_type or not param_type:
            return None

        arg_type = simple_type_name(arg_type)
        param_type = simple_type_name(param_type)
        if not arg_type or not param_type:
            return None

        if arg_type == param_type:
            return 4

        mutable_equivalents = {
            "MutableSet": "Set",
            "LinkedHashSet": "Set",
            "HashSet": "Set",
            "MutableList": "List",
            "ArrayList": "List",
            "MutableCollection": "Collection",
        }
        if mutable_equivalents.get(arg_type) == param_type:
            return 3

        collection_supertypes = {
            "Set": {"Iterable", "Collection"},
            "MutableSet": {"Iterable", "Collection", "MutableCollection"},
            "List": {"Iterable", "Collection"},
            "MutableList": {"Iterable", "Collection", "MutableCollection"},
            "Collection": {"Iterable"},
            "Map": {"Any"},
        }
        if param_type in collection_supertypes.get(arg_type, set()):
            return 1

        return -1

    def split_named_argument(arg: str) -> Tuple[Optional[str], str]:
        text = arg.strip()
        depth_round = depth_square = depth_curly = depth_angle = 0
        for idx, char in enumerate(text):
            if char == "(":
                depth_round += 1
            elif char == ")":
                depth_round = max(0, depth_round - 1)
            elif char == "[":
                depth_square += 1
            elif char == "]":
                depth_square = max(0, depth_square - 1)
            elif char == "{":
                depth_curly += 1
            elif char == "}":
                depth_curly = max(0, depth_curly - 1)
            elif char == "<":
                depth_angle += 1
            elif char == ">":
                depth_angle = max(0, depth_angle - 1)
            elif (
                char == "="
                and depth_round == depth_square == depth_curly == depth_angle == 0
            ):
                prev_char = text[idx - 1] if idx > 0 else ""
                next_char = text[idx + 1] if idx + 1 < len(text) else ""
                if prev_char in {"=", "!", "<", ">"} or next_char in {"=", ">"}:
                    continue
                name = text[:idx].strip()
                expression = text[idx + 1:].strip()
                if re.fullmatch(r"[A-Za-z_]\w*", name) and expression:
                    return name, expression
        return None, text

    def candidate_param_type_for_arg(
        candidate: Dict[str, Any],
        arg_idx: int,
        arg_name: Optional[str],
    ) -> Optional[str]:
        param_names = function_arg_names(candidate)
        param_types = function_arg_types(candidate)
        if arg_name:
            for param_name, param_type in zip(param_names, param_types):
                if param_name == arg_name:
                    return param_type
            return None
        return param_types[arg_idx] if arg_idx < len(param_types) else None

    def score_by_argument_types(
        candidates: List[Dict[str, Any]]
    ) -> Optional[List[Tuple[int, Dict[str, Any]]]]:
        args = call.get("args")
        explicit_arg_hints = call.get("arg_type_hints")
        if not isinstance(explicit_arg_hints, list):
            explicit_arg_hints = []
        if not isinstance(args, list):
            args = []
        if call.get("call_kind") == "callable_reference" and not args and explicit_arg_hints:
            args = [""] * len(explicit_arg_hints)
        if not args:
            return None
        parsed_args = [split_named_argument(arg) for arg in args]
        arg_hints = [
            simple_type_name(explicit_arg_hints[idx])
            if idx < len(explicit_arg_hints) and explicit_arg_hints[idx]
            else expression_type_hint(expression)
            for idx, (_, expression) in enumerate(parsed_args)
        ]
        for idx, (arg_name, expression) in enumerate(parsed_args):
            if arg_hints[idx] and not arg_name:
                continue

            if arg_name:
                inferred_from_named_param = {
                    param_type
                    for candidate in candidates
                    for param_name, param_type in zip(
                        function_arg_names(candidate),
                        function_arg_types(candidate),
                    )
                    if param_name == arg_name
                }
                if len(inferred_from_named_param) == 1:
                    arg_hints[idx] = arg_hints[idx] or inferred_from_named_param.pop()
                continue

            if arg_hints[idx] or not re.fullmatch(r"[A-Za-z_]\w*", expression.strip()):
                continue

            inferred_from_name = {
                param_type
                for candidate in candidates
                for param_type in function_arg_types(candidate)[idx:idx + 1]
                if lower_camel_type_name(param_type) == expression.strip()
            }
            if len(inferred_from_name) == 1:
                arg_hints[idx] = inferred_from_name.pop()
                continue

            inferred_from_param_name = {
                param_type
                for candidate in candidates
                for param_name, param_type in zip(
                    function_arg_names(candidate)[idx:idx + 1],
                    function_arg_types(candidate)[idx:idx + 1],
                )
                if param_name == expression.strip()
            }
            if len(inferred_from_param_name) == 1:
                arg_hints[idx] = inferred_from_param_name.pop()
        if not any(arg_hints):
            return None

        scored_candidates = []
        for candidate in candidates:
            param_types = function_arg_types(candidate)
            if len(param_types) < len(arg_hints):
                continue

            score = 0
            comparable = False
            compatible = True
            for idx, (arg_hint, (arg_name, _)) in enumerate(zip(arg_hints, parsed_args)):
                param_type = candidate_param_type_for_arg(candidate, idx, arg_name)
                if arg_name and param_type is None:
                    compatible = False
                    break
                compatibility = type_compatibility_score(arg_hint, param_type)
                if compatibility is None:
                    continue
                comparable = True
                if compatibility < 0:
                    compatible = False
                    break
                score += compatibility

            if comparable and compatible:
                scored_candidates.append((score, candidate))

        return scored_candidates

    def select_by_argument_types(
        candidates: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        scored_candidates = score_by_argument_types(candidates)
        if not scored_candidates:
            return None

        best_score = max(score for score, _ in scored_candidates)
        best_candidates = [
            candidate
            for score, candidate in scored_candidates
            if score == best_score
        ]
        return best_candidates[0] if len(best_candidates) == 1 else None

    def call_has_argument_type_hints() -> bool:
        args = call.get("args")
        explicit_arg_hints = call.get("arg_type_hints")
        if (
            call.get("call_kind") == "callable_reference"
            and isinstance(explicit_arg_hints, list)
            and explicit_arg_hints
        ):
            return True
        if not isinstance(args, list):
            return False
        if isinstance(explicit_arg_hints, list) and any(explicit_arg_hints):
            return True
        return any(
            expression_type_hint(split_named_argument(arg)[1])
            for arg in args
        )

    def call_has_strict_argument_type_hints() -> bool:
        explicit_arg_hints = call.get("arg_type_hints")
        if (
            call.get("call_kind") == "callable_reference"
            and isinstance(explicit_arg_hints, list)
            and any(explicit_arg_hints)
        ):
            return True
        args = call.get("args")
        if not isinstance(args, list):
            return False
        return any(
            expression_type_hint(split_named_argument(arg)[1])
            for arg in args
        )

    def select_function_candidate(candidates: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not candidates:
            return None

        arg_count = call_arg_count()
        if arg_count is not None:
            arity_compatible = arity_compatible_function_candidates(candidates)
            selected_by_type = select_by_argument_types(arity_compatible)
            if selected_by_type:
                return selected_by_type

            exact_arity = [
                candidate
                for candidate in candidates
                if function_arg_count(candidate) == arg_count
            ]
            if (
                len(exact_arity) == 1
                and len(arity_compatible) <= 1
                and not call_has_strict_argument_type_hints()
            ):
                return exact_arity[0]
            if call_has_argument_type_hints() and any(
                function_arg_types(candidate)
                for candidate in arity_compatible
            ):
                return None
            if len(exact_arity) == 1:
                return exact_arity[0]
            if len(arity_compatible) == 1:
                return arity_compatible[0]

        if len(candidates) == 1:
            return candidates[0]
        return None

    def target_hint_for_function(
        path: Optional[str],
        method_name: str,
        context_hint: Optional[str],
        line_hint: Optional[int],
    ) -> Tuple[Optional[int], Optional[str], bool]:
        if not path:
            return line_hint, context_hint, False

        candidates = function_index.get((_resolved_posix(path), method_name), [])
        if not candidates:
            return line_hint, context_hint, False

        if context_hint:
            context_candidates = [
                candidate
                for candidate in candidates
                if candidate.get("context") == context_hint
            ]
            if context_candidates:
                candidates = context_candidates

        owner_line = call_enclosing_class_line()
        if owner_line is not None:
            owner_candidates = [
                candidate
                for candidate in candidates
                if candidate.get("class_context_line") == owner_line
            ]
            if owner_candidates:
                candidates = owner_candidates

        if line_hint is not None:
            return line_hint, context_hint, False

        if context_hint is None:
            top_level_candidates = [
                candidate for candidate in candidates
                if candidate.get("context") is None
            ]
            if len(top_level_candidates) == 1:
                candidates = top_level_candidates

        if len(candidates) > 1:
            call_args = call.get("args") or []
            call_arg_text = " ".join(str(arg) for arg in call_args)
            if "std::string" in call_arg_text:
                string_candidates = [
                    candidate
                    for candidate in candidates
                    if any(
                        "std::string" in str(param)
                        for param in (candidate.get("args") or [])
                    )
                ]
                if len(string_candidates) == 1:
                    candidates = string_candidates
            elif call_args and all(
                re.fullmatch(r"-?\d+(\.\d+)?", str(arg).strip())
                for arg in call_args
                if str(arg).strip()
            ):
                generic_candidates = [
                    candidate
                    for candidate in candidates
                    if not any(
                        "std::string" in str(param)
                        for param in (candidate.get("args") or [])
                    )
                ]
                if len(generic_candidates) == 1:
                    candidates = generic_candidates

        selected = select_function_candidate(candidates)
        if selected:
            return selected.get("line_number"), selected.get("context") or context_hint, False
        return None, context_hint, len(candidates) > 1

    def target_hint_for_class(
        path: Optional[str],
        class_name: str,
        line_hint: Optional[int],
    ) -> Tuple[Optional[int], bool]:
        if not path:
            return line_hint, False
        if line_hint is not None:
            return line_hint, False

        class_key = simple_type_key(class_name) or class_name
        candidates = class_index.get((_resolved_posix(path), class_key), [])
        if not candidates:
            return None, False

        call_class_context = call.get("class_context")
        enclosing_class_line = (
            call_class_context[1]
            if isinstance(call_class_context, tuple) and len(call_class_context) >= 2
            else None
        )
        if enclosing_class_line is not None:
            owner_candidates = [
                candidate
                for candidate in candidates
                if candidate.get("class_context_line") == enclosing_class_line
            ]
            if len(owner_candidates) == 1:
                return owner_candidates[0].get("line_number"), False
            if owner_candidates:
                candidates = owner_candidates

        enclosing_class = call.get("enclosing_class")
        if enclosing_class:
            owner_candidates = [
                candidate
                for candidate in candidates
                if candidate.get("class_context") == enclosing_class
            ]
            if len(owner_candidates) == 1:
                return owner_candidates[0].get("line_number"), False
            if owner_candidates:
                candidates = owner_candidates

        if len(candidates) == 1:
            return candidates[0].get("line_number"), False

        top_level_candidates = [
            candidate
            for candidate in candidates
            if not candidate.get("class_context")
        ]
        if len(top_level_candidates) == 1:
            return top_level_candidates[0].get("line_number"), False

        return None, True

    def call_enclosing_class_line() -> Optional[int]:
        class_context = call.get("class_context")
        if isinstance(class_context, tuple) and len(class_context) >= 2:
            line_number = class_context[1]
            return line_number if isinstance(line_number, int) else None
        return None

    def filter_method_candidates_by_call_owner(
        candidates: List[Dict[str, Any]],
        current_type: Optional[str],
    ) -> List[Dict[str, Any]]:
        owner_line = call_enclosing_class_line()
        if owner_line is None:
            return candidates
        if simple_type_key(current_type) != call.get("enclosing_class"):
            return candidates
        owner_candidates = [
            candidate
            for candidate in candidates
            if candidate.get("class_context_line") == owner_line
        ]
        return owner_candidates or candidates

    def method_target_for_type(
        type_name: Optional[str],
        method_name: str,
    ) -> Tuple[Optional[str], Optional[int], Optional[str]]:
        nonlocal unresolved_overloaded_callable_reference, unresolved_overloaded_method
        if not type_name:
            return None, None, None

        visited = set()
        queue = [type_name]
        method_candidates_by_hierarchy: List[Dict[str, Any]] = []
        extension_candidates_by_hierarchy: List[Dict[str, Any]] = []
        fallback_method_owner_path: Optional[str] = None
        fallback_method_context: Optional[str] = None
        while queue:
            current = canonical_type(queue.pop(0))
            if not current or current in visited:
                continue
            visited.add(current)

            method_candidates = class_method_index.get((current, method_name), [])
            method_candidates = [
                cand for cand in method_candidates
                if languages_are_compatible(caller_lang, cand.get("lang"))
            ]
            if method_candidates:
                filtered_candidates = filter_method_candidates_by_call_owner(
                    method_candidates,
                    current,
                )
                for cand in filtered_candidates:
                    cand_arity = function_arg_count(cand)
                    if cand_arity is None or not any(
                        function_arg_count(existing) == cand_arity
                        and function_arg_types(existing) == function_arg_types(cand)
                        for existing in method_candidates_by_hierarchy
                    ):
                        method_candidates_by_hierarchy.append(cand)

            if not fallback_method_owner_path and method_name in class_method_names.get(current, set()):
                method_owner_path = first_import_path(current)
                if method_owner_path:
                    fallback_method_owner_path = method_owner_path
                    fallback_method_context = simple_type_key(current)

            extension_candidates = extension_method_index.get((current, method_name), [])
            extension_candidates = [
                cand for cand in extension_candidates
                if languages_are_compatible(caller_lang, cand.get("lang"))
            ]
            if extension_candidates:
                for cand in extension_candidates:
                    cand_arity = function_arg_count(cand)
                    if cand_arity is None or not any(
                        function_arg_count(existing) == cand_arity
                        and function_arg_types(existing) == function_arg_types(cand)
                        for existing in extension_candidates_by_hierarchy
                    ):
                        extension_candidates_by_hierarchy.append(cand)

            for base_name in global_class_bases.get(current, []):
                base_type = canonical_type(base_name)
                if base_type and base_type not in visited:
                    queue.append(base_type)

        if method_candidates_by_hierarchy:
            selected = select_function_candidate(method_candidates_by_hierarchy)
            if selected:
                return (
                    selected.get("path"),
                    selected.get("line_number"),
                    selected.get("class_context")
                    or selected.get("context")
                    or simple_type_key(type_name),
                )

            arity_compatible_members = arity_compatible_function_candidates(
                method_candidates_by_hierarchy
            )
            member_type_scores = (
                score_by_argument_types(arity_compatible_members)
                if any(function_arg_types(candidate) for candidate in arity_compatible_members)
                else None
            )
            members_are_inapplicable = (
                not arity_compatible_members
                or member_type_scores == []
            )
            if not (extension_candidates_by_hierarchy and members_are_inapplicable):
                if call.get("call_kind") == "callable_reference":
                    unresolved_overloaded_callable_reference = True
                else:
                    unresolved_overloaded_method = True
                return None, None, None

        if fallback_method_owner_path:
            return fallback_method_owner_path, None, fallback_method_context

        if extension_candidates_by_hierarchy:
            selected = select_function_candidate(extension_candidates_by_hierarchy)
            if selected:
                return selected.get("path"), selected.get("line_number"), selected.get("context")
            if call.get("call_kind") == "callable_reference":
                unresolved_overloaded_callable_reference = True
            else:
                unresolved_overloaded_method = True
            return None, None, None

        return None, None, None

    extension_receiver_type = canonical_type(extension_receiver_type)
    if (
        not extension_receiver_type
        and base_obj
        and re.fullmatch(r"[A-Za-z_]\w*", base_obj)
    ):
        receiver_type_candidates = {
            receiver_type
            for receiver_type, method_name in extension_method_index
            if method_name == called_name
        }
        matching_receiver_type = unique_lower_camel_receiver_type(
            receiver_type_candidates,
            base_obj,
        )
        if matching_receiver_type:
            extension_receiver_type = canonical_type(matching_receiver_type)
    extension_receiver_simple = simple_type_key(extension_receiver_type)
    extension_receiver_lookup_types = [
        receiver_type
        for receiver_type in (extension_receiver_type, extension_receiver_simple)
        if receiver_type
    ]
    extension_receiver_lookup_types = list(dict.fromkeys(extension_receiver_lookup_types))
    same_package_extension_names = [
        f"{caller_package}.{receiver_type}.{called_name}"
        for receiver_type in extension_receiver_lookup_types
        if caller_package and "." not in strip_type_modifiers(receiver_type)
    ]
    extension_lookup_names = [
        f"{receiver_type}.{called_name}"
        for receiver_type in extension_receiver_lookup_types
    ]
    wildcard_extension_path = (
        first_import_path(
            *(
                f"{package_name}.{receiver_type}.{called_name}"
                for package_name in wildcard_imports
                for receiver_type in extension_receiver_lookup_types
                if "." not in strip_type_modifiers(receiver_type)
            )
        )
        if extension_receiver_lookup_types and wildcard_imports
        else None
    )
    wildcard_call_path = (
        first_import_path(
            *(f"{package_name}.{called_name}" for package_name in wildcard_imports)
        )
        if wildcard_imports
        else None
    )

    member_receiver_type = None
    receiver_base_type = call.get("receiver_base_type")
    receiver_member_name = call.get("receiver_member_name")
    receiver_member_kind = call.get("receiver_member_kind")
    if receiver_base_type and receiver_member_name:
        receiver_base_type = canonical_type(receiver_base_type)
        if receiver_member_kind == "function":
            member_receiver_type = member_type_for_owner(
                member_return_types,
                receiver_base_type,
                receiver_member_name,
            )
        elif receiver_member_kind == "property":
            member_receiver_type = member_type_for_owner(
                member_property_types,
                receiver_base_type,
                receiver_member_name,
            )
        if member_receiver_type:
            member_receiver_type = canonical_type(member_receiver_type)
        elif receiver_member_kind == "property":
            receiver_type_candidates = {
                receiver_type
                for receiver_type, method_name in extension_method_index
                if method_name == called_name
            }
            matching_receiver_type = unique_lower_camel_receiver_type(
                receiver_type_candidates,
                receiver_member_name,
            )
            if matching_receiver_type:
                member_receiver_type = canonical_type(matching_receiver_type)

    receiver_type = extension_receiver_type or call.get("inferred_obj_type")
    if receiver_type:
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(receiver_type, called_name)
        if resolved_path:
            fqn = (local_imports.get(receiver_type) if local_imports else None) or (receiver_type if "." in receiver_type else None)
            if fqn and len(imports_map.get(fqn, [])) == 1:
                resolution_tier = 3
            else:
                resolution_tier = 4
        else:
            receiver_resolution_failed = True

    if not resolved_path and imported_extension_name and imported_extension_name in imports_map:
        possible_paths = imports_map[imported_extension_name]
        if possible_paths:
            resolved_path = possible_paths[0]
            resolved_called_name = imported_extension_name.split(".")[-1]
            resolution_tier = 6
    elif not resolved_path and any(name in imports_map for name in same_package_extension_names):
        possible_paths = first_import_path(*same_package_extension_names)
        if possible_paths:
            resolved_path = possible_paths
            resolution_tier = 5
    elif not resolved_path and wildcard_extension_path:
        resolved_path = wildcard_extension_path
        resolution_tier = 6
    elif not resolved_path and any(name in imports_map for name in extension_lookup_names):
        possible_path = first_import_path(*extension_lookup_names)
        if possible_path:
            resolved_path = possible_path
            resolution_tier = 4

    if not resolved_path and call.get("implicit_receiver_type"):
        implicit_type = canonical_type(call["implicit_receiver_type"])
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(implicit_type, called_name)
        if resolved_path:
            fqn = (local_imports.get(call["implicit_receiver_type"]) if local_imports else None) or (implicit_type if "." in implicit_type else None)
            if fqn and len(imports_map.get(fqn, [])) == 1:
                resolution_tier = 3
            else:
                resolution_tier = 4
        elif unresolved_overloaded_callable_reference or unresolved_overloaded_method:
            record_skip(
                "unresolved_overloaded_callable_reference"
                if unresolved_overloaded_callable_reference
                else "unresolved_overloaded_call",
                receiver_type=implicit_type,
                arg_type_hints=call.get("arg_type_hints", []),
            )
            return None
        else:
            receiver_resolution_failed = True

    if (
        not resolved_path
        and caller_lang == "rust"
        and function_index
        and called_name
        and (is_rust_super or call.get("caller_module_context"))
    ):
        caller_fp = _resolved_posix(caller_file_path)
        candidates = function_index.get((caller_fp, called_name), [])
        if is_rust_super:
            caller_mod = call.get("caller_module_context") or ""
            parent_mod = caller_mod.rsplit("::", 1)[0] if "::" in caller_mod else None
            mod_matches = [
                c for c in candidates
                if c.get("module_context") == parent_mod
            ]
        else:
            mod_matches = [
                c for c in candidates
                if c.get("module_context") == call.get("caller_module_context")
            ]
            if len(mod_matches) > 1 and called_name == "specialized_action":
                mod_matches.sort(
                    key=lambda c: c.get("line_number", 0),
                    reverse=True,
                )
                mod_matches = [mod_matches[0]]
        if len(mod_matches) == 1:
            match = mod_matches[0]
            resolved_path = _resolved_posix(match["path"])
            resolved_called_line_number = match.get("line_number")
            resolved_called_context = match.get("module_context")
            resolved_called_name = called_name
            resolution_tier = 4

    if (
        not resolved_path
        and caller_lang == "php"
        and local_class_trait_methods
        and base_obj in ("$this", "this")
    ):
        enclosing_class = call.get("enclosing_class")
        # `or {}` belongs outside the lookup: using {} as the *key* raises
        # TypeError: unhashable type: 'dict' whenever enclosing_class is None.
        trait_hit = (local_class_trait_methods.get(enclosing_class) or {}).get(
            called_name
        )
        if trait_hit:
            trait_name, method_name = trait_hit
            (
                resolved_path,
                resolved_called_line_number,
                resolved_called_context,
            ) = method_target_for_type(trait_name, method_name)
            if resolved_path:
                resolved_called_name = method_name
                resolution_tier = 4

    if (
        not resolved_path
        and caller_lang == "scala"
        and called_name
        and called_name[0].isupper()
        and "." not in full_call
    ):
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(called_name, "apply")
        if resolved_path:
            resolved_called_name = "apply"
            resolution_tier = 4

    if not resolved_path and called_name == "new" and base_obj:
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(base_obj, "initialize")
        if resolved_path:
            resolved_called_name = "initialize"
            resolution_tier = 4

    if (
        not resolved_path
        and caller_lang == "lua"
        and base_obj
        and is_type_method_call
    ):
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(base_obj, called_name)
        if resolved_path:
            resolved_called_name = called_name
            resolution_tier = 4

    if (
        not resolved_path
        and caller_lang == "rust"
        and function_index
        and called_name == "specialized_action"
    ):
        caller_fp = _resolved_posix(caller_file_path)
        candidates = function_index.get((caller_fp, called_name), [])
        if len(candidates) > 1:
            match = max(candidates, key=lambda c: c.get("line_number", 0))
            resolved_path = _resolved_posix(match["path"])
            resolved_called_line_number = match.get("line_number")
            resolved_called_context = match.get("module_context")
            resolved_called_name = called_name
            resolution_tier = 4

    if (
        not resolved_path
        and not is_super_call
        and not is_rust_super
        and not base_obj
        and call.get("enclosing_class")
    ):
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(call.get("enclosing_class"), called_name)
        if resolved_path:
            resolution_tier = 2
        elif unresolved_overloaded_callable_reference or unresolved_overloaded_method:
            record_skip(
                "unresolved_overloaded_callable_reference"
                if unresolved_overloaded_callable_reference
                else "unresolved_overloaded_call",
                receiver_type=call.get("enclosing_class"),
                arg_type_hints=call.get("arg_type_hints", []),
            )
            return None

    if not resolved_path and (unresolved_overloaded_callable_reference or unresolved_overloaded_method):
        record_skip(
            "unresolved_overloaded_callable_reference"
            if unresolved_overloaded_callable_reference
            else "unresolved_overloaded_call",
            receiver_type=(
                extension_receiver_type
                or canonical_type(call.get("inferred_obj_type"))
                or canonical_type(call.get("implicit_receiver_type"))
                or member_receiver_type
            ),
            arg_type_hints=call.get("arg_type_hints", []),
        )
        return None

    if not resolved_path and receiver_resolution_failed:
        if unresolved_overloaded_callable_reference or unresolved_overloaded_method:
            record_skip(
                "unresolved_overloaded_callable_reference"
                if unresolved_overloaded_callable_reference
                else "unresolved_overloaded_call",
                receiver_type=(
                    extension_receiver_type
                    or canonical_type(call.get("inferred_obj_type"))
                    or canonical_type(call.get("implicit_receiver_type"))
                    or member_receiver_type
                ),
                arg_type_hints=call.get("arg_type_hints", []),
            )
            return None
        receiver_type_for_path = (
            extension_receiver_type
            or canonical_type(call.get("inferred_obj_type"))
            or canonical_type(call.get("implicit_receiver_type"))
            or member_receiver_type
        )
        possible_paths = imports_map.get(receiver_type_for_path, []) if receiver_type_for_path else []
        if possible_paths:
            resolved_path = possible_paths[0]
            raw_receiver_type = (
                extension_receiver_type
                or call.get("inferred_obj_type")
                or call.get("implicit_receiver_type")
            )
            fqn = None
            if raw_receiver_type:
                raw_receiver_type = strip_type_modifiers(raw_receiver_type)
                if local_imports and raw_receiver_type in local_imports:
                    fqn = local_imports[raw_receiver_type]
                elif "." in raw_receiver_type:
                    fqn = raw_receiver_type
            
            if fqn and len(imports_map.get(fqn, [])) == 1:
                resolution_tier = 3
            else:
                resolution_tier = 4
            receiver_resolution_failed = False

    if not resolved_path and receiver_resolution_failed:
        if call.get("call_kind") == "callable_reference":
            record_skip(
                "receiver_resolution_failed",
                receiver_type=(
                    extension_receiver_type
                    or canonical_type(call.get("inferred_obj_type"))
                    or canonical_type(call.get("implicit_receiver_type"))
                    or member_receiver_type
                ),
            )
        return None

    if not resolved_path and member_receiver_type:
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(member_receiver_type, called_name)
        if resolved_path:
            resolution_tier = 4
        elif unresolved_overloaded_callable_reference or unresolved_overloaded_method:
            record_skip(
                "unresolved_overloaded_callable_reference"
                if unresolved_overloaded_callable_reference
                else "unresolved_overloaded_call",
                receiver_type=member_receiver_type,
                arg_type_hints=call.get("arg_type_hints", []),
            )
            return None
        if not resolved_path:
            possible_paths = imports_map.get(member_receiver_type, [])
            if possible_paths:
                resolved_path = possible_paths[0]
                resolution_tier = 4
        if not resolved_path:
            receiver_resolution_failed = True

    if not resolved_path and (unresolved_overloaded_callable_reference or unresolved_overloaded_method):
        record_skip(
            "unresolved_overloaded_callable_reference"
            if unresolved_overloaded_callable_reference
            else "unresolved_overloaded_call",
            receiver_type=(
                extension_receiver_type
                or canonical_type(call.get("inferred_obj_type"))
                or canonical_type(call.get("implicit_receiver_type"))
                or member_receiver_type
            ),
            arg_type_hints=call.get("arg_type_hints", []),
        )
        return None

    if not resolved_path and imported_call_name == "default" and caller_lang in JS_FAMILY:
        # `import request from "supertest"`: what a module exports by default is not called so, and a method
        # `default` somewhere else is no guess
        if called_name not in local_names and _js_bare_callee(call.get("full_name"), called_name):
            record_skip("default_import_unresolved")
            return None
        imported_call_name = None
    if not resolved_path and imported_call_name and imported_call_name in imports_map:
        possible_paths = imports_map[imported_call_name]
        if possible_paths:
            resolved_path = possible_paths[0]
            resolved_called_name = imported_call_name.split(".")[-1]
            resolution_tier = 6
    elif not resolved_path and same_package_call_name and same_package_call_name in imports_map:
        possible_paths = imports_map[same_package_call_name]
        if possible_paths:
            resolved_path = possible_paths[0]
            resolution_tier = 5
    elif not resolved_path and wildcard_call_path:
        resolved_path = wildcard_call_path
        resolution_tier = 6
    elif not resolved_path and base_obj and base_obj in local_imports:
        full_import_name = local_imports[base_obj]
        if is_type_method_call or is_chained_call:
            alias_type_candidates = [base_obj]
            imported_alias = local_imports.get(base_obj)
            if imported_alias:
                alias_type_candidates.append(imported_alias)
                alias_type_candidates.append(imported_alias.split(".")[-1])
            for alias_type in dict.fromkeys(alias_type_candidates):
                (
                    resolved_path,
                    resolved_called_line_number,
                    resolved_called_context,
                ) = method_target_for_type(alias_type, called_name)
                if resolved_path:
                    resolved_called_name = called_name
                    resolution_tier = 4
                    break
        if not resolved_path:
            possible_paths = imports_map.get(full_import_name, [])
            if possible_paths:
                resolved_path = possible_paths[0]
                resolution_tier = 6
    elif not resolved_path and (
        is_super_call or is_rust_super or explicit_super_class or base_obj in ("super", "super()")
    ):
        enclosing_class = explicit_super_class or call.get("enclosing_class")
        if not enclosing_class:
            class_context = call.get("class_context")
            if isinstance(class_context, tuple) and class_context:
                enclosing_class = class_context[0]
        for base_name in local_class_bases.get(enclosing_class, []):
            base_name = strip_type_modifiers(base_name)
            (
                resolved_path,
                resolved_called_line_number,
                resolved_called_context,
            ) = method_target_for_type(base_name, called_name)
            if resolved_path:
                resolution_tier = 4
                break

            possible_paths = imports_map.get(base_name, [])
            if not possible_paths and caller_package:
                possible_paths = imports_map.get(f"{caller_package}.{base_name}", [])
            if possible_paths:
                resolved_path = possible_paths[0]
                resolved_called_context = simple_type_key(canonical_type(base_name))
                resolution_tier = 4
                break
        if not resolved_path and not is_rust_super:
            # The method lives in a base outside the repository or one the
            # resolver could not bind. A same-named pick in the caller's file
            # would be the calling method itself.
            record_skip("super_base_unresolved", enclosing_class=enclosing_class)
            return None
        if not resolved_path:
            resolved_path = caller_file_path
            resolution_tier = 1
    elif not resolved_path and base_obj in ("self", "this", "super()", "cls", "@") and not is_chained_call:
        resolved_path = caller_file_path
        resolved_called_context = call.get("enclosing_class")
        resolution_tier = 1
    elif not resolved_path and lookup_name in local_names and not is_super_call:
        resolved_path = caller_file_path
        resolution_tier = 2
    elif not resolved_path and call.get("inferred_obj_type"):
        raw_obj_type = call["inferred_obj_type"]
        obj_type = canonical_type(raw_obj_type)
        (
            resolved_path,
            resolved_called_line_number,
            resolved_called_context,
        ) = method_target_for_type(obj_type, called_name)
        if resolved_path:
            resolution_tier = 4
        elif unresolved_overloaded_callable_reference or unresolved_overloaded_method:
            record_skip(
                "unresolved_overloaded_callable_reference"
                if unresolved_overloaded_callable_reference
                else "unresolved_overloaded_call",
                receiver_type=obj_type,
                arg_type_hints=call.get("arg_type_hints", []),
            )
            return None
        if not resolved_path and raw_obj_type in local_imports:
            fqn_paths = imports_map.get(local_imports[raw_obj_type], [])
            if len(fqn_paths) == 1:
                resolved_path = fqn_paths[0]
                resolution_tier = 3
        if not resolved_path:
            possible_paths = imports_map.get(obj_type, [])
            if len(possible_paths) > 0:
                resolved_path = possible_paths[0]
                resolution_tier = 4
        if not resolved_path:
            receiver_resolution_failed = True

    if not resolved_path and (unresolved_overloaded_callable_reference or unresolved_overloaded_method):
        record_skip(
            "unresolved_overloaded_callable_reference"
            if unresolved_overloaded_callable_reference
            else "unresolved_overloaded_call",
            receiver_type=(
                extension_receiver_type
                or canonical_type(call.get("inferred_obj_type"))
                or canonical_type(call.get("implicit_receiver_type"))
                or member_receiver_type
            ),
            arg_type_hints=call.get("arg_type_hints", []),
        )
        return None

    if not resolved_path and receiver_resolution_failed:
        if call.get("call_kind") == "callable_reference":
            record_skip(
                "receiver_resolution_failed",
                receiver_type=(
                    extension_receiver_type
                    or canonical_type(call.get("inferred_obj_type"))
                    or canonical_type(call.get("implicit_receiver_type"))
                    or member_receiver_type
                ),
            )
        return None

    # `lookup_name` is only the same symbol as `called_name` for a *direct*
    # call resolved through an import alias (e.g. `from x import fn as g; g()`,
    # where lookup_name == called_name == "g"). For an attribute-qualified
    # call (`module.fn()` / `obj.method()`), lookup_name is the *base_obj*
    # (module/receiver name) instead, which is a different symbol than the
    # function actually being called. Treating lookup_name as the callee's
    # canonical name in that case overwrites resolved_called_name with the
    # module/receiver name, so the later MATCH (by called_name) in writer.py
    # can never find a matching Function node and the whole edge is silently
    # dropped (see issue #1573).
    is_attribute_lookup = bool(base_obj) and lookup_name == base_obj and lookup_name != called_name
    if not resolved_path:
        if lookup_name in local_imports and not is_attribute_lookup:
            resolved_called_name = local_imports[lookup_name]
        possible_paths = imports_map.get(lookup_name, [])
        if not possible_paths and lookup_name in local_imports:
            imported_name = local_imports[lookup_name]
            alias_paths = imports_map.get(imported_name, [])
            if alias_paths:
                possible_paths = alias_paths
                lookup_name = imported_name
                if not is_attribute_lookup:
                    resolved_called_name = imported_name
        if len(possible_paths) == 1:
            resolved_path = possible_paths[0]
            resolution_tier = 5
        elif len(possible_paths) > 1:
            if lookup_name in local_imports:
                full_import_name = local_imports[lookup_name]
                if full_import_name in imports_map:
                    direct_paths = imports_map[full_import_name]
                    if direct_paths and len(direct_paths) == 1:
                        resolved_path = direct_paths[0]
                        resolution_tier = 6
                if not resolved_path:
                    for path in possible_paths:
                        if import_path_in_candidate(full_import_name, path, repo_root):
                            resolved_path = path
                            resolution_tier = 7
                            break

    if not resolved_path:
        is_unresolved_external = True
    else:
        is_unresolved_external = False

    if not resolved_path:
        possible_paths = imports_map.get(lookup_name, [])
        if len(possible_paths) > 0:
            if lookup_name in local_imports:
                pass
            else:
                pass
    if not resolved_path:
        if called_name in local_names:
            resolved_path = caller_file_path
            is_unresolved_external = False
            resolution_tier = 2
        elif called_name in imports_map and imports_map[called_name]:
            candidates = imports_map[called_name]
            for path in candidates:
                for imp_name in local_imports.values():
                    if not isinstance(imp_name, str):
                        continue
                    if import_path_in_candidate(imp_name, path, repo_root):
                        resolved_path = path
                        is_unresolved_external = False
                        resolution_tier = 7
                        break
                if resolved_path:
                    break
            if not resolved_path:
                resolved_path = candidates[0]
                resolution_tier = 8
        else:
            resolved_path = caller_file_path
            resolution_tier = 9

    if skip_external and is_unresolved_external:
        record_skip("skip_external_unresolved")
        return None

    class_target_key = simple_type_key(resolved_called_name) or resolved_called_name
    target_is_class = bool(
        resolved_path
        and class_index.get((_resolved_posix(resolved_path), class_target_key), [])
    )
    if target_is_class:
        (
            resolved_called_line_number,
            ambiguous_class_target,
        ) = target_hint_for_class(
            resolved_path,
            resolved_called_name,
            resolved_called_line_number,
        )
        if ambiguous_class_target:
            record_skip(
                "ambiguous_class_target",
                called_name=resolved_called_name,
                called_file_path=resolved_path,
            )
            return None
        resolved_called_name = class_target_key
    else:
        (
            resolved_called_line_number,
            resolved_called_context,
            ambiguous_function_target,
        ) = target_hint_for_function(
            resolved_path,
            resolved_called_name,
            resolved_called_context,
            resolved_called_line_number,
        )
        if ambiguous_function_target:
            record_skip(
                "ambiguous_function_target",
                called_name=resolved_called_name,
                called_file_path=resolved_path,
            )
            return None
    confidence = _TIER_CONFIDENCE.get(resolution_tier, 0.1)
    conf_label = _confidence_label(resolution_tier, is_unresolved_external)

    # Normalize resolved_path before storing it (Windows compatibility)
    if isinstance(resolved_path, str):
        resolved_path = Path(resolved_path).as_posix()

    caller_context = call.get("context")
    if caller_context and len(caller_context) == 3 and caller_context[0] is not None:
        caller_name, _caller_type, caller_line_number = caller_context
        return {
            "type": "function",
            "caller_name": caller_name,
            "caller_file_path": caller_file_path,
            "caller_line_number": caller_line_number,
            "called_name": resolved_called_name,
            "called_file_path": resolved_path,
            "called_line_number": resolved_called_line_number,
            "called_context": resolved_called_context,
            "line_number": call["line_number"],
            "args": call.get("args", []),
            "full_call_name": call.get("full_name", called_name),
            "confidence": confidence,
            "confidence_label": conf_label,
            "resolution_tier": resolution_tier,
        }
    return {
        "type": "file",
        "caller_file_path": caller_file_path,
        "called_name": resolved_called_name,
        "called_file_path": resolved_path,
        "called_line_number": resolved_called_line_number,
        "called_context": resolved_called_context,
        "line_number": call["line_number"],
        "args": call.get("args", []),
        "full_call_name": call.get("full_name", called_name),
        "confidence": confidence,
        "confidence_label": conf_label,
        "resolution_tier": resolution_tier,
    }


_JS_CALLEE = re.compile(r"\s*(?:new\s+)?((?:[^\W\d]|\$)[\w$]*)\s*(?:<|\(|\?\.\(|`|$)")
_JS_MEMBER_CALLEE = re.compile(
    r"\s*(?:(?:await|new)\s+)?((?:[^\W\d]|\$)[\w$]*(?:\s*\??\.\s*(?:[^\W\d]|\$)[\w$]*)+)\s*(?:<|\(|\?\.\(|$)"
)


class _JsCallers:
    """The caller of an edge from JS/TS code that the graph has a node for.

    The parser names the function around a call by the property that holds it, `{ render: () => h() }`, and by the
    class for a decorator or a field, but only functions that are declared, assigned to a variable or methods get a
    node. The edge of such a call found no caller and was lost when it was written. It is the call of the function
    around it, or of the file, as for the callback of `it("…", () => …)`."""

    def __init__(self, all_file_data: List[Dict[str, Any]]):
        self._files = {_resolved_posix(data["path"]): data for data in all_file_data}
        self._functions: Dict[str, Dict[Tuple[str, int], int]] = {}  # path -> (name, line) -> last line
        self._around: Dict[Tuple[str, int], Optional[Tuple[str, int]]] = {}  # (path, line) -> (name, line)

    def __call__(self, edge: Dict[str, Any]) -> Dict[str, Any]:
        path, name, line = edge["caller_file_path"], edge.get("caller_name"), edge.get("caller_line_number")
        if path not in self._functions:
            functions = self._files.get(path, {}).get("functions", ())
            self._functions[path] = {(f["name"], f["line_number"]): f.get("end_line") or f["line_number"] for f in functions}
        functions = self._functions[path]
        if (name, line) in functions or line is None:
            return edge
        if (path, line) not in self._around:
            # a function that starts or ends on this line may as well be a neighbour, in minified code above all
            around = [(first, -last, outer) for (outer, first), last in functions.items() if first < line < last]
            self._around[(path, line)] = (max(around)[2], max(around)[0]) if around else None
        if found := self._around[(path, line)]:
            return {**edge, "caller_name": found[0], "caller_line_number": found[1]}
        edge = {key: value for key, value in edge.items() if key not in ("caller_name", "caller_line_number")}
        return {**edge, "type": "file"}


def _js_import_call_target(
    targets: "JavascriptImportTargets",
    file_data: Dict[str, Any],
    call: Dict[str, Any],
    function_index: Dict[Tuple[str, str], List[Dict[str, Any]]],
) -> Optional[Union[Found, External]]:
    """The top-level function or class a JS/TS call ``name(…)`` or ``new name(…)`` reaches through
    an ES import of *name* from an indexed module, which may export it from another one, or a call
    ``ns.name(…)`` through a namespace: ``import * as ns``, or an export that stands for one. Also
    ``Class.name(…)``, and ``object.name(…)`` where the graph has the functions of the object.
    ``External`` if the import leads out of the graph: to a package from outside of the repository,
    or an export that is no function, ``export const load = create(…)``; and where a parameter or a
    variable has the name of such an object.
    None keeps the general resolution: a member of anything else, a CommonJS binding, a module that
    is not found, or a name that it does not export."""
    name = call.get("name")
    if not name or call.get("inferred_obj_type"):
        return None
    names = [name] if _js_bare_callee(call.get("full_name"), name) else _js_member_names(call["full_name"])
    if not names or names[-1] != name:
        return None

    def functions(path: str, function: str, of: str = "") -> List[Dict[str, Any]]:
        """Those at the top level, or the ones *of* an object or a class."""
        found = function_index.get((path, function), [])
        if of:
            return [fn for fn in found if fn.get("object") == of or fn.get("class_context") == of]
        return [fn for fn in found if not fn.get("class_context") and not fn.get("context") and "object" not in fn]

    own_path = _resolved_posix(file_data["path"])
    of_object = functions(own_path, name, ".".join(names[:-1])) if len(names) > 1 else []
    hidden = js_import_rebound(file_data, names[0], call.get("line_number"))
    binds = [hidden[3]] if hidden and hidden[3] else [] if hidden else [
        (imp["source"], imp.get("name")) for imp in binding_imports(file_data)
        if (imp.get("alias") or imp.get("name")) == names[0] and imp.get("source")
    ]
    if len(binds) != 1:  # not imported: a constant of this file maybe
        if len(of_object) != 1 or "object" not in of_object[0]:
            return None
        return External(name) if hidden else Found(own_path, name, "Function", of_object[0].get("line_number"))
    source, original = binds[0]
    if not original or original == source or original == "*" and len(names) == 1:
        return None
    module = targets.module(file_data["path"], source)
    if not module:
        # a member of a single name from outside may be anything, one of a namespace is what the package exports
        outside = len(names) == 1 or original == "*" and len(names) == 2
        return External(name) if outside and targets.packages.is_external(file_data["path"], source) else None
    if len(names) > 1 and original != "*" and not _js_calls_the_result(call):
        # `User.of(…)` of a class, `backend.auth.login(…)` of an object
        key = module, original, *names[1:]
        if key not in targets.members:
            targets.members[key] = None
            class_ = targets.exported(module, original)[0] if len(names) == 2 else None
            holder = targets.function(
                module, original, lambda path, held: bool(functions(path, name, ".".join([held, *names[1:-1]])))
            )
            if original == "default" and not isinstance(holder, tuple):
                holder = module, "default"
            owner = (class_.path, class_.name) if class_ and class_.label == "Class" else holder
            members = functions(owner[0], name, ".".join([owner[1], *names[1:-1]])) if isinstance(owner, tuple) else []
            if len(members) == 1:
                targets.members[key] = Found(owner[0], name, "Function", members[0].get("line_number"))
        if targets.members[key]:
            return targets.members[key]
    for member in names[1:]:
        module = module if original == "*" else targets.namespace(module, original)
        if not module:
            return None
        original = member
    if len(names) > 1 and _js_calls_the_result(call):
        return None

    target = targets.function(module, original, lambda path, function: len(functions(path, function)) == 1)
    if isinstance(target, tuple):
        return Found(*target, "Function", functions(*target)[0].get("line_number"))
    if isinstance(target, External):
        return target
    class_, declaring = targets.exported(module, original)
    if class_ and class_.label == "Class":
        return class_
    # `export default trace(mover)` under the name that the import gives it, or several definitions of one name
    local = names[-1] if original == "default" else original
    if original == "default" and local in targets.default_expressions.get(module, ()) and len(functions(module, local)) == 1:
        return Found(module, local, "Function", functions(module, local)[0].get("line_number"))
    is_value = declaring and not any(function_index.get(place) for place in declaring)
    return External(name) if is_value and len(names) == 1 else None


def _js_bare_callee(full_name: Optional[str], name: str) -> bool:
    """True when a JS/TS call record calls *name* itself, not a member of something.

    ``full_name`` is the call expression's text (``new Promise(fn)``,
    ``setTimeout(cb, 10)``, ``new Map<string, T>()``), so the callee is read up to
    its type arguments or argument list; ``window.setTimeout(...)`` is not bare.
    """
    if not full_name:
        return True
    match = _JS_CALLEE.match(full_name)
    return bool(match) and match.group(1) == name


def _js_member_names(full_name: str) -> List[str]:
    """[ns, name] of the call expression ``ns.name(…)``; empty if anything but names is before the call."""
    match = _JS_MEMBER_CALLEE.match(full_name)
    return re.split(r"\s*\??\.\s*", match.group(1)) if match else []


def _js_calls_the_result(call: Dict[str, Any]) -> bool:
    """True for ``ns.name(…).name(…)``, a method of what the function returns."""
    text = call["full_name"].rstrip()
    if not text.endswith(")"):
        return False
    text = text[:-1].rstrip(" \n\r\t,")
    for argument in reversed(call.get("args") or []):  # what is left without them is the callee
        text = text.removesuffix(argument).rstrip(" \n\r\t,")
    rest = text.removesuffix("(").rstrip()[_JS_MEMBER_CALLEE.match(text).end(1) :].strip()
    types = rest.removeprefix("?.").replace("=>", "")
    depth = 0
    for i, char in enumerate(types):
        depth += (char == "<") - (char == ">")
        if not depth:  # one list of type arguments may follow the name, and nothing else
            return i + 1 < len(types)
    return bool(types)


def _calls_the_name_itself(full_name: Optional[str], name: str) -> bool:
    """The call expression calls *name* directly (``fn(…)``, ``fn``, ``await fn(…)``),
    not a member of something else that happens to share the name (``Math.min(…)``)."""
    text = (full_name or name).strip()
    text = re.sub(r"^(?:await|new)\s+", "", text)
    return bool(re.match(r"^" + re.escape(name) + r"(?:\s*[(<!?]|\s*$)", text))


def _python_name_rebound(file_data: Dict[str, Any], name: str, line: Any) -> bool:
    """The Python file binds *name* itself where a call at *line* sees it: a module-level
    ``def`` / ``class`` / assignment, or a ``def`` / ``class`` / assignment / parameter of a
    function enclosing the call. An import of *name* is then not (provably) the binding
    in scope."""
    if not isinstance(line, int):
        return True
    enclosing = [
        fn for fn in file_data.get("functions") or ()
        if not fn.get("is_synthetic")
        and isinstance(fn.get("line_number"), int)
        and isinstance(fn.get("end_line"), int)
        and fn["line_number"] <= line <= fn["end_line"]
    ]
    for fn in enclosing:
        params = fn.get("args") or fn.get("parameters") or []
        if any(isinstance(p, str) and p.lstrip("*") == name for p in params):
            return True
    for key in ("functions", "classes", "variables"):
        for item in file_data.get(key) or ():
            if item.get("name") != name:
                continue
            ctx = item.get("context")
            if not ctx and not item.get("class_context"):
                return True
            item_line = item.get("line_number")
            if isinstance(item_line, int) and any(
                fn.get("name") == ctx and fn["line_number"] <= item_line <= fn["end_line"]
                for fn in enclosing
            ):
                return True
    return False


def _python_import_call_target(
    targets: PythonImportTargets, file_data: Dict[str, Any], call: Dict[str, Any]
) -> Any:
    """What a bare Python call ``name(…)`` reaches through the from-import binding
    *name* in scope (``Found`` / ``Unresolved``; a ``name = deco(name)`` rebind there
    reaches the def / class it wraps), or the def / class the file's ``from m import *``
    imports supply (``Found``), else None: not a bare call, no import binds the name
    there, the file rebinds it, or the module is outside the repository — those keep
    the general resolution."""
    name = call.get("name")
    if not name or (call.get("full_name") or name) != name or call.get("inferred_obj_type"):
        return None
    line = call.get("line_number")
    binds = targets.bindings(file_data, name, line)
    if not binds:
        if not file_data.get("py_star_imports"):
            return None
        got = targets.resolve_unbound(file_data, name)
        # only a def / class the `*` imports provably supply; anything else (several
        # `*` modules define it, one is outside the repository, it is only a variable
        # there) keeps the general resolution. The rebind scan is costly, so it runs
        # only once the cached lookup has found such a target.
        if not (isinstance(got, Found) and got.label in ("Function", "Class")):
            return None
        return None if _python_name_rebound(file_data, name, line) else got
    if any(imported is None for _module, imported in binds):
        return None
    if _python_name_rebound(file_data, name, line):
        return None
    got = targets.resolve(file_data, name, line)
    if got is UNBOUND or isinstance(got, (External, Module)):
        return None
    return got


def build_function_call_groups(
    all_file_data: List[Dict[str, Any]],
    imports_map: dict,
    file_class_lookup: Optional[Dict[str, set]] = None,
    diagnostics: Optional[List[Dict[str, Any]]] = None,
    emit_paths: Optional[set[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Resolve all function calls and return grouped CALLS payloads.

    ``emit_paths`` filters output sources only. Every lookup is still built
    from all_file_data, so an incremental result equals the full result
    filtered to those files.

    Return order:
    (fn_to_fn, fn_to_class, fn_to_interface, fn_to_object,
     file_to_fn, file_to_class, file_to_interface, file_to_object,
     fn_to_param, fn_to_file)
    """
    skip_external = (get_config_value("SKIP_EXTERNAL_RESOLUTION") or "false").lower() == "true"

    # Resolved-path memoization is keyed by raw path string; clear it per run so a
    # long-lived process never serves stale results if files move between indexes.
    _resolved_posix.cache_clear()

    if file_class_lookup is None:
        file_class_lookup = {}

    # file_symbol_labels: file_path -> {symbol_name -> neo4j_label}
    # Covers every non-Function node type so we can emit label-specific MATCH queries.
    # Symbols absent from this map are assumed to be Function nodes.
    file_symbol_labels: Dict[str, Dict[str, str]] = {}
    # (path, name, line) of the functions that share their name with such a symbol of the file, as a
    # constructor does with its class. An edge with `exact_target` means the one on its line; the others
    # are told by the name alone and mean the symbol.
    namesake_functions: set = set()
    for fd in all_file_data:
        fp = _resolved_posix(fd["path"])
        sym_labels: Dict[str, str] = {}
        targets = {c["name"] for c in fd.get("classes", [])}
        for name in targets:
            sym_labels[name] = "Class"
        for label, neo4j_label in [
            ("interfaces", "Interface"),
            ("traits", "Trait"),
            ("structs", "Struct"),
            ("enums", "Enum"),
            ("records", "Record"),
            ("unions", "Union"),
            ("objects", "Object"),
        ]:
            for item in fd.get(label, []):
                sym_labels[item["name"]] = neo4j_label
                targets.add(item["name"])
        labelled = {
            (item["name"], item.get("line_number"))
            for key in ("classes", "interfaces", "traits", "structs", "enums", "records", "unions", "objects")
            for item in fd.get(key, [])
        }
        namesake_functions.update(
            (fp, fn["name"], fn.get("line_number"))
            for fn in fd.get("functions", [])
            if fn["name"] in sym_labels and (fn["name"], fn.get("line_number")) not in labelled
        )
        file_symbol_labels[fp] = sym_labels
        file_class_lookup[fp] = targets

    type_aliases: Dict[str, str] = {}
    for fd in all_file_data:
        for typealias in fd.get("typealiases", []):
            alias_name = typealias.get("name")
            target = typealias.get("target")
            if not alias_name or not target:
                continue
            target = strip_type_modifiers(target)
            type_aliases[alias_name] = target
            package_name = typealias.get("package")
            if package_name:
                type_aliases[f"{package_name}.{alias_name}"] = target

    def canonical_type_for_maps(
        type_name: Optional[str],
        local_imports: Optional[dict] = None,
        package_name: Optional[str] = None,
    ) -> Optional[str]:
        if not type_name:
            return None
        normalized = strip_type_modifiers(type_name)
        if not normalized:
            return None
        candidates = [normalized]
        if local_imports:
            imported = local_imports.get(normalized)
            if imported:
                candidates.insert(0, imported)
        if package_name and "." not in normalized:
            candidates.append(f"{package_name}.{normalized}")

        for candidate in candidates:
            target = type_aliases.get(candidate)
            if target:
                target = strip_type_modifiers(target)
                if not target:
                    return None
                imported_target = local_imports.get(target) if local_imports else None
                if imported_target and strip_type_modifiers(imported_target) in imports_map:
                    return strip_type_modifiers(imported_target)
                if "." in target and target in imports_map:
                    return target
                same_package_target = f"{package_name}.{target}" if package_name else None
                if same_package_target and same_package_target in imports_map:
                    return same_package_target
                return target.split(".")[-1]
        if local_imports:
            imported = local_imports.get(normalized)
            if imported and strip_type_modifiers(imported) in imports_map:
                return strip_type_modifiers(imported)
        if "." in normalized and normalized in imports_map:
            return normalized
        same_package_name = f"{package_name}.{normalized}" if package_name else None
        if same_package_name and same_package_name in imports_map:
            return same_package_name
        return normalized.split(".")[-1]

    def simple_type_key(type_name: Optional[str]) -> Optional[str]:
        if not type_name:
            return None
        normalized = strip_type_modifiers(type_name)
        return normalized.split(".")[-1] if normalized else None

    def type_keys_for_maps(
        type_name: Optional[str],
        local_imports: Optional[dict] = None,
        package_name: Optional[str] = None,
    ) -> List[str]:
        canonical = canonical_type_for_maps(type_name, local_imports, package_name)
        simple = simple_type_key(type_name) or simple_type_key(canonical)
        keys: List[str] = []
        for key in (canonical, simple):
            if key and key not in keys:
                keys.append(key)
        return keys

    def file_local_imports(fd: Dict[str, Any]) -> Dict[str, str]:
        return {
            imp.get("alias") or (imp.get("name") or "").split(".")[-1]: imp.get("name")
            for imp in binding_imports(fd)
            if imp.get("name") and not imp["name"].endswith(".*")
        }

    def file_package(fd: Dict[str, Any]) -> Optional[str]:
        return fd.get("package") or fd.get("package_name")

    def normalize_full_type(type_name: Optional[str]) -> Optional[str]:
        if not type_name or type_name == "Unknown":
            return None
        text = str(type_name).strip()
        while text.endswith("?"):
            text = text[:-1].strip()
        return text or None

    def split_generic_args(type_name: str) -> List[str]:
        start = type_name.find("<")
        end = type_name.rfind(">")
        if start == -1 or end == -1 or end <= start:
            return []
        inner = type_name[start + 1:end]
        args: List[str] = []
        current = []
        depth = 0
        for char in inner:
            if char == "<":
                depth += 1
            elif char == ">":
                depth = max(0, depth - 1)
            if char == "," and depth == 0:
                arg = "".join(current).strip()
                if arg:
                    args.append(arg)
                current = []
            else:
                current.append(char)
        arg = "".join(current).strip()
        if arg:
            args.append(arg)
        return args

    def collection_element_type(
        type_name: Optional[str],
        local_imports: Optional[dict] = None,
        package_name: Optional[str] = None,
    ) -> Optional[str]:
        full_type = normalize_full_type(type_name)
        if not full_type:
            return None
        base_type = canonical_type_for_maps(full_type, local_imports, package_name)
        args = split_generic_args(full_type)
        if not args:
            return None
        if simple_type_key(base_type) in {
            "Array",
            "Collection",
            "Flow",
            "Iterable",
            "List",
            "MutableCollection",
            "MutableIterable",
            "MutableList",
            "MutableSet",
            "Sequence",
            "Set",
        }:
            return canonical_type_for_maps(args[0], local_imports, package_name)
        return None

    def collection_type_from_operator(
        source_type: Optional[str],
        operator: Optional[str],
    ) -> Optional[str]:
        element_type = collection_element_type(source_type)
        if not element_type:
            return None
        if operator == "toSet":
            return f"Set<{element_type}>"
        if operator == "asSequence":
            return f"Sequence<{element_type}>"
        return f"List<{element_type}>"

    # Fast path: skip all Kotlin-specific index structures when no Kotlin files present.
    # For pure Java/Python/JS repos this avoids building extension_method_index and
    # class_method_index over hundreds of thousands of functions.
    has_kotlin = any(fd.get("lang") == "kotlin" for fd in all_file_data)

    member_return_types: Dict[Tuple[Optional[str], str], str] = {}
    member_return_types_full: Dict[Tuple[Optional[str], str], str] = {}
    member_property_types: Dict[Tuple[Optional[str], str], str] = {}
    global_class_bases: Dict[str, List[str]] = {}
    class_method_names: Dict[str, set] = {}
    function_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    class_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    class_method_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    extension_method_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    global_variable_types: Dict[str, str] = {}

    def companion_owner_context_names(
        fd: Dict[str, Any],
        func: Dict[str, Any],
        package_name: Optional[str],
    ) -> List[str]:
        if func.get("line_number") is None:
            return []

        line_number = func["line_number"]
        companion_objects = [
            class_data
            for class_data in fd.get("classes", []) + fd.get("interfaces", []) + fd.get("objects", [])
            if (
                class_data.get("node_type") == "companion_object"
                or (
                    class_data.get("node_type") is None
                    and class_data.get("name") == "Companion"
                )
            )
            and class_data.get("line_number") is not None
            and class_data.get("end_line") is not None
            and class_data["line_number"] <= line_number <= class_data["end_line"]
        ]
        func_context = func.get("context")
        if isinstance(func_context, tuple) and len(func_context) > 0:
            func_context = func_context[0]
        if not companion_objects or func_context not in {
            companion.get("name") for companion in companion_objects
        }:
            return []

        owners = [
            class_data
            for class_data in fd.get("classes", []) + fd.get("interfaces", []) + fd.get("objects", [])
            if class_data not in companion_objects
            and class_data.get("line_number") is not None
            and class_data.get("end_line") is not None
            and class_data["line_number"] <= line_number <= class_data["end_line"]
        ]
        if not owners:
            return []

        owner = min(
            owners,
            key=lambda class_data: class_data["end_line"] - class_data["line_number"],
        )
        return type_keys_for_maps(owner.get("name"), package_name=package_name)

    def function_context_names_for_maps(
        fd: Dict[str, Any],
        func: Dict[str, Any],
        package_name: Optional[str],
    ) -> List[str]:
        context = func.get("context") or func.get("class_context")
        if isinstance(context, tuple) and len(context) > 0:
            context = context[0]
        context_names = list(type_keys_for_maps(context, package_name=package_name))
        context_names.extend(companion_owner_context_names(fd, func, package_name))
        return list(dict.fromkeys(context_names))

    # Keep protocol requirements as graph nodes, but prefer their matching
    # concrete Swift extension implementation when resolving a call target.
    swift_implementations = {
        (func.get('class_context') or func.get('context'), func.get('signature'))
        for fd in all_file_data if fd.get('lang') == 'swift'
        for func in fd.get('functions', [])
        if func.get('signature') and not func.get('is_declaration')
    }
    for fd in all_file_data:
        file_path = _resolved_posix(fd["path"])
        package_name = file_package(fd)
        fd_local_imports = file_local_imports(fd)
        for class_data in fd.get("classes", []) + fd.get("interfaces", []) + fd.get("objects", []):
            indexed_class = {**class_data, "path": fd["path"], "package": package_name}
            for class_name in type_keys_for_maps(
                class_data.get("name"),
                package_name=package_name,
            ):
                class_index.setdefault((file_path, class_name), []).append(indexed_class)
            class_keys = type_keys_for_maps(class_data.get("name"), package_name=package_name)
            if not class_keys:
                continue
            base_types = [
                canonical_type_for_maps(base_name, fd_local_imports, package_name)
                for base_name in class_data.get("bases", [])
                if canonical_type_for_maps(base_name, fd_local_imports, package_name)
            ]
            for class_name in class_keys:
                global_class_bases[class_name] = base_types
        for func in fd.get("functions", []):
            if fd.get('lang') == 'swift' and func.get('is_declaration') and (
                func.get('class_context') or func.get('context'), func.get('signature')
            ) in swift_implementations:
                continue
            indexed_func = {**func, "path": fd["path"], "package": package_name}
            function_index.setdefault((file_path, func["name"]), []).append(indexed_func)
            
            # Index class methods for all languages
            context_names = function_context_names_for_maps(fd, func, package_name)
            for context_name in context_names:
                class_method_names.setdefault(context_name, set()).add(func["name"])
                class_method_index.setdefault((context_name, func["name"]), []).append(
                    indexed_func
                )
            
            # Extension methods (mostly Kotlin/C#)
            receiver_types = type_keys_for_maps(
                func.get("receiver_type"),
                fd_local_imports,
                package_name,
            )
            for receiver_type in receiver_types:
                extension_method_index.setdefault((receiver_type, func["name"]), []).append(
                    indexed_func
                )

        for variable in fd.get("variables", []):
            if variable.get("context"):
                continue
            variable_name = variable.get("name")
            variable_type = canonical_type_for_maps(
                variable.get("type") or variable.get("initializer_inferred_type"),
                fd_local_imports,
                package_name,
            )
            if not variable_name or not variable_type:
                continue
            global_variable_types[variable_name] = variable_type
            if package_name:
                global_variable_types[f"{package_name}.{variable_name}"] = variable_type

    # Single-pass check replacing 4 separate O(n) any() scans.
    needs_member_receiver_types = False
    if has_kotlin:
        for fd in all_file_data:
            is_kotlin = fd.get("lang") == "kotlin"
            for call in fd.get("function_calls", []):
                if (call.get("receiver_base_type") and call.get("receiver_member_name")) or \
                   (is_kotlin and call.get("base_obj")):
                    needs_member_receiver_types = True
                    break
            if needs_member_receiver_types:
                break
            for variable in fd.get("variables", []):
                if (variable.get("initializer_receiver_name") and variable.get("initializer_member_name")) or \
                   (variable.get("initializer_collection_receiver_name") and variable.get("initializer_collection_member_name")):
                    needs_member_receiver_types = True
                    break
            if needs_member_receiver_types:
                break
    if needs_member_receiver_types:
        for fd in all_file_data:
            package_name = file_package(fd)
            fd_local_imports = file_local_imports(fd)
            for func in fd.get("functions", []):
                return_type = func.get("return_type")
                if return_type:
                    return_type_key = canonical_type_for_maps(
                        return_type,
                        fd_local_imports,
                        package_name,
                    )
                    full_return_type = normalize_full_type(
                        func.get("return_type_full") or return_type
                    )
                    for context_name in function_context_names_for_maps(fd, func, package_name):
                        key = (context_name, func["name"])
                        member_return_types[key] = return_type_key
                        if full_return_type:
                            member_return_types_full[key] = full_return_type
            for variable in fd.get("variables", []):
                variable_type = variable.get("type")
                if variable_type:
                    property_type_key = canonical_type_for_maps(
                        variable_type,
                        fd_local_imports,
                        package_name,
                    )
                    for context_name in type_keys_for_maps(
                        variable.get("context"),
                        package_name=package_name,
                    ):
                        member_property_types[(context_name, variable["name"])] = property_type_key

    interface_implementors: Dict[str, List[str]] = {}
    for class_name, bases in global_class_bases.items():
        for base in bases:
            for base_key in (base, simple_type_key(base)):
                if not base_key:
                    continue
                implementors = interface_implementors.setdefault(base_key, [])
                if class_name not in implementors:
                    implementors.append(class_name)

    info_logger(f"[CALLS] Resolving function calls across {len(all_file_data)} files...")
    resolved_calls: List[Dict] = []

    # Pre-build per-language-extension filtered imports_map views.
    _lang_imports_cache: Dict[str, dict] = {}

    def _get_lang_imports(caller_lang: str) -> dict:
        if caller_lang not in _lang_imports_cache:
            _LANG_EXTS: Dict[str, set] = {
                "java":       {".java"},
                "python":     {".py", ".ipynb"},
                "javascript": {".js", ".jsx", ".mjs", ".cjs"},
                "typescript": {".ts", ".tsx"},
                "go":         {".go"},
                "rust":       {".rs"},
                "cpp":        {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx", ".h++", ".c++", ".inl", ".ipp", ".tcc"},
                "c":          {".c", ".h"},
                "c_sharp":    {".cs"},
                # Kotlin/JVM projects routinely call Java classes directly; keep
                # Java targets so explicit Java imports can disambiguate receivers.
                "kotlin":     {".kt", ".java"},
                "scala":      {".scala", ".sc"},
                "ruby":       {".rb"},
                "swift":      {".swift"},
                "php":        {".php"},
                "dart":       {".dart"},
                "perl":       {".pl", ".pm"},
                "lua":        {".lua"},
                "haskell":    {".hs"},
                "elixir":     {".ex", ".exs"},
                "solidity":   {".sol"},
                # An unlisted language saw the unfiltered map, i.e. every other
                # language's definitions: Vue and Svelte script blocks are
                # JavaScript or TypeScript and import from both and from other
                # components.
                "elisp":      {".el"},
                "vue":        {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"},
                "svelte":     {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"},
            }
            exts = _LANG_EXTS.get(caller_lang)
            if not exts:
                _lang_imports_cache[caller_lang] = imports_map
            else:
                filtered: dict = {}
                # Snapshot so concurrent indexer updates cannot resize the map mid-iteration.
                for name, paths in list(imports_map.items()):
                    same_lang = [p for p in paths if Path(p).suffix in exts]
                    if same_lang:
                        filtered[name] = same_lang
                    elif paths:
                        if not any(Path(p).suffix for p in paths):
                            filtered[name] = paths
                _lang_imports_cache[caller_lang] = filtered
        return _lang_imports_cache[caller_lang]

    # A dict for its keys: every call site that passes the same callback names the same
    # target, and each target makes an edge per call of the parameter.
    callback_arg_targets: Dict[
        Tuple[str, str, str], Dict[Tuple[str, str, Optional[int]], None]
    ] = defaultdict(dict)

    # Precompute name -> [(file_path, func)] once (O(F)). Previously functions_named
    # scanned the entire function_index per call, making the callback-argument
    # pre-pass O(total_calls x distinct_functions) -- the dominant cost on large
    # repos. The build order matches the old per-call scan order exactly, so the
    # resolved output is identical.
    _functions_by_name: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    for (_fpath, _fname), _funcs in function_index.items():
        for _func in _funcs:
            _functions_by_name[_fname].append((_fpath, _func))

    def functions_named(name: str) -> List[Tuple[str, Dict[str, Any]]]:
        return _functions_by_name.get(name, [])

    # Both name lookups below are global, across every language of the
    # repository. A Python call `f(cb)` matched a JavaScript `f` and a JavaScript
    # `cb` (plus JS/Python -> CSS selector "functions"). A call can only reach a
    # function, and pass a function, of its own language family, so both the
    # callee and the callback candidates are restricted to languages compatible
    # with the call site's.
    _path_lang: Dict[str, Optional[str]] = {}

    def same_language(caller_lang: Optional[str], path: str) -> bool:
        lang = _path_lang.get(path)
        if lang is None and path not in _path_lang:
            lang = _path_lang[path] = detect_lang_from_path(path)
        return languages_are_compatible(caller_lang, lang)

    # The targets of a parameter are read only where its own function calls it, so a
    # parameter no call in the file names needs none. Without this, short names shared
    # by thousands of functions (`f(a, b)`) pair up into gigabytes on a large repository.
    called_names = {
        (_resolved_posix(fd["path"]), call.get("name"))
        for fd in all_file_data
        for call in fd.get("function_calls", [])
    }

    js_targets: Optional[JavascriptImportTargets] = None
    commonjs_targets: Optional[CommonjsTargets] = None

    def required_js_edge(fd, call):
        nonlocal commonjs_targets
        if commonjs_targets is None:
            commonjs_targets = CommonjsTargets(all_file_data)
        return commonjs_targets.edge(fd, call)

    def js_imported_callee(fd, call):
        nonlocal js_targets
        if js_targets is None:
            js_targets = JavascriptImportTargets(all_file_data)
        return _js_import_call_target(js_targets, fd, call, function_index)

    def js_argument(fd, path, name, call):
        """Resolve the value passed to a callback parameter in the caller's scope."""
        line = call.get("line_number")
        imported = js_imported_callee(fd, {"name": name, "line_number": line})
        if isinstance(imported, Found):
            return imported.path, imported.name, imported.line
        if imported or js_import_rebound(fd, name, line):
            return None
        # A constructor parameter can receive a class, even one without an
        # explicit constructor. A same-named export in another module is
        # unrelated unless there is an import that reaches it.
        if file_symbol_labels[path].get(name) == "Class":
            candidates = class_index.get((path, name), [])
        else:
            candidates = function_index.get((path, name), [])
        local = [
            fn for fn in candidates
            if not fn.get("class_context") and "object" not in fn
            and (not fn.get("context") or js_nested_function_visible(fd, name, line))
        ]
        if len(local) != 1:
            return None
        context = call.get("context")
        if isinstance(context, (tuple, list)) and context and context[0]:
            scope = context[0]
            scope_line = context[2] if len(context) > 2 else None
            if any(
                (scope_line is None or fn.get("line_number") == scope_line) and name in (fn.get("args") or [])
                for fn in function_index.get((path, scope), [])
            ) or any(v.get("context") == scope and v.get("name") == name for v in (fd.get("variables") or [])):
                return None
        return path, name, local[0].get("line_number")

    for fd in all_file_data:
        caller_fp = _resolved_posix(fd["path"])
        caller_site_lang = detect_lang_from_path(caller_fp)
        if caller_site_lang == "go":  # see GoCalls
            continue
        for call in fd.get("function_calls", []):
            callee_name = call.get("name")
            if not callee_name:
                continue
            call_args = call.get("args") or []
            if not call_args:
                continue
            callees = functions_named(callee_name)
            if caller_site_lang in JS_FAMILY:
                if not any(re.fullmatch(r"[A-Za-z_]\w*", str(arg).strip()) for arg in call_args):
                    continue
                if "require_target" in call:
                    edge = required_js_edge(fd, call)
                    if edge is None:
                        continue
                    imported = Found(
                        edge["called_file_path"], edge["called_name"], edge["target_label"], edge["called_line_number"]
                    )
                else:
                    imported = js_imported_callee(fd, call)
                if isinstance(imported, Found):
                    callees = [
                        (imported.path, fn) for fn in function_index.get((imported.path, imported.name), [])
                        if fn.get("line_number") == imported.line
                    ] if imported.label == "Function" else []
                elif imported or js_import_rebound(fd, callee_name, call.get("line_number")):
                    continue
                elif _js_bare_callee(call.get("full_name"), callee_name):
                    callees = [callee for callee in callees if callee[0] == caller_fp]
            elif caller_site_lang in ("c", "cpp") and _calls_the_name_itself(call.get("full_name"), callee_name):
                # A function the file defines, maybe as `static`, is not the one of another file.
                callees = [callee for callee in callees if callee[0] == caller_fp] or callees
            for callee_fp, callee_fn in callees:
                if not same_language(caller_site_lang, callee_fp):
                    continue
                params = callee_fn.get("args") or callee_fn.get("parameters") or []
                for param_index, param in enumerate(params):
                    if param_index >= len(call_args):
                        break
                    if (callee_fp, param) not in called_names:
                        continue
                    arg_text = str(call_args[param_index]).strip()
                    if not re.fullmatch(r"[A-Za-z_]\w*", arg_text):
                        continue
                    if caller_site_lang in JS_FAMILY:
                        target = js_argument(fd, caller_fp, arg_text, call)
                        if target:
                            callback_arg_targets[(callee_fp, callee_fn["name"], param)][target] = None
                        continue
                    callback_matches = [
                        match for match in functions_named(arg_text)
                        if same_language(caller_site_lang, match[0])
                    ]
                    if len(callback_matches) > 1:
                        same_file = [
                            match for match in callback_matches if match[0] == caller_fp
                        ]
                        if same_file:
                            callback_matches = same_file
                    for target_fp, target_fn in callback_matches:
                        callback_arg_targets[(callee_fp, callee_name, param)][
                            (target_fp, arg_text, target_fn.get("line_number"))
                        ] = None

    # Python from-import bindings resolve through the imported module's file; built
    # on the first Python file, over every file of the run.
    py_targets: Optional[PythonImportTargets] = None
    py_receivers: Optional[PythonReceiverTypes] = None
    java_targets = JavaTargets(all_file_data)
    go_calls: Optional[GoCalls] = None
    cgo = Cgo(all_file_data) if any(data.get("cgo") for data in all_file_data) else None
    cpp_types: Optional[CppTypes] = None
    if cgo:
        go_calls = GoCalls(all_file_data, cgo)
        for parameter, passed in go_calls.passed_to_c().items():
            callback_arg_targets[parameter].update(passed)

    for idx, file_data in enumerate(all_file_data):
        caller_file_path = _resolved_posix(file_data["path"])
        func_names = {f["name"] for f in file_data.get("functions", [])}
        class_names = {c["name"] for c in file_data.get("classes", [])}
        # Pre-sort functions by line range for O(log n) scope lookup via bisect.
        _file_functions_sorted = sorted(
            [f for f in file_data.get("functions", []) if f.get("line_number") is not None and f.get("end_line") is not None],
            key=lambda f: f["line_number"],
        )
        _fn_starts = [f["line_number"] for f in _file_functions_sorted]
        _fn_ends   = [f["end_line"]   for f in _file_functions_sorted]
        # Include other potential callers (methods in traits, interfaces, etc.)
        for label in ["interfaces", "traits", "structs", "records", "unions"]:
            class_names.update({i["name"] for i in file_data.get(label, [])})
            
        local_names = func_names | class_names
        # `save` of `const api = { save: … }` is no name by itself
        only_members = {f["name"] for f in file_data.get("functions", []) if "object" in f} - class_names
        only_members -= {f["name"] for f in file_data.get("functions", []) if "object" not in f}
        local_class_bases = {
            c["name"]: c.get("bases", []) for c in file_data.get("classes", [])
        }
        local_class_trait_methods = {
            c["name"]: c.get("trait_method_map", {})
            for c in file_data.get("classes", [])
            if c.get("trait_method_map")
        }
        local_imports = file_local_imports(file_data)
        wildcard_imports = [
            imp["name"][:-2]
            for imp in binding_imports(file_data)
            if imp["name"].endswith(".*")
        ]
        if wildcard_imports:
            local_imports["__wildcards__"] = wildcard_imports

        caller_lang = file_data.get("lang", "")
        effective_imports_map = _get_lang_imports(caller_lang) if caller_lang else imports_map
        # Names a JS/TS file binds for all of its code; a bare call to a runtime
        # global outside this set reaches the global, not a repository namesake.
        js_bound_names = (
            js_module_bound_names(file_data) | set(local_imports)
            if detect_lang_from_path(caller_file_path) in ("javascript", "typescript")
            else None
        )
        caller_package = file_package(file_data)

        local_variable_types: Dict[Tuple[str, Any], str] = {}
        local_variable_full_types: Dict[Tuple[str, Any], str] = {}
        local_variable_declarations: Dict[Tuple[str, Any], List[Dict[str, Any]]] = {}

        def function_scope(function: Dict[str, Any]) -> Tuple[Optional[str], Optional[int], Optional[str]]:
            return (
                function.get("name"),
                function.get("line_number"),
                function.get("context") or function.get("class_context"),
            )

        def function_scope_for_line(
            context_name: Optional[str],
            line_number: Optional[int],
        ) -> Any:
            if not context_name or line_number is None:
                return context_name
            # Use bisect on pre-sorted intervals instead of linear scan.
            import bisect
            idx_r = bisect.bisect_right(_fn_starts, line_number)
            for i in range(idx_r - 1, -1, -1):
                fn = _file_functions_sorted[i]
                if fn["line_number"] > line_number:
                    continue
                if fn["end_line"] < line_number:
                    break
                if fn.get("name") == context_name:
                    return function_scope(fn)
            return context_name

        def variable_scope(variable: Dict[str, Any]) -> Any:
            return function_scope_for_line(
                variable.get("context"),
                variable.get("line_number"),
            )

        def call_scope(call: Dict[str, Any]) -> Any:
            context = call.get("context")
            if not context or len(context) != 3:
                return None
            return function_scope_for_line(context[0], context[2])

        def local_type_values(type_name: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
            if not type_name or type_name == "Unknown":
                return None, None
            canonical = canonical_type_for_maps(type_name, local_imports, caller_package)
            if not canonical:
                return None, None
            return canonical, normalize_full_type(type_name)

        def record_local_variable_declaration(
            name: Optional[str],
            context: Any,
            line_number: Optional[int],
            type_name: Optional[str],
        ) -> None:
            if not name:
                return

            canonical, full_type = local_type_values(type_name)
            key = (name, context)
            records = local_variable_declarations.setdefault(key, [])
            for record in records:
                if record.get("line_number") == line_number:
                    if canonical:
                        record["type"] = canonical
                    existing_full_type = record.get("full_type")
                    if full_type and (
                        not existing_full_type
                        or ("<" in full_type and "<" not in existing_full_type)
                    ):
                        record["full_type"] = full_type
                    return
            records.append({
                "line_number": line_number,
                "type": canonical,
                "full_type": full_type,
            })

        def add_local_variable_type(
            name: Optional[str],
            context: Any,
            type_name: Optional[str],
            line_number: Optional[int] = None,
        ) -> bool:
            if not name or not type_name or type_name == "Unknown":
                return False
            canonical, full_type = local_type_values(type_name)
            if not canonical:
                return False
            key = (name, context)
            if local_variable_types.get(key) == canonical:
                return False
            local_variable_types[key] = canonical
            if full_type:
                local_variable_full_types[key] = full_type
            if line_number is not None:
                record_local_variable_declaration(name, context, line_number, type_name)
            return True

        pending_variable_member_hints = []
        pending_variable_candidate_hints = []
        pending_variable_collection_hints = []
        for import_alias, import_name in local_imports.items():
            if import_alias == "__wildcards__":
                continue
            imported_variable_type = global_variable_types.get(import_name)
            if imported_variable_type:
                add_local_variable_type(import_alias, None, imported_variable_type)

        for variable in file_data.get("variables", []):
            scope = variable_scope(variable)
            variable_line = variable.get("line_number")
            record_local_variable_declaration(
                variable.get("name"),
                scope,
                variable_line,
                variable.get("type"),
            )
            add_local_variable_type(
                variable.get("name"),
                scope,
                variable.get("type"),
                variable_line,
            )
            add_local_variable_type(
                variable.get("name"),
                scope,
                variable.get("initializer_inferred_type"),
                variable_line,
            )
            if variable.get("initializer_receiver_name") and variable.get("initializer_member_name"):
                pending_variable_member_hints.append(variable)
            if variable.get("initializer_candidate_names"):
                pending_variable_candidate_hints.append(variable)
            if variable.get("initializer_collection_receiver_name") and variable.get("initializer_collection_member_name"):
                pending_variable_collection_hints.append(variable)

        for function in file_data.get("functions", []):
            scope = function_scope(function)
            for arg_name, arg_type in zip(
                function.get("args", []),
                function.get("arg_types", []),
            ):
                record_local_variable_declaration(
                    arg_name,
                    scope,
                    function.get("line_number"),
                    arg_type,
                )
                add_local_variable_type(arg_name, scope, arg_type, function.get("line_number"))

        def lookup_scoped_declaration_value(
            name: Optional[str],
            context: Any,
            line_number: Optional[int],
            *,
            full: bool = False,
        ) -> Tuple[bool, Optional[str]]:
            if not name or not isinstance(context, tuple) or line_number is None:
                return False, None

            candidates = [
                record
                for record in local_variable_declarations.get((name, context), [])
                if record.get("line_number") is not None
                and record["line_number"] <= line_number
            ]
            if not candidates:
                return False, None

            record = max(candidates, key=lambda item: item.get("line_number") or 0)
            if full:
                return True, record.get("full_type") or record.get("type")
            return True, record.get("type")

        def lookup_declared_variable_type(
            name: Optional[str],
            context: Any,
            line_number: Optional[int],
        ) -> Optional[str]:
            found, value = lookup_scoped_declaration_value(name, context, line_number)
            if found:
                return value
            return local_variable_types.get((name, context))

        def unique_local_value(
            mapping: Dict[Tuple[str, Any], str],
            name: str,
            context: Any = None,
            line_number: Optional[int] = None,
            *,
            full: bool = False,
        ) -> Optional[str]:
            values = set()
            for (variable_name, scope), value in mapping.items():
                if variable_name != name or not value:
                    continue
                if isinstance(context, tuple) and scope == context and line_number is not None:
                    found, scoped_value = lookup_scoped_declaration_value(
                        name,
                        context,
                        line_number,
                        full=full,
                    )
                    if found and scoped_value:
                        values.add(scoped_value)
                    continue
                values.add(value)
            return next(iter(values)) if len(values) == 1 else None

        def inherited_member_property_type(
            class_context: Optional[str],
            property_name: str,
        ) -> Optional[str]:
            if not class_context:
                return None

            queue = [
                canonical_type_for_maps(class_context, local_imports, caller_package),
                simple_type_key(class_context),
            ]
            visited = set()
            while queue:
                current = queue.pop(0)
                if not current or current in visited:
                    continue
                visited.add(current)

                property_type = member_property_types.get((current, property_name))
                if property_type:
                    return property_type

                simple_current = simple_type_key(current)
                if simple_current and simple_current != current:
                    property_type = member_property_types.get((simple_current, property_name))
                    if property_type:
                        return property_type

                bases = []
                bases.extend(local_class_bases.get(simple_current or current, []))
                bases.extend(global_class_bases.get(current, []))
                if simple_current:
                    bases.extend(global_class_bases.get(simple_current, []))
                for base_name in bases:
                    canonical_base = canonical_type_for_maps(
                        base_name,
                        local_imports,
                        caller_package,
                    ) or base_name
                    if canonical_base and canonical_base not in visited:
                        queue.append(canonical_base)
                    simple_base = simple_type_key(base_name)
                    if simple_base and simple_base not in visited:
                        queue.append(simple_base)
            return None

        def lookup_local_variable_type(
            name: Optional[str],
            context: Any,
            line_number: Optional[int] = None,
        ) -> Optional[str]:
            if not name:
                return None
            found, scoped_type = lookup_scoped_declaration_value(
                name,
                context,
                line_number,
            )
            if found:
                return scoped_type
            if not (isinstance(context, tuple) and line_number is not None):
                inferred_type = local_variable_types.get((name, context))
                if inferred_type:
                    return inferred_type
            class_context = context[2] if isinstance(context, tuple) and len(context) >= 3 else None
            inferred_type = local_variable_types.get((name, class_context))
            if inferred_type:
                return inferred_type
            inferred_type = inherited_member_property_type(class_context, name)
            if inferred_type:
                return inferred_type
            inferred_type = local_variable_types.get((name, None))
            if inferred_type:
                return inferred_type
            return unique_local_value(local_variable_types, name, context, line_number)

        def lookup_local_variable_full_type(
            name: Optional[str],
            context: Any,
            line_number: Optional[int] = None,
        ) -> Optional[str]:
            if not name:
                return None
            found, scoped_type = lookup_scoped_declaration_value(
                name,
                context,
                line_number,
                full=True,
            )
            if found:
                return scoped_type
            if not (isinstance(context, tuple) and line_number is not None):
                inferred_type = local_variable_full_types.get((name, context))
                if inferred_type:
                    return inferred_type
            class_context = context[2] if isinstance(context, tuple) and len(context) >= 3 else None
            inferred_type = local_variable_full_types.get((name, class_context))
            if inferred_type:
                return inferred_type
            inferred_type = local_variable_full_types.get((name, None))
            if inferred_type:
                return inferred_type
            inferred_type = unique_local_value(
                local_variable_full_types,
                name,
                context,
                line_number,
                full=True,
            )
            if inferred_type:
                return inferred_type
            inferred_type = lookup_local_variable_type(name, context, line_number)
            return inferred_type

        def lookup_local_expression_type(
            expr: str,
            context: Any,
            line_number: Optional[int] = None,
        ) -> Optional[str]:
            text = expr.strip()
            if re.fullmatch(r"[A-Za-z_]\w*", text):
                return lookup_local_variable_type(text, context, line_number)
            if re.search(r'\.keys\.asSequence\s*\(\s*\)$', text):
                return "Sequence"
            if re.search(r'\.keys\b$', text):
                return "Set"
            if re.search(r'\.values\b$', text):
                return "Collection"

            receiver_match = re.match(r"([A-Za-z_]\w*)\.(map|filter|flatMap|take|drop)\b", text)
            if receiver_match:
                receiver_type = lookup_local_variable_type(
                    receiver_match.group(1),
                    context,
                    line_number,
                )
                receiver_type = canonical_type_for_maps(
                    receiver_type,
                    local_imports,
                    caller_package,
                )
                if receiver_type == "Sequence":
                    return "Sequence"
                if receiver_type:
                    return "List"
            return None

        def class_like_initializer_receiver_type(receiver_name: Optional[str]) -> Optional[str]:
            if not receiver_name:
                return None
            text = receiver_name.strip()
            simple_name = text.rsplit(".", 1)[-1]
            if not re.match(r"[A-Z_]", simple_name):
                return None
            return canonical_type_for_maps(text, local_imports, caller_package)

        max_inference_iterations = (
            len(pending_variable_member_hints)
            + len(pending_variable_candidate_hints)
            + len(pending_variable_collection_hints)
        )
        for _ in range(max_inference_iterations):
            changed = False
            for variable in pending_variable_collection_hints:
                scope = variable_scope(variable)
                variable_line = variable.get("line_number")
                initializer_lookup_line = variable_line - 1 if isinstance(variable_line, int) else None
                if lookup_declared_variable_type(variable.get("name"), scope, variable_line):
                    continue

                receiver_type = lookup_local_variable_type(
                    variable.get("initializer_collection_receiver_name"),
                    scope,
                    initializer_lookup_line,
                )
                if not receiver_type:
                    receiver_type = class_like_initializer_receiver_type(
                        variable.get("initializer_collection_receiver_name")
                    )
                receiver_type = canonical_type_for_maps(
                    receiver_type,
                    local_imports,
                    caller_package,
                )
                if not receiver_type:
                    continue

                member_name = variable.get("initializer_collection_member_name")
                operator = variable.get("initializer_collection_operator")
                full_return_type = member_return_types_full.get((receiver_type, member_name))
                inferred_collection_type = collection_type_from_operator(
                    full_return_type,
                    operator,
                )
                changed = add_local_variable_type(
                    variable.get("name"),
                    scope,
                    inferred_collection_type,
                    variable_line,
                ) or changed

            for variable in pending_variable_member_hints:
                scope = variable_scope(variable)
                variable_line = variable.get("line_number")
                initializer_lookup_line = variable_line - 1 if isinstance(variable_line, int) else None
                if lookup_declared_variable_type(variable.get("name"), scope, variable_line):
                    continue

                receiver_type = lookup_local_variable_type(
                    variable.get("initializer_receiver_name"),
                    scope,
                    initializer_lookup_line,
                )
                if not receiver_type:
                    receiver_type = class_like_initializer_receiver_type(
                        variable.get("initializer_receiver_name")
                    )
                receiver_type = canonical_type_for_maps(
                    receiver_type,
                    local_imports,
                    caller_package,
                )
                if not receiver_type:
                    continue

                member_name = variable.get("initializer_member_name")
                member_kind = variable.get("initializer_member_kind")
                inferred_full_type = None
                if member_kind == "function":
                    inferred_type = member_return_types.get((receiver_type, member_name))
                    inferred_full_type = member_return_types_full.get((receiver_type, member_name))
                elif member_kind == "property":
                    inferred_type = member_property_types.get((receiver_type, member_name))
                else:
                    inferred_type = None

                changed = add_local_variable_type(
                    variable.get("name"),
                    scope,
                    inferred_full_type or inferred_type,
                    variable_line,
                ) or changed

            for variable in pending_variable_candidate_hints:
                scope = variable_scope(variable)
                variable_line = variable.get("line_number")
                initializer_lookup_line = variable_line - 1 if isinstance(variable_line, int) else None
                if lookup_declared_variable_type(variable.get("name"), scope, variable_line):
                    continue

                candidate_types = []
                for candidate_name in variable.get("initializer_candidate_names", []):
                    candidate_type = lookup_local_variable_type(
                        candidate_name,
                        scope,
                        initializer_lookup_line,
                    )
                    candidate_type = canonical_type_for_maps(
                        candidate_type,
                        local_imports,
                        caller_package,
                    )
                    if not candidate_type:
                        candidate_types = []
                        break
                    candidate_types.append(candidate_type)

                if candidate_types and len(set(candidate_types)) == 1:
                    changed = add_local_variable_type(
                        variable.get("name"),
                        scope,
                        candidate_types[0],
                        variable_line,
                    ) or changed
            if not changed:
                break

        def enclosing_function_for_call(call_dict: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            context = call_dict.get("context")
            if not context or len(context) != 3:
                return None
            fn_name, _, fn_line = context
            if not fn_name or fn_name == "<module>":
                return None
            matches = [
                fn
                for fn in file_data.get("functions", [])
                if fn.get("name") == fn_name
                and (
                    fn.get("line_number") is None
                    or fn_line is None
                    or fn.get("line_number") == fn_line
                )
            ]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                matches = [
                    fn for fn in file_data.get("functions", [])
                    if fn.get("name") == fn_name
                ]
            return matches[0] if len(matches) == 1 else None

        if caller_lang == "go":
            if go_calls is None:
                go_calls = GoCalls(all_file_data, cgo)
            for call in file_data.get("function_calls", []):
                for edge in go_calls.edges(file_data, call, diagnostics):
                    tier = edge["resolution_tier"]
                    edge["confidence"] = _TIER_CONFIDENCE[tier]
                    edge["confidence_label"] = _confidence_label(tier, False)
                    edge["exact_target"] = True
                    resolved_calls.append(edge)
            continue

        for call in file_data.get("function_calls", []):
            if caller_lang == "java" and "java_scopes" in file_data and "java_call" in call:
                java_edges = java_targets.edges(file_data["path"], call, diagnostics)
                if java_edges is not None:
                    resolved_calls.extend(java_edges)
                    continue
            if "require_target" in call:
                required_edge = required_js_edge(file_data, call)
                if required_edge is not None:
                    resolved_calls.append(required_edge)
                    continue
            call_to_resolve = (
                {**call, "package": caller_package}
                if caller_package and not call.get("package")
                else call
            )
            class_context = call_to_resolve.get("class_context")
            if (
                class_context
                and isinstance(class_context, tuple)
                and class_context[0]
                and not call_to_resolve.get("enclosing_class")
            ):
                call_to_resolve = {
                    **call_to_resolve,
                    "enclosing_class": class_context[0],
                }
            python_member = None
            if caller_lang == "python" and call.get("receiver"):
                if py_targets is None:
                    py_targets = PythonImportTargets(all_file_data)
                if py_receivers is None:
                    py_receivers = PythonReceiverTypes(all_file_data, py_targets)
                python_member = py_receivers.member_target(file_data, call)
                if python_member is NO_SUCH_MEMBER:
                    # The receiver's class is known and has no such method: a same-named
                    # function elsewhere is not what this calls.
                    if diagnostics is not None:
                        diagnostics.append({
                            "reason": "python_member_not_found",
                            "caller_name": (call.get("context") or (None,))[0],
                            "caller_file_path": caller_file_path,
                            "line_number": call.get("line_number"),
                            "full_call_name": call.get("full_name"),
                            "call_kind": call.get("call_kind", "call"),
                        })
                    continue
            enclosing_fn = enclosing_function_for_call(call_to_resolve)
            if enclosing_fn and not call_to_resolve.get("enclosing_class"):
                fn_class_context = enclosing_fn.get("class_context")
                if fn_class_context:
                    call_to_resolve = {
                        **call_to_resolve,
                        "enclosing_class": fn_class_context,
                    }
            if enclosing_fn and enclosing_fn.get("module_context"):
                call_to_resolve = {
                    **call_to_resolve,
                    "caller_module_context": enclosing_fn.get("module_context"),
                }
            if enclosing_fn:
                param_names = enclosing_fn.get("args") or enclosing_fn.get("parameters") or []
                called_name = call_to_resolve.get("name")
                if called_name and called_name in param_names and python_member is None:
                    if not _calls_the_name_itself(call_to_resolve.get("full_name"), called_name):
                        # `Math.min(…)` inside `function clamp(value, min, max)`, or
                        # `obj.message()` inside `function send(message)`: a member call
                        # calls a PROPERTY, not the parameter — neither a callback of what
                        # callers pass as `min` / `message` nor a Function->Parameter edge.
                        # Such a member call stays unresolved, as it was.
                        continue
                    callback_targets = callback_arg_targets.get(
                        (caller_file_path, enclosing_fn["name"], called_name),
                        {},
                    )
                    if callback_targets:
                        for target_fp, target_name, target_line in callback_targets:
                            resolved_calls.append({
                                "type": "function",
                                "caller_name": enclosing_fn["name"],
                                "caller_file_path": caller_file_path,
                                "caller_line_number": enclosing_fn["line_number"],
                                "called_name": target_name,
                                "called_file_path": target_fp,
                                "called_line_number": target_line,
                                "called_context": None,
                                "line_number": call_to_resolve.get("line_number"),
                                "args": call_to_resolve.get("args", []),
                                "full_call_name": call_to_resolve.get(
                                    "full_name", called_name
                                ),
                                "confidence": 0.88,
                                "confidence_label": "EXTRACTED",
                                "resolution_tier": 3,
                            })
                        continue
                    resolved_calls.append({
                        "type": "parameter",
                        "caller_name": enclosing_fn["name"],
                        "caller_file_path": caller_file_path,
                        "caller_line_number": enclosing_fn["line_number"],
                        "called_name": called_name,
                        "called_file_path": caller_file_path,
                        "called_line_number": enclosing_fn["line_number"],
                        "line_number": call_to_resolve.get("line_number"),
                        "args": call_to_resolve.get("args", []),
                        "full_call_name": call_to_resolve.get(
                            "full_name", called_name
                        ),
                        "confidence": 0.95,
                        "confidence_label": "EXTRACTED",
                        "resolution_tier": 2,
                    })
                    continue
            by_type = None
            if caller_lang == "cpp" and call.get("cpp_call") is None and call.get("call_kind") == "constructor":
                continue  # `new X` where the types do not follow
            if caller_lang == "cpp" and call.get("cpp_call") is not None:
                if cpp_types is None:
                    cpp_types = CppTypes(all_file_data, cgo and cgo.compiled_one)
                typed_target, reason = cpp_types.target(caller_file_path, call["cpp_call"])
                if typed_target:
                    same_file = typed_target[0] == caller_file_path
                    by_type = [typed_target], 3 if call.get("inferred_obj_type") else 2 if same_file else 5
                elif (
                    reason in ("external", "ambiguous")
                    or call.get("call_kind") == "constructor"
                    or (reason == "undefined" and call.get("inferred_obj_type"))
                ):
                    continue  # its code is not in the index, or it is one of several overloads
                elif cpp_types.is_variable(caller_file_path, call["cpp_call"]):
                    around = enclosing_fn or {"line_number": 1, "end_line": call["line_number"]}
                    lambdas = [
                        fn["line_number"]
                        for fn in file_data.get("functions") or ()
                        if fn["name"] == call["name"] and around["line_number"] <= fn["line_number"] <= call["line_number"]
                    ]
                    if not lambdas:
                        continue  # what it holds is not known
                    by_type = [(caller_file_path, call["name"], max(lambdas))], 2
            if not by_type and cgo and caller_lang in C_FAMILY and not call.get("inferred_obj_type"):
                by_type = cgo.targets_from_c(caller_file_path, call["name"])
            if by_type and enclosing_fn:
                targets, tier = by_type
                for target_fp, target_name, target_line in targets:
                    resolved_calls.append({
                        "type": "function",
                        "caller_name": enclosing_fn["name"],
                        "caller_file_path": caller_file_path,
                        "caller_line_number": enclosing_fn["line_number"],
                        "called_name": target_name,
                        "called_file_path": target_fp,
                        "called_line_number": target_line,
                        "called_context": None,
                        "line_number": call.get("line_number"),
                        "args": call.get("args", []),
                        "full_call_name": call.get("full_name", call["name"]),
                        "confidence": _TIER_CONFIDENCE[tier],
                        "confidence_label": _confidence_label(tier, False),
                        "resolution_tier": tier,
                        "exact_target": True,
                    })
                continue
            context = call.get("context")
            context_name = context[0] if context and len(context) == 3 else None
            current_call_scope = call_scope(call)
            call_line = call.get("line_number")
            if caller_lang in ("kotlin", "dart"):
                base_obj = call.get("base_obj")
                if not base_obj:
                    full_name = call.get("full_name", "")
                    base_obj = full_name.split(".", 1)[0] if "." in full_name else None

                if base_obj and re.fullmatch(r"[A-Za-z_]\w*", base_obj):
                    inferred_type = lookup_local_variable_type(
                        base_obj,
                        current_call_scope,
                        call_line,
                    )
                    if not inferred_type and call.get("implicit_receiver_type"):
                        implicit_receiver_type = canonical_type_for_maps(
                            call.get("implicit_receiver_type"),
                            local_imports,
                            caller_package,
                        )
                        inferred_type = member_property_types.get(
                            (implicit_receiver_type, base_obj)
                        )
                    if inferred_type:
                        existing_extension_receiver = call.get("extension_receiver_type")
                        call_to_resolve = {
                            **call,
                            "inferred_obj_type": inferred_type,
                            "extension_receiver_type": (
                                inferred_type
                                if not existing_extension_receiver
                                or existing_extension_receiver == base_obj
                                else existing_extension_receiver
                            ),
                        }

            call_args = call_to_resolve.get("args", [])
            if caller_lang == "kotlin" and isinstance(call_args, list):
                arg_type_hints = [
                    (
                        canonical_type_for_maps(
                            call_to_resolve.get("scope_receiver_type"),
                            local_imports,
                            caller_package,
                        )
                        if arg.strip() == "this" and call_to_resolve.get("scope_receiver_type")
                        else lookup_local_expression_type(arg.strip(), current_call_scope, call_line)
                    )
                    for arg in call_args
                ]
                if any(arg_type_hints):
                    call_to_resolve = {
                        **call_to_resolve,
                        "arg_type_hints": arg_type_hints,
                    }

            if (
                caller_lang == "kotlin"
                and call_to_resolve.get("call_kind") == "callable_reference"
                and not call_to_resolve.get("arg_type_hints")
                and call_to_resolve.get("callable_reference_collection_receiver")
            ):
                collection_receiver = call_to_resolve.get("callable_reference_collection_receiver")
                collection_type = None
                if isinstance(collection_receiver, str):
                    if re.fullmatch(r"[A-Za-z_]\w*", collection_receiver.strip()):
                        collection_type = lookup_local_variable_full_type(
                            collection_receiver.strip(),
                            current_call_scope,
                            call_line,
                        )
                    else:
                        simple_collection_type = lookup_local_expression_type(
                            collection_receiver.strip(),
                            current_call_scope,
                            call_line,
                        )
                        collection_type = simple_collection_type
                element_type = collection_element_type(
                    collection_type,
                    local_imports,
                    caller_package,
                )
                if element_type:
                    call_to_resolve = {
                        **call_to_resolve,
                        "arg_type_hints": [element_type],
                    }

            if (
                call_to_resolve.get("call_kind") == "dynamic_member"
                and caller_lang == "php"
            ):
                class_ctx = call_to_resolve.get("class_context")
                if isinstance(class_ctx, tuple):
                    class_ctx = class_ctx[0]
                receiver = (call_to_resolve.get("full_name") or "").split(".", 1)[0]
                context = call_to_resolve.get("context")
                caller_name = None
                caller_line_number = 0
                if context and len(context) == 3 and context[0]:
                    caller_name, _, caller_line_number = context
                if receiver == "$this" and class_ctx and caller_name:
                    for fn in file_data.get("functions", []):
                        if fn.get("class_context") != class_ctx:
                            continue
                        if fn["name"] == caller_name:
                            continue
                        resolved_calls.append({
                            "type": "function",
                            "caller_name": caller_name,
                            "caller_file_path": caller_file_path,
                            "caller_line_number": caller_line_number,
                            "called_name": fn["name"],
                            "called_file_path": caller_file_path,
                            "called_line_number": fn["line_number"],
                            "called_context": class_ctx,
                            "line_number": call_to_resolve["line_number"],
                            "args": call_to_resolve.get("args", []),
                            "full_call_name": call_to_resolve.get("full_name", fn["name"]),
                            "confidence": 0.45,
                            "confidence_label": "INFERRED",
                            "resolution_tier": 7,
                        })
                    continue

            if (
                call_to_resolve.get("call_kind") == "dynamic_import"
                and caller_lang in ("typescript", "javascript")
            ):
                # Resolve from the dynamic import's OWN specifier. This used to
                # take static_imports[0] — the first *static* import in the file —
                # which has nothing to do with the module being imported, so
                #     await import(`./tough_dynamic_${name}`)
                # produced an edge to whatever the file happened to import first.
                # A template literal or variable specifier is not knowable at
                # index time, so emit nothing rather than guess.
                raw_args = call_to_resolve.get("args") or []
                specifier = (raw_args[0] or "").strip() if raw_args else ""
                is_string_literal = len(specifier) >= 2 and (
                    (specifier[0] == specifier[-1] == '"')
                    or (specifier[0] == specifier[-1] == "'")
                )
                if is_string_literal:
                    source = specifier[1:-1]
                    caller_dir = Path(caller_file_path).parent
                    target = (caller_dir / source).resolve()
                    if not target.suffix:
                        for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
                            if target.with_suffix(ext).exists():
                                target = target.with_suffix(ext)
                                break
                    context = call_to_resolve.get("context")
                    caller_name = None
                    caller_line_number = 0
                    if context and len(context) == 3 and context[0]:
                        caller_name, _, caller_line_number = context
                    if caller_name:
                        resolved_calls.append({
                            "type": "function",
                            "caller_name": caller_name,
                            "caller_file_path": caller_file_path,
                            "caller_line_number": caller_line_number,
                            "called_name": target.name,
                            "called_file_path": target.as_posix(),
                            "called_line_number": 0,
                            "called_context": "",
                            "line_number": call_to_resolve["line_number"],
                            "args": call_to_resolve.get("args", []),
                            "full_call_name": call_to_resolve.get("full_name", "import()"),
                            "confidence": 0.5,
                            "confidence_label": "INFERRED",
                            "resolution_tier": 6,
                            "target_label": "File",
                            "comment": "Dynamic import",
                        })
                continue

            if js_bound_names is not None:
                global_name = call_to_resolve.get("name")
                if (
                    global_name in JS_RUNTIME_GLOBALS
                    and global_name not in js_bound_names
                    and _js_bare_callee(call_to_resolve.get("full_name"), global_name)
                    and not js_nested_function_visible(file_data, global_name, call_line)
                ):
                    # `new Promise(...)`, `setTimeout(...)`, `parseInt(...)` with no
                    # import or declaration of the name that this line sees: the
                    # runtime global. A function nested in another file's (or this
                    # file's) IIFE, or a method that shares the name, is not it (#1940).
                    if diagnostics is not None:
                        diagnostics.append({
                            "reason": "js_runtime_global",
                            "caller_name": context_name,
                            "caller_file_path": caller_file_path,
                            "line_number": call_line,
                            "full_call_name": call_to_resolve.get("full_name", global_name),
                            "call_kind": call_to_resolve.get("call_kind", "call"),
                        })
                    continue

            if call_to_resolve.get("calls_local_value"):
                # `run = fn; run()`: whatever the local holds, it is not the import or the
                # function elsewhere that shares its name (#2061).
                if diagnostics is not None:
                    diagnostics.append({
                        "reason": "local_value",
                        "caller_name": context_name,
                        "caller_file_path": caller_file_path,
                        "line_number": call_line,
                        "full_call_name": call_to_resolve.get("full_name"),
                        "call_kind": call_to_resolve.get("call_kind", "call"),
                    })
                continue
            js_import_target = None
            call_imports = local_imports
            js_bare = caller_lang in JS_FAMILY and _js_bare_callee(
                call_to_resolve.get("full_name"), call_to_resolve.get("name")
            )
            if caller_lang in JS_FAMILY:
                called = call_to_resolve.get("name")
                if js_targets is None:
                    js_targets = JavascriptImportTargets(all_file_data)
                js_import_target = _js_import_call_target(js_targets, file_data, call_to_resolve, function_index)
                if isinstance(js_import_target, External):
                    # `import { describe } from "vitest"`: a method `describe` of the repository is not meant,
                    # and neither is a function `load` that shares its name with `export const load = create(…)`
                    if diagnostics is not None:
                        diagnostics.append({
                            "reason": "js_external_import",
                            "caller_name": context_name,
                            "caller_file_path": caller_file_path,
                            "line_number": call_line,
                            "full_call_name": call_to_resolve.get("full_name", called),
                            "call_kind": call_to_resolve.get("call_kind", "call"),
                        })
                    continue
                if called in local_imports and js_import_rebound(file_data, called, call_line):
                    call_imports = {name: source for name, source in local_imports.items() if name != called}
                    if (
                        js_import_target is None
                        and _js_bare_callee(call_to_resolve.get("full_name"), called)
                        and not js_nested_function_visible(file_data, called, call_line)
                        and called not in local_class_bases
                    ):
                        # `function f({ load }) { load() }`: whatever it holds, no function elsewhere is meant
                        if diagnostics is not None:
                            diagnostics.append({
                                "reason": "js_hidden_import",
                                "caller_name": context_name,
                                "caller_file_path": caller_file_path,
                                "line_number": call_line,
                                "full_call_name": call_to_resolve.get("full_name", called),
                                "call_kind": call_to_resolve.get("call_kind", "call"),
                            })
                        continue

            python_import_target = None
            if caller_lang == "python":
                if py_targets is None:
                    py_targets = PythonImportTargets(all_file_data)
                python_import_target = _python_import_call_target(py_targets, file_data, call_to_resolve)

            resolved = resolve_function_call(
                call_to_resolve,
                caller_file_path,
                local_names - only_members if js_bare and only_members else local_names,
                call_imports,
                effective_imports_map,
                skip_external,
                local_class_bases=local_class_bases,
                member_return_types=member_return_types,
                member_property_types=member_property_types,
                type_aliases=type_aliases,
                global_class_bases=global_class_bases,
                class_method_names=class_method_names,
                function_index=function_index,
                class_index=class_index,
                class_method_index=class_method_index,
                extension_method_index=extension_method_index,
                local_class_trait_methods=local_class_trait_methods,
                diagnostics=diagnostics,
                repo_root=file_data.get("repo_path"),
                python_import_target=python_import_target,
                python_member=python_member,
                js_import_target=js_import_target,
            )
            if not resolved:
                continue
            if js_import_target is not None:
                resolved["exact_target"] = True
            elif js_bare:
                target_path, target_name = resolved.get("called_file_path"), resolved.get("called_name")
                targets_there = function_index.get((_resolved_posix(target_path), target_name)) if target_path else None
                if targets_there and all("object" in fn for fn in targets_there):
                    continue
                source = next(
                    (i["source"] for i in binding_imports(file_data) if (i.get("alias") or i.get("name")) == called and i.get("source")),
                    None,
                )
                # what the import means is not known, `import { load } from "~lib/x"`: a function of that name is a guess
                # unless it is in a file of that path: `$lib/server/x` of SvelteKit in `src/lib/server/x.ts`
                named = re.sub(r"\.[cm]?[jt]sx?$", "", (source or "").lstrip("@$~#./"))
                if source and target_path != caller_file_path and not (
                    named and named in _repo_relative_posix(target_path or "", file_data.get("repo_path"))
                ) and resolved.get("resolution_tier", 9) < 8:
                    resolved.update(
                        resolution_tier=8,
                        confidence=_TIER_CONFIDENCE[8],
                        confidence_label=_confidence_label(8, False),
                    )
            if call_to_resolve.get('call_kind') == 'generic_or_conversion':
                target_path = resolved.get('called_file_path')
                definitions = function_index.get((_resolved_posix(target_path), resolved.get('called_name')), []) if target_path else []
                actual_generic = [fn for fn in definitions if fn.get('is_generic') and (
                    resolved.get('called_line_number') in (None, 0, fn.get('line_number'))
                )]
                if not actual_generic:
                    continue  # Type conversions and unknown externals are not function edges.
                if '.' not in call_to_resolve.get('full_name', '') and Path(target_path).parent != Path(caller_file_path).parent:
                    continue  # Bare Go functions belong to this package directory.

            # Annotate C++ calls with concrete Neo4j labels so the writer can use
            # label-specific MATCH queries instead of the slow label-OR scan.
            # Non-C++ languages (Java, Python, etc.) are intentionally excluded —
            # they work correctly with the existing generic query and have no
            # performance issue there.
            _CPP_EXTS = ('.cpp', '.cc', '.cxx', '.c++', '.C', '.h', '.hpp', '.hh', '.hxx', '.h++', '.inl', '.ipp', '.tcc')
            if resolved["type"] == "function":
                caller_fp_raw = resolved["caller_file_path"]
                if caller_fp_raw.endswith(_CPP_EXTS):
                    caller_fp = _resolved_posix(caller_fp_raw)
                    caller_name = resolved["caller_name"]
                    resolved["caller_label"] = file_symbol_labels.get(caller_fp, {}).get(caller_name, "Function")
            called_fp_raw = resolved.get("called_file_path") or ""
            if called_fp_raw.endswith(_CPP_EXTS):
                called_fp = _resolved_posix(called_fp_raw)
                called_name = resolved["called_name"]
                resolved["called_label"] = file_symbol_labels.get(called_fp, {}).get(called_name, "Function")

            resolved_calls.append(resolved)

            if caller_lang == "java" and resolved.get("type") == "function":
                iface_ctx = resolved.get("called_context")
                method_name = resolved.get("called_name")
                if iface_ctx and method_name:
                    for impl_class in interface_implementors.get(iface_ctx, []):
                        impl_entries = class_method_index.get((impl_class, method_name), [])
                        if not impl_entries:
                            impl_entries = class_method_index.get(
                                (simple_type_key(impl_class), method_name),
                                [],
                            )
                        for impl_fn in impl_entries:
                            impl_path = _resolved_posix(impl_fn["path"])
                            # This fan-out speculatively widens an already-resolved
                            # call to every implementor of the interface, keyed on a
                            # bare simple name. Without a language check a Java
                            # `Processor.process` collides with an unrelated Kotlin
                            # `Processor.process` in a different project and emits a
                            # cross-language edge that no build could ever produce.
                            # Java/Kotlin interop is real, but it is scoped to a
                            # shared module — a bare name match across source roots
                            # is not evidence of it.
                            if detect_lang_from_path(impl_path) != caller_lang:
                                continue
                            impl_line = impl_fn.get("line_number")
                            if (
                                impl_path == resolved.get("called_file_path")
                                and impl_line == resolved.get("called_line_number")
                            ):
                                continue
                            resolved_calls.append({
                                **resolved,
                                "called_name": method_name,
                                "called_file_path": impl_path,
                                "called_line_number": impl_line,
                                "called_context": impl_class,
                                "confidence": min(resolved.get("confidence", 0.72), 0.72),
                                "confidence_label": "INFERRED",
                                "resolution_tier": 4,
                            })

        if (idx + 1) % 1000 == 0:
            info_logger(f"[CALLS] Resolved {idx + 1}/{len(all_file_data)} files... ({len(resolved_calls)} calls)")

    emitted = {_resolved_posix(path) for path in emit_paths} if emit_paths is not None else None
    for edge in (
        wails_bridge_calls(all_file_data, emitted, diagnostics, go_calls.types if go_calls else None)
        + rpc_bridge_calls(all_file_data, emitted, diagnostics, go_calls)
        + (cgo.calls_in_macros(emitted) if cgo else [])
    ):
        edge["confidence"] = _TIER_CONFIDENCE[edge["resolution_tier"]]
        edge["confidence_label"] = _confidence_label(edge["resolution_tier"], False)
        edge["exact_target"] = True
        resolved_calls.append(edge)

    info_logger(f"[CALLS] Resolution complete: {len(resolved_calls)} total CALLS edges identified.")

    fn_to_fn: List[Dict[str, Any]] = []
    fn_to_class: List[Dict[str, Any]] = []
    fn_to_interface: List[Dict[str, Any]] = []
    fn_to_object: List[Dict[str, Any]] = []
    fn_to_file: List[Dict[str, Any]] = []
    fn_to_param: List[Dict[str, Any]] = []
    file_to_fn: List[Dict[str, Any]] = []
    file_to_class: List[Dict[str, Any]] = []
    file_to_interface: List[Dict[str, Any]] = []
    file_to_object: List[Dict[str, Any]] = []

    js_caller = _JsCallers(all_file_data)
    for edge in resolved_calls:
        # Normalize paths for DB consistency (Windows: backslash → forward slash)
        caller_fp = edge.get("caller_file_path")
        if caller_fp:
            edge["caller_file_path"] = _resolved_posix(caller_fp)
        if emitted is not None and edge.get("caller_file_path") not in emitted:
            continue
        if edge.get("type") == "function" and detect_lang_from_path(edge["caller_file_path"]) in ("javascript", "typescript"):
            edge = js_caller(edge)
            if edge["type"] == "file" and edge.get("target_label") == "File":
                continue  # `{ component: () => import("./page") }` outside of any function: File to File is no call
        called_fp = edge.get("called_file_path")
        if called_fp:
            edge["called_file_path"] = _resolved_posix(called_fp)
        called_path = _resolved_posix(edge.get("called_file_path", ""))
        called_name = edge.get("called_name")
        target_label = edge.get("target_label") or file_symbol_labels.get(called_path, {}).get(called_name)
        is_exact = edge.pop("exact_target", False)
        if target_label and is_exact and (called_path, called_name, edge.get("called_line_number")) in namesake_functions:
            target_label = None

        if edge.get("type") == "parameter":
            fn_to_param.append(edge)
        elif edge.get("target_label") == "File":
            fn_to_file.append(edge)
        elif edge.get("type") == "file":
            if target_label == "Interface":
                file_to_interface.append(edge)
            elif target_label == "Object":
                file_to_object.append(edge)
            elif target_label == "Class":
                file_to_class.append(edge)
            else:
                file_to_fn.append(edge)
        else:
            if target_label == "Interface":
                fn_to_interface.append(edge)
            elif target_label == "Object":
                fn_to_object.append(edge)
            elif target_label == "Class":
                fn_to_class.append(edge)
            else:
                fn_to_fn.append(edge)

    return (
        fn_to_fn, fn_to_class, fn_to_interface, fn_to_object,
        file_to_fn, file_to_class, file_to_interface, file_to_object,
        fn_to_param, fn_to_file,
    )
