import pytest
from unittest.mock import MagicMock

from codegraphcontext.tools.languages.php import PhpTreeSitterParser
from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager


@pytest.fixture(scope="module")
def parser():
    manager = get_tree_sitter_manager()
    wrapper = MagicMock()
    wrapper.language_name = "php"
    wrapper.language = manager.get_language_safe("php")
    wrapper.parser = manager.create_parser("php")
    return PhpTreeSitterParser(wrapper)


class TestPhpImports:
    """PHP `use` handling.

    The imports query used to capture `use_declaration`, which is the *trait*
    use inside a class body — not a top-level import. That dropped every real
    import and labelled trait uses as imports instead.
    """

    def _imports(self, parser, tmp_path, code):
        f = tmp_path / "sample.php"
        f.write_text(code, encoding="utf-8")
        return parser.parse(str(f))["imports"]

    def test_plain_import(self, parser, tmp_path):
        imports = self._imports(parser, tmp_path, "<?php\nuse App\\Models\\User;\n")
        assert len(imports) == 1
        assert imports[0]["name"] == "User"
        assert imports[0]["full_import_name"] == "App\\Models\\User"
        assert imports[0]["alias"] is None

    def test_aliased_import(self, parser, tmp_path):
        imports = self._imports(
            parser, tmp_path, "<?php\nuse App\\Models\\Post as BlogPost;\n"
        )
        assert len(imports) == 1
        assert imports[0]["name"] == "BlogPost"
        assert imports[0]["alias"] == "BlogPost"
        assert imports[0]["full_import_name"] == "App\\Models\\Post"

    def test_group_import_expands_with_prefix(self, parser, tmp_path):
        """`use Foo\\Bar\\{A, B as C};` is two imports, both prefix-qualified."""
        imports = self._imports(parser, tmp_path, "<?php\nuse Foo\\Bar\\{A, B as C};\n")
        assert len(imports) == 2
        by_full = {i["full_import_name"]: i for i in imports}
        assert set(by_full) == {"Foo\\Bar\\A", "Foo\\Bar\\B"}
        assert by_full["Foo\\Bar\\A"]["alias"] is None
        assert by_full["Foo\\Bar\\B"]["alias"] == "C"

    def test_function_import(self, parser, tmp_path):
        imports = self._imports(parser, tmp_path, "<?php\nuse function Baz\\helper;\n")
        assert len(imports) == 1
        assert imports[0]["full_import_name"] == "Baz\\helper"
        assert imports[0]["name"] == "helper"

    def test_trait_use_is_not_an_import(self, parser, tmp_path):
        """A `use` inside a class body pulls in a trait; it is not an import."""
        code = (
            "<?php\n"
            "trait Greets { public function hi() { return 1; } }\n"
            "class Svc { use Greets; }\n"
        )
        f = tmp_path / "trait.php"
        f.write_text(code, encoding="utf-8")
        result = parser.parse(str(f))

        assert result["imports"] == []
        assert [c["name"] for c in result.get("classes", [])] == ["Svc"]
        assert [t["name"] for t in result.get("traits", [])] == ["Greets"]

    def test_imports_are_ordered_by_line(self, parser, tmp_path):
        code = (
            "<?php\n"
            "use App\\Models\\User;\n"
            "use App\\Models\\Post as BlogPost;\n"
            "use function Baz\\helper;\n"
        )
        imports = self._imports(parser, tmp_path, code)
        assert [i["line_number"] for i in imports] == [2, 3, 4]


def test_promoted_and_variadic_parameters(parser, tmp_path):
    code = (
        "<?php\n"
        "class Service {\n"
        "    public function __construct(private string $dsn) {}\n"
        "}\n"
        "function all(...$filters) {}\n"
    )
    f = tmp_path / "parameters.php"
    f.write_text(code, encoding="utf-8")

    functions = parser.parse(str(f))["functions"]

    assert {function["name"]: function["parameters"] for function in functions} == {
        "__construct": ["$dsn"],
        "all": ["$filters"],
    }


class TestPhpNullsafeCalls:
    """`$obj?->method()` is its own node type, `nullsafe_member_call_expression`."""

    def _calls(self, parser, tmp_path, code):
        f = tmp_path / "sample.php"
        f.write_text(code, encoding="utf-8")
        return parser.parse(str(f))["function_calls"]

    def test_nullsafe_call_is_recorded_like_a_plain_one(self, parser, tmp_path):
        code = "<?php\nfunction f(Node $n) {{ return $n{}run(1, $x); }}\n"
        plain = self._calls(parser, tmp_path, code.format("->"))
        nullsafe = self._calls(parser, tmp_path, code.format("?->"))
        assert [(c["name"], c["full_name"], c["args"]) for c in nullsafe] == [("run", "$n.run", ["1", "$x"])]
        assert nullsafe == plain

    def test_receiver_type_comes_from_a_nullable_parameter(self, parser, tmp_path):
        calls = self._calls(parser, tmp_path, "<?php\nfunction f(?Node $n) { return $n?->run(); }\n")
        assert [c["inferred_obj_type"] for c in calls] == ["Node"]

    def test_every_call_of_a_chain_is_recorded(self, parser, tmp_path):
        calls = self._calls(parser, tmp_path, "<?php\n$a?->first()->second()?->third();\n")
        assert sorted(c["name"] for c in calls) == ["first", "second", "third"]

    def test_dynamic_nullsafe_call(self, parser, tmp_path):
        calls = self._calls(parser, tmp_path, "<?php\n$a?->$method();\n")
        assert [(c["name"], c["call_kind"]) for c in calls] == [("method", "dynamic_member")]
