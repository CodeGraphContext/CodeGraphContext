import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = r"""
import sys, os
from codegraphcontext.core import get_database_manager
from codegraphcontext.tools.bounded_calls import CallTraversal
m = get_database_manager(db_path=sys.argv[1])
try:
    with m.get_driver().session() as s:
        for name in ['top', 'target', 'island'] + [f'mid{i}' for i in range(30)]:
            s.run('CREATE (:Function {uid:$name, name:$name, path:$path, line_number:1})', name=name, path='/repo/'+name)
        for i in range(30):
            s.run('MATCH (a:Function {name:$a}), (b:Function {name:$b}) CREATE (a)-[:CALLS {line_number:2}]->(b)', a='top', b=f'mid{i}')
            s.run('MATCH (a:Function {name:$a}), (b:Function {name:$b}) CREATE (a)-[:CALLS {line_number:3}]->(b)', a=f'mid{i}', b='target')
        f = CallTraversal(s, '/repo/', 1000)
        rows = f.transitive('top', None, False, 5)
        assert len(rows) == 60, len(rows)
        assert not rows.metadata['truncated']
        assert rows.metadata['depth_completed'] == 5
        rev = CallTraversal(s, '/repo/', 1000).transitive('target', None, True, 5)
        assert len(rev) == 60
        small = CallTraversal(s, '/repo/', 12).transitive('top', None, False, 5)
        assert len(small) == 12 and small.metadata['truncated']
        assert small.metadata['depth_completed'] == 0
        chains = CallTraversal(s, '/repo/', 1000).chains('top','target',5,None,None,100)
        assert len(chains) == 30 and not chains.metadata['search_truncated']
        missing = CallTraversal(s, '/repo/', 1000).chains('top','island',5,None,None,100)
        assert not missing and not missing.metadata['search_truncated']
        # Dense layered graphs have exponentially many paths but few edges.
        layers = [[f'l{level}_{i}' for i in range(8)] for level in range(4)]
        for layer in layers:
            for name in layer:
                s.run('CREATE (:Function {uid:$name,name:$name,path:$path,line_number:1})', name=name, path='/dense/'+name)
        s.run("CREATE (:Function {uid:'dense_start',name:'dense_start',path:'/dense/start',line_number:1})")
        s.run("CREATE (:Function {uid:'dense_end',name:'dense_end',path:'/dense/end',line_number:1})")
        pairs = [('dense_start', n) for n in layers[0]]
        pairs += [(a,b) for left,right in zip(layers,layers[1:]) for a in left for b in right]
        pairs += [(n,'dense_end') for n in layers[-1]]
        for a,b in pairs:
            s.run('MATCH (a:Function {name:$a}),(b:Function {name:$b}) CREATE (a)-[:CALLS {line_number:2}]->(b)', a=a,b=b)
        from codegraphcontext.tools.code_finder import CodeFinder
        public = CodeFinder(m)
        dense = public.find_all_callees('dense_start', repo_path='/dense', depth=5)
        assert len(dense) == 208, len(dense)
        assert not dense.metadata['truncated']
        envelope = public.analyze_code_relationships('find_all_callees','dense_start',repo_path='/dense',depth=5)
        assert len(envelope['results']) == 208
        assert envelope['truncated'] is False and envelope['depth_completed'] == 5
        bounded_chains = CallTraversal(s, '/dense/', 20).chains('dense_start','dense_end',5,None,None,100)
        assert bounded_chains.metadata['search_truncated']

        assert public.find_function_call_chain('dense_start','island',5) == []
        # A file may be an intermediate hop, and cycles cannot expand forever.
        s.run("CREATE (:File {name:'module',path:'/repo/module'})")
        s.run("MATCH (a:Function {name:'top'}),(f:File {path:'/repo/module'}),(b:Function {name:'target'}) CREATE (a)-[:CALLS {line_number:4}]->(f) CREATE (f)-[:CALLS {line_number:5}]->(b)")
        s.run("MATCH (a:Function {name:'target'}),(b:Function {name:'top'}) CREATE (a)-[:HEURISTIC_CALLS {line_number:6}]->(b)")
        with_file = CallTraversal(s, '/repo/', 1000).chains('top','target',3,None,None,100)
        assert any([n['name'] for n in row['function_chain']] == ['top','module','target'] for row in with_file)
        cyclic = CallTraversal(s, '/repo/', 1000).transitive('top', None, False, 10)
        assert len(cyclic) == 63 and not cyclic.metadata['truncated']
        # Preserve hops through non-Function CALLS endpoints (review regression).
        for label in ['Object', 'Trait']:
            name = label.lower() + '_hop'
            s.run(f'CREATE (:`{label}` {{uid:$name,name:$name,path:$path,line_number:1}})', name=name,path='/repo/'+name)
            s.run(f'MATCH (a:Function {{name:"top"}}),(h:`{label}` {{name:$name}}),(b:Function {{name:"target"}}) CREATE (a)-[:CALLS {{line_number:8}}]->(h) CREATE (h)-[:CALLS {{line_number:9}}]->(b)',name=name)
        all_hops = public.find_all_callees('top',repo_path='/repo',depth=3)
        assert {'object_hop','trait_hop'} <= {row['callee_name'] for row in all_hops}
        incoming = public.find_all_callers('target',repo_path='/repo',depth=3)
        assert {'object_hop','trait_hop'} <= {row['caller_name'] for row in incoming}
        chains_with_hops = public.find_function_call_chain('top','target',2)
        assert {'object_hop','trait_hop'} <= {row['function_chain'][1]['name'] for row in chains_with_hops}
        # Parallel call sites must remain distinguishable through every driver.
        for name in ['parallel_top', 'parallel_mid', 'parallel_end']:
            s.run('CREATE (:Function {uid:$name, name:$name, path:$path, line_number:1})', name=name, path='/parallel/'+name)
        for caller, callee, line, arg in [
            ('parallel_top', 'parallel_mid', 10, 'first'),
            ('parallel_top', 'parallel_mid', 20, 'second'),
            ('parallel_mid', 'parallel_end', 30, 'last'),
        ]:
            s.run('MATCH (a:Function {name:$caller}), (b:Function {name:$callee}) CREATE (a)-[:CALLS {line_number:$line, args:$args, args_key:$arg, full_call_name:$callee}]->(b)',
                  caller=caller, callee=callee, line=line, args=[arg], arg=arg)
        parallel = public.find_all_callees('parallel_top', depth=2)
        assert sorted(row['line'] for row in parallel) == [10, 20, 30]
        reverse_parallel = public.find_all_callers('parallel_end', depth=2)
        assert sorted(row['line'] for row in reverse_parallel) == [10, 20, 30]
        chains = public.find_function_call_chain('parallel_top', 'parallel_end', 2)
        assert len(chains) == 2
        assert sorted((row['call_details'][0]['call_line'], row['call_details'][0]['args']) for row in chains) == [(10, ['first']), (20, ['second'])]
        # Actual relationship envelopes must carry metadata through all aliases.
        old_budget = os.environ.get('CGC_CALL_TRAVERSAL_BUDGET')
        os.environ['CGC_CALL_TRAVERSAL_BUDGET'] = '1'
        try:
            for alias in ['call_chain','path','chain']:
                answer = public.analyze_code_relationships(alias,'top->target')
                assert answer['search_truncated'] is True
                assert 'search budget reached' in answer['summary']
            cut = public.analyze_code_relationships('find_all_callees','top',depth=3)
            assert cut['truncated'] and 'complete through depth 0' in cut['summary']
        finally:
            if old_budget is None: os.environ.pop('CGC_CALL_TRAVERSAL_BUDGET',None)
            else: os.environ['CGC_CALL_TRAVERSAL_BUDGET'] = old_budget
        page = CallTraversal(s, '/repo/', 1000).chains('top','target',2,None,None,1)
        assert page.metadata['page_truncated'] and not page.metadata['search_truncated']
        foreign = CallTraversal(s, '/other/', 1000).transitive('top', None, False, 5)
        assert not foreign
    print('PASS')
finally:
    m.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize(
    "backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")]
)
def test_bounded_native_traversal(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    env = dict(
        os.environ,
        CGC_RUNTIME_DB_TYPE=backend,
        PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
    )
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path / "graph")],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout
