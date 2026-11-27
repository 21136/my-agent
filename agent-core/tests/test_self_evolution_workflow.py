import types

import pytest

from self_evolution_workflow import select_workflow, catalog_names, trusted_context


def decision(action, question='', sync_kind=''):
    return types.SimpleNamespace(action=action, question=question, sync_kind=sync_kind)


@pytest.mark.parametrize('action,expected', [
    ('preview', {'inspect_experiment_source', 'edit_experiment_source'}),
    ('revise', {'inspect_experiment_source', 'edit_experiment_source'}),
    ('inspect', {'inspect_experiment_lanes', 'inspect_experiment_source'}),
    ('discuss', set()),
    ('evolve', {'evolve'}),
    ('commit', {'preview_sandbox_commit', 'commit_sandbox_changes'}),
    ('recover', {'recover_sandbox_commit'}),
])
def test_catalog_never_crosses_route(action, expected):
    assert catalog_names(action) == expected


def test_adoption_and_return_sync_bind_to_current_host_receipt():
    candidate = types.SimpleNamespace(receipt_id='from-host', title='计算器', stable_commit=None)
    assert select_workflow(decision('promote'), candidate).direct == 'promote_preview'
    missing = select_workflow(decision('promote'), None)
    assert missing.reply and not missing.direct
    assert select_workflow(decision('sync', sync_kind='adopted'), candidate).reply
    adopted = types.SimpleNamespace(receipt_id='from-host', title='计算器', stable_commit='a'*40)
    assert select_workflow(decision('sync', sync_kind='adopted'), adopted).direct == 'sync_preview'
    assert catalog_names(select_workflow(decision('sync', sync_kind='committed'), adopted).action) == {'sync_selected'}
    assert select_workflow(decision('sync', sync_kind=''), adopted).reply


def test_clarification_and_history_never_open_tools():
    choice = select_workflow(decision('clarify','你想把哪边的改动带到哪边？'), None)
    assert choice.reply == '你想把哪边的改动带到哪边？'
    assert not catalog_names(choice.action)
    assert select_workflow(decision('assistant_chose_evolve_and_promote'), None).reply
    context = trusted_context([
        {'role':'user','content':'先只试试'},
        {'role':'tool','content':'独立工具结果，应忽略'},
        {'role':'assistant','content':'可以试一下'},
        {'role':'user','content':'这个放到正式版吧'},
    ], '这个放到正式版吧')
    assert '先只试试' in context and '可以试一下' in context
    assert '独立工具结果' not in context and '这个放到正式版吧' not in context


def test_targeted_regression_direct_route_requires_exact_bound_unadopted_preview_receipt():
    intent = types.SimpleNamespace(action='test', question='', sync_kind=None, target_id='receipt-preview')
    preview = types.SimpleNamespace(receipt_id='receipt-preview', title='\u521a\u624d\u4fee\u6539', stable_commit=None)
    choice = select_workflow(intent, preview)
    assert choice.action == 'test' and choice.direct == 'test_preview'
    assert choice.reply == '' and catalog_names(choice.action) == set()


def test_targeted_regression_clarifies_without_a_unique_bound_preview():
    intent = types.SimpleNamespace(action='test', question='', sync_kind=None, target_id='')
    for receipt in (
        None,
        types.SimpleNamespace(receipt_id='receipt-preview', title='\u5df2\u5408\u5165', stable_commit='a' * 40),
        types.SimpleNamespace(receipt_id='', title='\u65e0\u56de\u6267', stable_commit=None),
    ):
        choice = select_workflow(intent, receipt)
        assert choice.action == 'clarify' and choice.reply and not choice.direct
    invalid = types.SimpleNamespace(action='test', question='', sync_kind=None, target_id=None)
    preview = types.SimpleNamespace(receipt_id='receipt-preview', title='\u9884\u89c8', stable_commit=None)
    assert select_workflow(invalid, preview).action == 'clarify'
    mismatched = types.SimpleNamespace(action='test', question='', sync_kind=None, target_id='other')
    preview = types.SimpleNamespace(receipt_id='receipt-preview', title='\u9884\u89c8', stable_commit=None)
    choice = select_workflow(mismatched, preview)
    assert choice.action == 'clarify' and not choice.direct


def test_external_handoff_routes_only_the_exact_listed_commit():
    candidate = types.SimpleNamespace(commit='a' * 40, title='修复登录回跳')
    intent = types.SimpleNamespace(action='handoff', target_id='a' * 40)
    choice = select_workflow(intent, None, external_candidates=(candidate,))
    assert choice.action == 'handoff' and choice.direct == 'handoff_external'
    assert choice.reply == ''
    assert select_workflow(intent, None, external_candidates=()).reply
    unknown = types.SimpleNamespace(action='handoff', target_id='b' * 40)
    assert select_workflow(unknown, None, external_candidates=(candidate,)).action == 'clarify'
