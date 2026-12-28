#!/usr/bin/env python3
"""Check maintained documentation links and examples after a MkDocs build.

Requires mkdocs-material and jsonschema, but does not import the CGC runtime or
open a database. External availability is audited separately, not asserted by
this offline check. Historical reports and community translations are outside
the current-command contract; links to their files must still resolve.
"""
from __future__ import annotations

import ast
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import runpy
from urllib.parse import unquote, urlsplit

from jsonschema import Draft7Validator
import markdown

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs/site"


class References(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.links = []
        self.ids = set()
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        key = "href" if tag == "a" else "src" if tag in {"img", "script"} else None
        if key and attrs.get(key):
            self.links.append(attrs[key])


def literal_assignment(path, name, *, attribute=False):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if ((not attribute and isinstance(target, ast.Name) and target.id == name)
                    or (attribute and isinstance(target, ast.Attribute) and target.attr == name)):
                return ast.literal_eval(node.value)
    raise ValueError(f"Assignment {name} not found in {path}")


def check():
    if not (SITE / "index.html").is_file():
        raise SystemExit("Build docs first: mkdocs build --strict --clean -f docs/mkdocs.yml")
    errors = []
    parsed = {}

    def read(path):
        path = path.resolve()
        if path not in parsed:
            content = path.read_text(encoding="utf-8")
            if path.suffix == ".md":
                content = markdown.markdown(content, extensions=["fenced_code", "tables", "toc", "attr_list"])
            parsed[path] = References(content)
        return parsed[path]

    def resolve(source, link):
        parts = urlsplit(link)
        if parts.scheme in {"http", "https"}:
            if parts.netloc.lower() == "codegraphcontext.github.io":
                return SITE / unquote(parts.path.lstrip("/")), parts.fragment
            prefix = "/CodeGraphContext/CodeGraphContext/"
            if parts.netloc.lower() == "github.com" and parts.path.startswith(prefix + "blob/main/"):
                return ROOT / unquote(parts.path[len(prefix + "blob/main/"):]), parts.fragment
            return None, ""
        if parts.scheme or link.startswith("//"):
            return None, ""
        if parts.path.startswith("/"):
            return SITE / unquote(parts.path.lstrip("/")), parts.fragment
        return (source.parent / unquote(parts.path)) if parts.path else source, parts.fragment

    sources = [ROOT / "README.md", ROOT / ".github/CONTRIBUTING.md", ROOT / "website/README.md"]
    sources += [ROOT / "docs" / name for name in (
        "DOCKER.md", "INTEGRATION_GUIDE.md", "TROUBLESHOOTING.md", "UPDATING_DOCS.md",
        "CLI_COMPLETE_REFERENCE.md", "QUICK_REFERENCE.md", "BUNDLES.md", "MCP_TOOLS.md", "TESTING.md",
    )]
    sources += sorted(SITE.rglob("*.html"))
    sources += sorted((ROOT / "docs/translations").glob("README*.md"))
    link_count = 0

    def validate_link(source, link):
        nonlocal link_count
        link_count += 1
        target, fragment = resolve(source, link)
        if target is None:
            return
        if target.is_dir():
            # Repository directory links are valid; built-site routes need an index.
            if SITE in target.resolve().parents or target.resolve() == SITE:
                target /= "index.html"
            else:
                return
        # GitHub translation headings use Unicode slugs, unlike Python-Markdown.
        # Check their file targets without guessing the rendered heading IDs.
        if target.parent == ROOT / "docs/translations":
            fragment = ""
        if not target.exists():
            errors.append(f"{source.relative_to(ROOT)}: missing target {link}")
        elif fragment and target.suffix in {".md", ".html"}:
            if unquote(fragment) not in read(target).ids:
                errors.append(f"{source.relative_to(ROOT)}: missing anchor {link}")

    for source in sources:
        for link in read(source).links:
            validate_link(source, link)

    # Static website references to our docs and repository files must resolve too.
    for source in (ROOT / "website/src").rglob("*.tsx"):
        for link in re.findall(r'["\'](https?://[^"\'\s<>`{}]+)["\']', source.read_text(encoding="utf-8")):
            validate_link(source, link)

    tools = runpy.run_path(str(ROOT / "src/codegraphcontext/tool_definitions.py"))["TOOLS"]
    examples = json.loads((ROOT / "website/src/data/mcp-examples.json").read_text(encoding="utf-8"))
    example_count = 0
    for entries in examples.values():
        for entry in entries:
            example_count += 1
            if entry["tool"] not in tools:
                errors.append(f"Cookbook {entry['id']}: unknown tool {entry['tool']}")
                continue
            schema = tools[entry["tool"]]["inputSchema"]
            for error in Draft7Validator(schema).iter_errors(entry["args"]):
                errors.append(f"Cookbook {entry['id']}: {error.message}")
            unknown = set(entry["args"]) - set(schema.get("properties", {}))
            if unknown:
                errors.append(f"Cookbook {entry['id']}: unknown arguments {sorted(unknown)}")

    registry = literal_assignment(ROOT / "src/codegraphcontext/tools/graph_builder.py", "parsers", attribute=True)
    language_doc = (ROOT / "docs/docs/contributing_languages.md").read_text(encoding="utf-8")
    table = language_doc.split("<!-- language-registry:start -->")[1].split("<!-- language-registry:end -->")[0]
    documented = {}
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for line in table.splitlines():
        match = re.match(r"\| `([^`]+)` \| ([^|]+) \| (.+) \|", line)
        if match:
            key, label, extensions = match.groups()
            documented.update({ext: key for ext in re.findall(r"`([^`]+)`", extensions)})
            if label.strip() not in readme:
                errors.append(f"README: missing language {label.strip()}")
    if documented != registry:
        errors.append("Language documentation differs from GraphBuilder.parsers; update the language table and README")

    config_source = ROOT / "src/codegraphcontext/cli/config_manager.py"
    backends = literal_assignment(config_source, "CONFIG_VALIDATORS")["DEFAULT_DATABASE"]
    for path in ("README.md", "docs/docs/concepts/backends.md", "docs/docs/reference/cli.md"):
        backend_doc = (ROOT / path).read_text(encoding="utf-8")
        for backend in backends:
            if f"`{backend}`" not in backend_doc:
                errors.append(f"Backend {backend} missing from {path}")

    if errors:
        raise SystemExit("Documentation checks failed:\n" + "\n".join(sorted(set(errors))))
    print(f"Documentation checks passed: {len(sources)} documents, {link_count} references, "
          f"{example_count} schema-valid cookbook examples, {len(set(registry.values()))} parser keys, "
          f"{len(backends)} backends.")


if __name__ == "__main__":
    check()
