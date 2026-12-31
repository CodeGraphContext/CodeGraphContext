"""Which syntax adds a branch: logical operators but not arithmetic, and JS/TS, Dart, Perl and Ruby control flow."""

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser

JS = """
function area(w, h) { return w * h + 2 * (w + h); }
function both(a, b) { return a && b; }
function fallback(a) { return a ?? 1; }
function loop(n) {
  for (let i = 0; i < n; i++) {
    if (i > 2 || n < 1) { return i; }
  }
}
"""

C = """
int area(int w, int h) { return w * h + 2 * (w + h); }
int both(int a, int b) { return a && b; }
void loop(int n) {
  for (int i = 0; i < n; i++) {
    if (i > 2 || n < 1) { return; }
  }
}
"""

GO = """package m

func label(n string) string { return "a && b" + n + "c || d" }
func same(a, b, c bool) bool { return (a && b) == c }
func both(a, b bool) bool { return a && b }
"""


@pytest.mark.parametrize(
    ("language", "filename", "code", "expected"),
    [
        ("javascript", "m.js", JS, {"area": 1, "both": 2, "fallback": 2, "loop": 4}),
        ("typescript", "m.ts", JS, {"area": 1, "both": 2, "fallback": 2, "loop": 4}),
        ("tsx", "m.tsx", JS, {"area": 1, "both": 2, "fallback": 2, "loop": 4}),
        ("c", "m.c", C, {"area": 1, "both": 2, "loop": 4}),
        ("go", "m.go", GO, {"label": 1, "same": 2, "both": 2}),
    ],
)
def test_only_logical_operators_add_complexity(tmp_path, language, filename, code, expected):
    path = tmp_path / filename
    path.write_text(code, encoding="utf-8")

    functions = TreeSitterParser(language).parse(path)["functions"]

    assert {f["name"]: f["cyclomatic_complexity"] for f in functions} == expected


BRANCHES = """
function pick(a) { return a ? 1 : 2; }
function kind(n) {
  switch (n) {
    case 1: return "one";
    case 2: return "two";
    default: return "many";
  }
}
function each(items) { for (const item of items) { item(); } }
function keys(obj) { for (const key in obj) { key(); } }
"""


@pytest.mark.parametrize(
    ("language", "filename"), [("javascript", "m.js"), ("typescript", "m.ts"), ("tsx", "m.tsx")]
)
def test_js_ternaries_cases_and_for_in_loops_add_complexity(tmp_path, language, filename):
    path = tmp_path / filename
    path.write_text(BRANCHES, encoding="utf-8")

    functions = TreeSitterParser(language).parse(path)["functions"]

    # A switch counts once and once more per case, as in C.
    assert {f["name"]: f["cyclomatic_complexity"] for f in functions} == {
        "pick": 2, "kind": 4, "each": 2, "keys": 2,
    }


DART = """
int area(int w, int h) { return w * h + 2 * (w + h); }
bool both(bool a, bool b) { return a && b; }
bool either(bool a, bool b) => a || b;
int fallback(int? a) { return a ?? 1; }
String kind(int n) {
  switch (n) {
    case 1: return "one";
    case 2: return "two";
    default: return "many";
  }
}
String sign(int n) => switch (n) { > 0 => "+", < 0 => "-" };
"""

PERL = """
sub area { my ($w, $h) = @_; return $w * $h + 2 * ($w + $h); }
sub chain { my $n = shift; if ($n > 1) { return 1; } elsif ($n > 0) { return 2; } else { return 3; } }
sub guard { my $n = shift; unless ($n) { return 1; } return 2; }
sub early { my $n = shift; return 1 if $n; return 2; }
sub loops { my @x = @_; foreach my $i (@x) { p($i); } for (my $i = 0; $i < 3; $i++) { p($i); } }
sub count { my $n = shift; while ($n) { $n--; } until ($n) { $n++; } }
sub after { my @x = @_; p($_) for @x; $x[0]++ while $x[0]; }
sub logic { my ($a, $b) = @_; $a && $b; $a || $b; $a // $b; $a and $b; $a or $b; $a xor $b; }
sub inner { my ($a, $b) = @_; return 1 + ($a ? 2 : 3); }
"""


@pytest.mark.parametrize(
    ("language", "filename", "code", "expected"),
    [
        ("dart", "m.dart", DART, {"area": 1, "both": 2, "either": 2, "fallback": 2, "kind": 4, "sign": 4}),
        (
            "perl", "m.pl", PERL,
            {
                "area": 1, "chain": 3, "guard": 2, "early": 2, "loops": 3, "count": 3,
                "after": 3, "logic": 6, "inner": 2,
            },
        ),
    ],
)
def test_dart_and_perl_branches_add_complexity(tmp_path, language, filename, code, expected):
    path = tmp_path / filename
    path.write_text(code, encoding="utf-8")

    functions = TreeSitterParser(language).parse(path)["functions"]

    assert {f["name"]: f["cyclomatic_complexity"] for f in functions} == expected


RUBY = """
def area(w, h) = w * h + 2 * (w + h)
def chain(n)
  if n > 1 then 1 elsif n > 0 then 2 else 3 end
end
def guard(n)
  return 1 if n
  return 2 unless n
end
def negated(n)
  unless n then 1 end
end
def pick(n) = n ? 1 : 2
def loops(xs)
  while xs do step end
  until xs do step end
  for x in xs do step end
end
def after(n)
  n -= 1 while n
  n += 1 until n
end
def kind(n)
  case n
  when 1 then "one"
  when 2 then "two"
  else "many"
  end
end
def shape(n)
  case n
  in Integer then 1
  in String then 2
  end
end
def safe
  load
rescue IOError
  1
rescue KeyError
  2
ensure
  close
end
def inline = load rescue nil
def logic(a, b)
  a && b
  a || b
  a and b
  a or b
end
def self.build(n)
  n if n
end
"""


def test_ruby_branches_add_complexity(tmp_path):
    path = tmp_path / "m.rb"
    path.write_text(RUBY, encoding="utf-8")

    functions = TreeSitterParser("ruby").parse(path)["functions"]

    assert {f["name"]: f["cyclomatic_complexity"] for f in functions} == {
        "area": 1, "chain": 3, "guard": 3, "negated": 2, "pick": 2, "loops": 4, "after": 3,
        "kind": 4, "shape": 4, "safe": 3, "inline": 2, "logic": 5, "build": 2,
    }
