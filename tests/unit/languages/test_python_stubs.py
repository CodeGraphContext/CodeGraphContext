"""Python stub declarations have identities, but no executable call sites."""

from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


def test_stub_declarations_and_aliases(tmp_path):
    path = tmp_path / "sample.pyi"
    path.write_text(
        """from typing import TypeAlias, overload
UserId: TypeAlias = int
Pair = tuple[int, str]
type Box[T] = list[T]
Either = int | str
answer = 42
fun = lambda: work()
class Service:
    @overload
    def get(self, key: str) -> str: ...
    @overload
    def get(self, key: int) -> int: ...
def run(value: int = factory()) -> None: ...
""", encoding="utf-8",
    )
    data = TreeSitterParser("python").parse(path, index_source=True)
    assert [c["name"] for c in data["classes"]] == ["Service"]
    assert [(f["name"], f["line_number"]) for f in data["functions"]] == [
        ("get", 10), ("get", 12), ("run", 13),
    ]
    assert data["functions"][0]["class_context"] == "Service"
    assert data["functions"][0]["args"] == ["self", "key"]
    assert "-> str" in data["functions"][0]["source"]
    assert {v["name"]: v["value"] for v in data["variables"]} == {
        "UserId": "int", "Pair": "tuple[int, str]", "Box": "list[T]", "Either": "int | str",
    }
    assert data["function_calls"] == []
    assert data["imports"]
