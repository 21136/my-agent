from self_evolution_source_tools import _inspect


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
