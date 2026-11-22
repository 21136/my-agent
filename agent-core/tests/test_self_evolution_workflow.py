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
