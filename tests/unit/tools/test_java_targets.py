"""Java resolution is based on declarations, scope and invocation conversions."""
from pathlib import Path

from codegraphcontext.tools.indexing.resolution.java_targets import JavaTargets
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


def parse(root, sources, repo=None):
    parser = TreeSitterParser("java")
    result = []
    for name, source in sources.items():
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        fd = parser.parse(path, False)
        fd['repo_path'] = str(repo or root)
        result.append(fd)
    return result


def targets(facts):
    return [r for group in build_function_call_groups(facts, {}) for r in group]


def test_static_and_wildcard_imports_and_no_external_namesake(tmp_path):
    facts = parse(tmp_path, {
        'a/Service.java':'package a; public class Service { public static void work() {} public static int VALUE; public static void take(int n) {} }',
        'b/Service.java':'package b; public class Service { public static void work() {} }',
        'use/Use.java':'''package use;
import a.*;
import static a.Service.work;
import static a.Service.VALUE;
class Use { void wildcard() { Service.work(); } void direct() { work(); } void field() { Service.take(VALUE); } }
''',
        'use/External.java':'''package use;
import external.Service;
class External { void noGuess() { Service.work(); } }
''',
    })
    rows = targets(facts)
    for caller in ('wildcard','direct'):
        assert [Path(r['called_file_path']).parent.name for r in rows if r['caller_name']==caller]==['a']
    assert not [r for r in rows if r['caller_name']=='noGuess']
    assert any(r['caller_name']=='field' and r['called_name']=='take' for r in rows)
    _, symbols = JavaTargets(facts).import_links()
    assert {(r['target_name'],r['target_label']) for r in symbols}=={('work','Function'),('VALUE','Variable')}


def test_package_collisions_do_not_cross_repositories(tmp_path):
    a = parse(tmp_path/'a', {'p/Types.java':'package p; class Service { void work() {} } class Use { Service service; void run() { service.work(); } }'})
    b = parse(tmp_path/'b', {'p/Types.java':'package p; class Service { void work() {} } class Use { Service service; void run() { service.work(); } }'})
    rows = targets(a+b)
    assert len(rows)==2
    assert all(Path(r['caller_file_path']).parent.parent==Path(r['called_file_path']).parent.parent for r in rows)


def test_boxing_widening_and_unknown_overloads(tmp_path):
    facts = parse(tmp_path, {'Test.java':'''package p;
class Test {
 void choose(long value) {}
 void choose(Integer value) {}
 void pick(String value) {}
 void pick(Integer value) {}
 void widened() { choose(1); }
 void boxed(Integer n) { choose(n); }
 void ambiguous(Object unknown) { pick(unknown); }
}
'''})
    rows = targets(facts)
    assert [r['called_line_number'] for r in rows if r['caller_name']=='widened']==[3]
    assert [r['called_line_number'] for r in rows if r['caller_name']=='boxed']==[4]
    assert not [r for r in rows if r['caller_name']=='ambiguous']


def test_generics_nested_types_and_multiline_external_chains(tmp_path):
    facts = parse(tmp_path, {'Test.java':'''package p;
import java.util.Collection;
class Base {}
class Pet extends Base {}
class Test {
 static class Nested {}
 static <T extends Base> T first(Collection<T> values, Class<T> type) { return null; }
 void accept(Pet pet) {}
 void generic(Collection<Pet> values) { accept(first(values, Pet.class)); }
 Nested create() { return new Nested(); }
 public String toString() { return new StringBuilder().append("hello")
     .toString(); }
}
'''})
    rows = targets(facts)
    assert any(r['caller_name']=='generic' and r['called_name']=='accept' for r in rows)
    assert any(r['caller_name']=='create' and r['called_name']=='Nested' for r in rows)
    assert not any(r['caller_name']=='toString' and r['called_name']=='toString' for r in rows)


def test_java_unresolved_calls_have_diagnostics(tmp_path):
    facts = parse(tmp_path, {'Test.java':'class Test { void work() { external.work(); } }'})
    diagnostics = []
    assert not any(build_function_call_groups(facts, {}, diagnostics=diagnostics))
    assert diagnostics and diagnostics[0]['reason']=='java_target_unresolved'


def test_interface_dispatch_preserves_signature_and_package_scope(tmp_path):
    facts = parse(tmp_path, {
        'p/Api.java':'package p; interface Api { void work(String value); }',
        'p/Impl.java':'package p; class Impl implements Api { public void work(String value) {} public void work(Integer value) {} }',
        'p/Use.java':'package p; class Use { void run(Api api) { api.work("x"); } }',
        'q/Api.java':'package q; interface Api { void work(String value); }',
        'q/Impl.java':'package q; class Impl implements Api { public void work(String value) {} }',
    })
    rows = [r for r in targets(facts) if r['caller_name']=='run']
    assert {(Path(r['called_file_path']).parent.name, r['called_context']) for r in rows}=={('p','Api'),('p','Impl')}
    assert len(rows)==2


def test_fixed_arity_precedes_varargs(tmp_path):
    facts = parse(tmp_path, {'Test.java':'''class Test {
 void take(int value) {}
 void take(int... values) {}
 void fixed() { take(1); }
 void multiple() { take(1,2); }
 void empty() { take(); }
}'''})
    rows = targets(facts)
    assert [r['called_line_number'] for r in rows if r['caller_name']=='fixed']==[2]
    assert [r['called_line_number'] for r in rows if r['caller_name']=='multiple']==[3]
    assert [r['called_line_number'] for r in rows if r['caller_name']=='empty']==[3]


def test_static_initializer_uses_file_source(tmp_path):
    facts = parse(tmp_path, {'Test.java':'class Test { static { work(); } static void work() {} }'})
    groups = build_function_call_groups(facts, {})
    assert not groups[0]
    assert len(groups[4])==1 and groups[4][0]['called_name']=='work'
