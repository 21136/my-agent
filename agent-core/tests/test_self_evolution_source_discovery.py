from self_evolution_source_tools import _inspect, source_tool_definitions


def test_source_discovery_searches_only_scoped_text(tmp_path):
    scope = tmp_path / 'desktop' / 'src'
    scope.mkdir(parents=True)
    (scope / 'toolbar.ts').write_bytes('setup\nconst button = "设置";\n'.encode('utf-8'))
    (scope / 'other.ts').write_text('nothing\n', encoding='utf-8')
    (tmp_path / 'secret.ts').write_text('设置', encoding='utf-8')
    result = _inspect(tmp_path, {'action': 'search', 'scope':'desktop/src', 'query':'设置'}, lambda:False)
    assert result['matches'] == [{'path':'desktop/src/toolbar.ts','line':2,'offset_bytes':6,'text':'const button = "设置";'}]


def test_search_relative_prefix_is_scope_bound(tmp_path):
    scope = tmp_path / 'desktop' / 'src' / 'shells'
    scope.mkdir(parents=True)
    (scope / 'toolbar.ts').write_text('settings', encoding='utf-8')
    common = {'action':'search','scope':'desktop/src','query':'settings'}
    results = _inspect(tmp_path, {**common,'path_prefix':'shells/toolbar.ts'}, lambda:False)
    assert [row['path'] for row in results['matches']] == ['desktop/src/shells/toolbar.ts']
    assert _inspect(tmp_path, {**common,'path_prefix':'desktop/src'}, lambda:False) == results
    import pytest
    with pytest.raises(ValueError):
        _inspect(tmp_path, {**common,'path_prefix':'../../private'}, lambda:False)


def test_search_limit_bounds_returned_hits_not_scan_guard(tmp_path, monkeypatch):
    import self_evolution_source_tools as source_tools

    scope = tmp_path / 'desktop' / 'src'
    scope.mkdir(parents=True)
    for name in ('a.ts', 'b.ts', 'c.ts'):
        (scope / name).write_text('needle\n', encoding='utf-8')

    monkeypatch.setattr(source_tools, '_MAX_SEARCH_BYTES', 8)
    read_paths = []
    read_small = source_tools._read_small

    def record_read(path, *args, **kwargs):
        read_paths.append(path.name)
        return read_small(path, *args, **kwargs)

    monkeypatch.setattr(source_tools, '_read_small', record_read)
    result = _inspect(tmp_path, {
        'action': 'search', 'scope': 'desktop/src', 'query': 'needle', 'limit': 1,
    }, lambda: False)

    assert len(result['matches']) == 1
    assert result['truncated'] is True  # The byte guard, not result limit, stopped the scan.
    assert read_paths[:2] == ['a.ts', 'b.ts']


def test_search_limit_defaults_to_24_and_rejects_invalid_or_unknown_args(tmp_path):
    import pytest

    scope = tmp_path / 'agent-core'
    scope.mkdir()
    for index in range(25):
        (scope / f'{index:02}.py').write_text('needle\n', encoding='utf-8')
    common = {'action': 'search', 'scope': 'agent-core', 'query': 'needle'}

    result = _inspect(tmp_path, common, lambda: False)
    assert len(result['matches']) == 24
    assert result['truncated'] is True
    assert len(_inspect(tmp_path, {**common, 'limit': 1}, lambda: False)['matches']) == 1
    assert len(_inspect(tmp_path, {**common, 'limit': 24}, lambda: False)['matches']) == 24

    for invalid in (0, 25, True, '1'):
        with pytest.raises(ValueError, match='limit'):
            _inspect(tmp_path, {**common, 'limit': invalid}, lambda: False)
    with pytest.raises(ValueError, match='search accepts only'):
        _inspect(tmp_path, {**common, 'offset': 1}, lambda: False)
    with pytest.raises(ValueError, match='invalid tool arguments'):
        _inspect(tmp_path, {**common, 'unexpected': True}, lambda: False)


def test_search_limit_schema_documents_action_specific_bounds():
    schema = source_tool_definitions()[0]['function']['parameters']
    limit = schema['properties']['limit']
    assert limit['minimum'] == 1
    assert limit['maximum'] == 200
    assert 'search' in limit['description']
    assert '1-24' in limit['description']
    assert 'list' in limit['description']
