import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
from typing import Optional
import sys
import sysconfig

from ..utils.debug_log import debug_log


def _run_tool(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Run a package manager's command line tool and read its output as UTF-8.

    On Windows, npm and gem are batch files (npm.cmd, gem.cmd), which a bare
    name doesn't launch; shutil.which finds them through PATHEXT. The tools
    print UTF-8, not the locale's code page, so a path under a non-ASCII user
    name would otherwise come back garbled.
    """
    exe = shutil.which(args[0]) or args[0]
    return subprocess.run(
        [exe, *args[1:]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **kwargs,
    )


# ----------------------------
# SAFE STDLIB CHECK (REPLACES stdlibs module)
# ----------------------------

def _is_stdlib_module(module_name: str) -> bool:
    """Check if module is part of Python stdlib."""
    try:
        if module_name in sys.builtin_module_names:
            return True

        stdlib_path = sysconfig.get_paths().get("stdlib")
        if stdlib_path:
            module_path = importlib.util.find_spec(module_name)
            if module_path and module_path.origin:
                return str(module_path.origin).startswith(stdlib_path)
    except Exception:
        pass
    return False


# ----------------------------
# PYTHON
# ----------------------------

def _get_python_package_path(package_name: str) -> Optional[str]:
    try:
        debug_log(f"Getting local path for Python package: {package_name}")

        spec = importlib.util.find_spec(package_name)
        if spec is None:
            return None

        if spec.origin and spec.origin != "frozen":
            module_file = Path(spec.origin)

            if module_file.name == "__init__.py":
                return str(module_file.parent)

            if _is_stdlib_module(package_name):
                return str(module_file)

            # For a flat, single-file package (e.g. six.py, typing_extensions.py),
            # the parent is site-packages itself.  Returning it would cause
            # add_package_to_graph to index every installed dependency.
            # Return the file instead so only the package is indexed.
            parent = module_file.parent
            if parent.name in ("site-packages", "dist-packages"):
                return str(module_file)

            return str(parent)

        if spec.submodule_search_locations:
            locations = list(spec.submodule_search_locations)
            if locations:
                return str(Path(locations[0]))

        return None

    except Exception as e:
        debug_log(f"Error getting Python package path for {package_name}: {e}")
        return None


# ----------------------------
# NPM / JS
# ----------------------------

def _get_npm_package_path(package_name: str) -> Optional[str]:
    try:
        debug_log(f"Getting local path for npm package: {package_name}")

        local_path = Path("./node_modules") / package_name
        if local_path.exists():
            return str(local_path.resolve())

        result = _run_tool(["npm", "root", "-g"])
        if result.returncode == 0:
            global_root = result.stdout.strip()
            package_path = Path(global_root) / package_name
            if package_path.exists():
                return str(package_path.resolve())

        return None

    except Exception as e:
        debug_log(f"Error npm package path {package_name}: {e}")
        return None


def _get_typescript_package_path(package_name: str) -> Optional[str]:
    return _get_npm_package_path(package_name)


# ----------------------------
# JAVA
# ----------------------------

def _maven_version_key(version: str) -> tuple:
    """Order Maven version directory names numerically, so 1.10 sorts after 1.9.

    The leading dot-separated numbers compare as integers. Among equal
    numbers (ignoring trailing zeros, so 2.0 equals 2.0.0), a plain release
    sorts after one with a qualifier (2.0.0-RC1 < 2.0), and qualifiers
    compare as text.
    """
    match = re.match(r"(\d+(?:\.\d+)*)(.*)$", version)
    if not match:
        return ((), 0, version)
    numbers = [int(p) for p in match.group(1).split(".")]
    # Trailing zeros don't change a version: 2.0 and 2.0.0 are the same release.
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    numbers = tuple(numbers)
    qualifier = match.group(2)
    return (numbers, 0 if qualifier else 1, qualifier)


def _get_java_package_path(package_name: str) -> Optional[str]:
    try:
        debug_log(f"Getting local path for Java package: {package_name}")

        if ":" in package_name:
            group_id, artifact_id = package_name.split(":", 1)
            group_path = group_id.replace(".", "/")
        else:
            artifact_id = package_name
            group_path = None
            group_id = None

        maven_repo = Path.home() / ".m2" / "repository"

        if maven_repo.exists():
            if group_path:
                package_path = maven_repo / group_path / artifact_id
                if package_path.exists():
                    # sorted: max() returns the first maximal element, so ties
                    # (1.0 vs 1.0.0 share a version key) must not fall through
                    # to filesystem order.
                    versions = [d for d in sorted(package_path.iterdir()) if d.is_dir()]
                    if versions:
                        latest = max(versions, key=lambda d: _maven_version_key(d.name))
                        return str(latest.resolve())

            # sorted: first match wins, and rglob order is filesystem order
            for jar in sorted(maven_repo.rglob(f"*{artifact_id}*.jar")):
                return str(jar.parent.resolve())

        return None

    except Exception as e:
        debug_log(f"Error Java package path {package_name}: {e}")
        return None


# ----------------------------
# C / C++
# ----------------------------

def _get_c_package_path(package_name: str) -> Optional[str]:
    try:
        debug_log(f"Getting local path for C package: {package_name}")

        try:
            result = _run_tool(
                ["pkg-config", "--variable=includedir", package_name], timeout=5
            )
            if result.returncode == 0:
                path = Path(result.stdout.strip())
                if path.exists():
                    return str(path.resolve())
        except Exception:
            pass

        for base in ["/usr/include", "/usr/local/include"]:
            p = Path(base) / package_name
            if p.exists():
                return str(p.resolve())

        return None

    except Exception as e:
        debug_log(f"Error C package path {package_name}: {e}")
        return None


def _get_cpp_package_path(package_name: str) -> Optional[str]:
    return _get_c_package_path(package_name)


# ----------------------------
# GO
# ----------------------------

def _get_go_package_path(package_name: str) -> Optional[str]:
    try:
        debug_log(f"Getting Go package: {package_name}")

        result = _run_tool(["go", "list", "-f", "{{.Dir}}", package_name])

        if result.returncode == 0:
            p = Path(result.stdout.strip())
            if p.exists():
                return str(p.resolve())

        return None

    except Exception as e:
        debug_log(f"Error Go package {package_name}: {e}")
        return None


# ----------------------------
# RUBY
# ----------------------------

def _get_ruby_package_path(package_name: str) -> Optional[str]:
    try:
        result = _run_tool(["gem", "which", package_name])

        if result.returncode == 0:
            p = Path(result.stdout.strip())
            if p.exists():
                return str(p.parent.resolve())

        return None

    except Exception:
        return None


# ----------------------------
# PHP
# ----------------------------

def _get_php_package_path(package_name: str) -> Optional[str]:
    vendor = Path("./vendor") / package_name
    if vendor.exists():
        return str(vendor.resolve())
    return None


# ----------------------------
# DART
# ----------------------------

def _get_dart_package_path(package_name: str) -> Optional[str]:
    try:
        pub_cache = Path.home() / ".pub-cache"
        path = pub_cache / "hosted" / "pub.dev" / package_name
        if path.exists():
            return str(path.resolve())
        return None
    except Exception:
        return None


# ----------------------------
# DISPATCHER
# ----------------------------

def get_local_package_path(package_name: str, language: str) -> Optional[str]:
    finders = {
        "python": _get_python_package_path,
        "javascript": _get_npm_package_path,
        "typescript": _get_typescript_package_path,
        "java": _get_java_package_path,
        "c": _get_c_package_path,
        "cpp": _get_cpp_package_path,
        "go": _get_go_package_path,
        "ruby": _get_ruby_package_path,
        "php": _get_php_package_path,
        "dart": _get_dart_package_path,
    }

    finder = finders.get(language)
    if finder:
        return finder(package_name)

    return None