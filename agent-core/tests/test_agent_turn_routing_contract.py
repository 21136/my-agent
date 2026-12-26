from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

import agent as agent_module
from agent import Agent


def make_agent(*, recall=True, recording=False):
    """Build only the state needed to exercise Agent.run_turn dispatch."""
    instance = object.__new__(Agent)
    instance._self_evolution_chat_turn = None
    instance.enable_work_record_recall = recall
    instance.enable_work_record_recording = recording
    instance.work_record_recording_controller = None
    instance._active_current_dialogue_recall_context = object()
    instance._work_instruction_context = {"stale": True}
    return instance


def test_dedicated_self_evolution_route_has_first_priority(monkeypatch):
    agent = make_agent()
    callback = Mock()
    expected = object()
    dedicated = Mock(return_value=expected)
    agent._self_evolution_chat_turn = object()
    agent._run_self_evolution_chat_turn = dedicated

    refresh = Mock(return_value="project-a")
    overview = Mock(return_value=True)
    monkeypatch.setattr(agent_module, "_is_multi_project_card_refresh", refresh)
    monkeypatch.setattr(agent_module, "_explicit_project_card_refresh", overview)

    result = agent.run_turn(
        "刷新项目卡片", on_external_user_message_persisted=callback,
    )

    assert result is expected
    dedicated.assert_called_once_with("刷新项目卡片", callback)
    refresh.assert_not_called()
    overview.assert_not_called()


def test_explicit_card_refresh_precedes_work_overview(monkeypatch):
    agent = make_agent()
    card_result = object()
    card_route = Mock(return_value=card_result)
    overview_route = Mock(return_value=object())
    agent._run_linked_project_card_refresh = card_route
    agent._run_all_projects_work_overview = overview_route

    monkeypatch.setattr(agent_module, "_is_multi_project_card_refresh", Mock(return_value=False))
    monkeypatch.setattr(agent_module, "_explicit_project_card_refresh", Mock(return_value="project-a"))
    # If ordering regresses, this matching overview route would also be eligible.
    monkeypatch.setattr(agent_module, "_is_explicit_all_projects_work_overview", Mock(return_value=True))

    result = agent.run_turn("刷新项目卡片并查看所有项目概况")

    assert result is card_result
    card_route.assert_called_once_with("刷新项目卡片并查看所有项目概况", "project-a")
    overview_route.assert_not_called()


def test_explicit_work_overview_uses_overview_route_before_ordinary_dispatch(monkeypatch):
    agent = make_agent()
    overview_result = object()
    overview_route = Mock(return_value=overview_result)
    ordinary_route = Mock(return_value=object())
    agent._run_all_projects_work_overview = overview_route
    agent._run_turn_without_work_record_recording = ordinary_route

    monkeypatch.setattr(agent_module, "_is_multi_project_card_refresh", Mock(return_value=False))
    monkeypatch.setattr(agent_module, "_explicit_project_card_refresh", Mock(return_value=None))
    monkeypatch.setattr(agent_module, "_is_explicit_all_projects_work_overview", Mock(return_value=True))
    agent._run_semantic_work_card_intent = Mock(return_value=None)

    result = agent.run_turn("所有项目的工作概况")

    assert result is overview_result
    overview_route.assert_called_once_with("所有项目的工作概况")
    ordinary_route.assert_not_called()


@pytest.mark.parametrize("recording", [False, True])
def test_ordinary_dispatch_preserves_turn_arguments(recording):
    agent = make_agent(recall=False, recording=recording)
    callback = Mock()
    expected = SimpleNamespace(finish_reason="completed", notices=[], assistant_text="ordinary")
    ordinary_route = Mock(return_value=expected)
    agent._run_turn_without_work_record_recording = ordinary_route
    text = "实现一个普通任务"

    if recording:
        outcome = SimpleNamespace(turn=expected, reply="", storage_error=False)
        controller = SimpleNamespace(run_turn=Mock(side_effect=lambda passed_text, *, execute: (
            assert_same_text(passed_text, text), execute(), outcome
        )[2]))
        agent.work_record_recording_controller = controller

    result = agent.run_turn(
        text,
        spawn_explore=False,
        force_skip_plan_spawn=True,
        on_external_user_message_persisted=callback,
    )

    assert result is expected
    ordinary_route.assert_called_once_with(
        text,
        spawn_explore=False,
        force_skip_plan_spawn=True,
        on_external_user_message_persisted=callback,
    )


def assert_same_text(actual, expected):
    assert actual == expected
    return None



def test_worker_controls_resolve_exact_host_record_and_parent(monkeypatch):
    import threading
    from copy import copy
    from project_mode import create_project
    from project_worker_host import ProjectWorkerCancelTarget
    from session import create_new
    from tests.isolation_helpers import temporary_agent_paths
    from tests.test_project_worker_host import _host, _request, _reservation_live

    with temporary_agent_paths(copy_tool_dirs=()) as paths:
        create_project(paths, 'project-alpha', project_template='light')
        session = create_new(paths, conversation_id='worker-control-test')
        host, _ = _host(paths, monkeypatch, lambda *_: pytest.fail('unexpected model call'))
        live = _reservation_live(session, 'parent', 8)
        request = _request('project-alpha', 'task-a', 'update', reads=(), writes=('a.txt',))
        reservation, = host.reserve_many(session, [request], parent_run_id='parent', turn_epoch=8,
                                         live_binding_check=live)
        target = ProjectWorkerCancelTarget(
            conversation_id=session.conversation_id, parent_run_id='parent', turn_epoch=8,
            project_id=request.project_id, item_id='record-not-task-id', requirement_id='req-not-task-id',
            task_id=request.task_id, worker_id=reservation.worker_id,
            worker_run_id=reservation.worker_run_id, reservation_id=reservation.reservation_id,
        )
        signal = threading.Event()
        with host._reservation_lock:
            host._reservations[target.reservation_id] = (reservation, True)
            host._active_worker_cancels[target.reservation_id] = (
                reservation, target, signal, lambda got, held: got == target and held == reservation,
            )
        agent = make_agent()
        agent.session = session
        agent.project_worker_host = host
        agent._project_worker_live_binding = ('parent', 8, live, None)
        assert [row['task_id'] for row in agent.get_active_workers()] == ['task-a']
        for other, run, epoch in [(copy(session), 'parent', 8), (session, 'other', 8), (session, 'parent', 9)]:
            assert host.parent_worker_snapshot(other, run, epoch) == []
            assert host.cancel_parent_workers(other, run, epoch, 'project-alpha', None) == ()
        assert agent.cancel_worker('project-alpha', 'other-task') == 'not_found'
        assert not signal.is_set()
        assert agent.cancel_worker('project-alpha', 'task-a') == 'cancelled'
        assert signal.is_set()
