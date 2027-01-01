"""Conditional directives are removed from C, C++ and C# source without moving any code."""

import pytest

from codegraphcontext.tools.languages import c_scopes, csharp_scopes


@pytest.mark.parametrize("module", [c_scopes, csharp_scopes])
def test_offsets_do_not_change(module):
    source = b"#if A\nint a;\n#else\nint b;\n#endif\nint c; // #if\n"
    result = module.parseable(source)
    assert len(result) == len(source)
    assert [i for i, c in enumerate(result) if c == 10] == [i for i, c in enumerate(source) if c == 10]
    assert result.index(b"int c;") == source.index(b"int c;")


@pytest.mark.parametrize("module", [c_scopes, csharp_scopes])
def test_complete_branches_all_stay(module):
    result = module.parseable(b"#if A\nint a;\n#else\nint b;\n#endif\n")
    assert b"int a;" in result and b"int b;" in result and b"#" not in result


@pytest.mark.parametrize("module", [c_scopes, csharp_scopes])
def test_only_the_first_branch_stays_when_a_block_is_cut(module):
    result = module.parseable(b"void f() {\n#if A\nif (x) {\n#else\nif (y) {\n#endif\n}\n}\n")
    assert b"if (x) {" in result and b"(y)" not in result


@pytest.mark.parametrize("module", [c_scopes, csharp_scopes])
def test_an_unclosed_conditional_is_harmless(module):
    assert len(module.parseable(b"#if A\nint a;\n#else\n")) == 19
    assert len(module.parseable(b"#endif\n#else\nint a;\n")) == 20
