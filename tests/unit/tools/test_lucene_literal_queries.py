from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.code_finder import CodeFinder, _escape_lucene, _lucene_query


@pytest.fixture
def finder():
    manager = MagicMock()
    manager.get_backend_type.return_value = 'neo4j'
    session = manager.get_driver.return_value.session.return_value.__enter__.return_value
    session.run.return_value.data.return_value = []
    return CodeFinder(manager), session


@pytest.mark.parametrize('char', list('+-&|!(){}[]^"~*?:\\/'))
def test_lucene_metacharacters_are_literal(char):
    assert _escape_lucene('x' + char) == 'x\\' + char


def test_only_whole_operator_words_are_lowercased():
    assert _escape_lucene('AND OR NOT TO ANDROID NOTIFY') == 'and or not to ANDROID NOTIFY'


@pytest.mark.parametrize('query,expected', [('apply_route(', r'apply_route\('), ('NOT', 'not'),
                                           ('[x]', r'\[x\]'), ('src/app', r'src\/app')])
def test_content_query_escapes_code_at_database_boundary(finder, query, expected):
    code, session = finder
    code.find_by_content(query)
    assert session.run.call_args.kwargs['search_term'] == expected


@pytest.mark.parametrize('method', ['find_by_function_name', 'find_by_class_name'])
def test_fuzzy_names_escape_each_token_before_adding_modifiers(finder, method):
    code, session = finder
    getattr(code, method)('apply_route(', True)
    assert session.run.call_args.kwargs['search_term'] == r'name:apply_route\(~2'


@pytest.mark.parametrize('query', ['', '  ', '(', '[]', '\\', '&& ||'])
def test_no_terms_never_reach_lucene(finder, query):
    code, session = finder
    assert code.find_by_content(query) == []
    assert code.find_by_function_name(query, True) == []
    assert code.find_by_class_name(query, True) == []
    session.run.assert_not_called()


def test_related_code_escapes_exactly_once_and_keeps_exact_names_raw(finder):
    code, session = finder
    code.find_related_code('apply_route(', fuzzy_search=False, edit_distance=2)
    calls = session.run.call_args_list
    assert calls[0].kwargs['name'] == 'apply_route('
    assert calls[-1].kwargs['search_term'] == r'apply_route\('
    session.run.reset_mock()
    code.find_related_code('apply_route(', fuzzy_search=True, edit_distance=2)
    assert session.run.call_args_list[0].kwargs['search_term'] == r'name:apply_route\(~2'
    assert session.run.call_args.kwargs['search_term'] == r'apply_route\(~2'
    assert _lucene_query('NOT', 2) == 'not~2'


@pytest.mark.parametrize('query,expected', [('[x]', r'\[x\]~2'), ('src/app', r'src\/app~2'),
                                           ('AND OR NOT', 'and~2 or~2 not~2'), ('foo_bar', 'foo_bar~2')])
def test_fuzzy_content_preserves_identifier_tokens_and_escapes_literals(finder, query, expected):
    code, session = finder
    code.find_by_content(query, fuzzy_search=True)
    assert session.run.call_args.kwargs['search_term'] == expected


@pytest.mark.parametrize('distance,expected', [(1.5, 1), (-1, 0), (10, 2), ('bad', 2),
                                              (float('nan'), 2), (float('inf'), 2)])
def test_fuzzy_distance_is_an_integer_within_lucene_bounds(finder, distance, expected):
    code, session = finder
    code.find_by_function_name('foo_bar', True, edit_distance=distance)
    assert session.run.call_args.kwargs['search_term'] == f'name:foo_bar~{expected}'


def test_combined_search_retains_name_matches_when_content_lookup_fails(finder, monkeypatch):
    from codegraphcontext.tools.handlers.analysis_handlers import find_code
    code, _ = finder
    monkeypatch.setattr(code, 'find_by_function_name', lambda *args: [{'name': 'foo_bar', 'is_dependency': False}])
    monkeypatch.setattr(code, 'find_by_class_name', lambda *args: [])
    monkeypatch.setattr(code, 'find_by_variable_name', lambda *args: [])
    monkeypatch.setattr(code, 'find_by_content', MagicMock(side_effect=RuntimeError('index is populating')))
    response = find_code(code, query='foo_bar')
    assert response['results']['content_matches'] == []
    assert response['results']['content_error'] == 'index is populating'
    assert response['results']['ranked_results'][0]['name'] == 'foo_bar'


def test_content_timeouts_are_not_downgraded_to_partial_success(finder, monkeypatch):
    from codegraphcontext.core.read_timeout import ReadQueryTimeout
    code, _ = finder
    monkeypatch.setattr(code, 'find_by_content', MagicMock(side_effect=ReadQueryTimeout('find_code', 1)))
    with pytest.raises(ReadQueryTimeout):
        code.find_related_code('foo_bar', False, 2)


def _stub_find_code_sources(code, functions, content):
    code.find_by_function_name = lambda *args: functions
    code.find_by_class_name = lambda *args: []
    code.find_by_variable_name = lambda *args: []
    code.find_by_content = lambda *args, **kwargs: content


def _row(i, **extra):
    return {'name': f'f{i}', 'path': f'm{i}.py', 'source': f'body {i}', 'is_dependency': False, **extra}


def test_find_code_serializes_each_row_once(finder):
    import json
    from codegraphcontext.tools.handlers.analysis_handlers import find_code
    code, _ = finder
    _stub_find_code_sources(code, [], [_row(i) for i in range(20)])
    results = find_code(code, query='f')['results']
    assert len(results['ranked_results']) == 15
    assert all('source' in row for row in results['ranked_results'])
    # a ranked row is a pointer to ranked_results, the 5 unranked ones stay whole; positions are kept
    assert len(results['content_matches']) == 20
    assert results['content_matches'][3] == {'ranked_results_index': 3}
    assert [row['name'] for row in results['content_matches'][15:]] == [f'f{i}' for i in range(15, 20)]
    text = json.dumps(results)
    assert all(text.count(f'"name": "f{i}"') == 1 for i in range(20))
    assert text.count('body 0"') == 1


def test_find_code_ranked_results_come_first_and_lists_are_capped(finder, monkeypatch):
    from codegraphcontext.tools.handlers.analysis_handlers import find_code
    monkeypatch.setattr('codegraphcontext.tools.handlers.analysis_handlers.get_tool_result_limit', lambda name: 3)
    code, _ = finder
    _stub_find_code_sources(code, [_row(i) for i in range(5)], [_row(i + 10) for i in range(4)])
    response = find_code(code, query='f')
    results = response['results']
    assert next(iter(results)) == 'ranked_results'
    assert len(results['functions_by_name']) == 3 and results['functions_by_name_total'] == 5
    assert len(results['content_matches']) == 3 and results['content_matches_total'] == 4
    assert 'classes_by_name_total' not in results
    assert response['truncated'] is True


def test_find_code_answer_survives_the_text_cap_and_each_body_is_sent_once(finder, monkeypatch):
    # #1855: 30 files with ~4.6 KB bodies serialized 35 rows (155 KB), and the cap's prefix preview
    # held only the per-source lists, never ranked_results.
    import json
    from codegraphcontext.server import _apply_response_token_limit
    from codegraphcontext.tools.handlers.analysis_handlers import find_code
    from codegraphcontext.utils.gcf_encoder import encode_response
    code, _ = finder
    rows = [_row(i, source=f'body_{i} ' + 'x' * 4600) for i in range(30)]
    _stub_find_code_sources(code, [], rows)
    text = encode_response(find_code(code, query='handle_request'))
    assert sum(f'body_{i} ' in text for i in range(30)) == 20 and len(text) < 100_000
    monkeypatch.setattr('codegraphcontext.cli.config_manager.get_config_value',
                        lambda key: '5000' if key == 'MAX_TOOL_RESPONSE_TOKENS' else '0')
    capped = json.loads(_apply_response_token_limit('find_code', text))
    assert capped['truncated'] is True and '"ranked_results"' in capped['preview']


def test_find_code_reports_a_cut_sibling_list_even_when_ranked_results_fit(finder):
    from codegraphcontext.tools.handlers.analysis_handlers import find_code
    code, _ = finder
    _stub_find_code_sources(code, [], [_row(i) for i in range(25)])
    response = find_code(code, query='f')
    assert len(response['results']['content_matches']) == 20
    assert response['results']['content_matches_total'] == 25
    assert response['truncated'] is True and response['result_limit'] == 20


def test_find_code_cuts_a_list_whose_total_key_is_already_taken(finder):
    from codegraphcontext.tools.handlers.analysis_handlers import _bound_find_code_results
    bounded, cut = _bound_find_code_results(
        {'content_matches': [_row(i) for i in range(5)], 'content_matches_total': 99}, [], 3)
    assert len(bounded['content_matches']) == 3 and bounded['content_matches_total'] == 99 and cut
