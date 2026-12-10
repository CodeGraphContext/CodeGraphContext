"""Member calls need receiver/module evidence, not a global method namesake."""

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


def test_member_names_do_not_bind_to_free_functions_or_unrelated_classes(tmp_path):
    sources = {
        "api.py": "def get(): pass\ndef values(): pass\n",
        "other.py": "class Jar:\n    def values(self): pass\n",
        "client.py": (
            "from api import get, values\n"
            "class Client:\n"
            "    def get(self): pass\n"
            "    def run(self, data):\n"
            "        self.cache = {}\n"
            "        self.cache.get('x')\n"
            "        self.proxy.values()\n"
            "        data.get('x')\n"
            "        self.get()\n"
            "        get()\n"
        ),
        "use_module.py": "import api as a\ndef run():\n    return a.get()\n",
        "typed.py": "class Cache:\n    def get(self): pass\ndef run():\n    c = Cache()\n    c.get()\n    Cache.get(c)\n",
    }
    parser = TreeSitterParser("python")
    data, imports = [], {}
    for name, source in sources.items():
        path = tmp_path / name
        path.write_text(source)
        fd = parser.parse(path)
        fd["repo_path"] = str(tmp_path)
        data.append(fd)
        for symbol in fd["functions"] + fd["classes"]:
            imports.setdefault(symbol["name"], []).append(str(path))
    diagnostics = []
    groups = build_function_call_groups(data, imports, diagnostics=diagnostics)
    edges = [e for g in groups for e in g]
    calls = {e["full_call_name"]: e for e in edges if e["caller_file_path"] == str(tmp_path / "client.py")}
    assert "self.cache.get" not in calls
    assert "self.proxy.values" not in calls
    assert "data.get" not in calls
    assert calls["self.get"]["called_file_path"] == str(tmp_path / "client.py")
    assert calls["get"]["called_file_path"] == str(tmp_path / "api.py")
    assert any(e["full_call_name"] == "a.get" and e["called_file_path"] == str(tmp_path / "api.py") for e in edges)
    assert any(e["full_call_name"] == "c.get" and e["called_file_path"] == str(tmp_path / "typed.py") for e in edges)
    assert any(e["full_call_name"] == "Cache.get" and e["called_file_path"] == str(tmp_path / "typed.py") for e in edges)
    assert any(d["reason"] == "python_receiver_unresolved" for d in diagnostics)
