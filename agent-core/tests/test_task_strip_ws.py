"""Exercise the same session-bound user.message envelope as the desktop task strip."""
import asyncio
import uuid
from pathlib import Path

from goal_runtime import GoalRuntime, resolve_workspace_scope
from server import WsBridge, WsSessionHandler, _build_repl
from session import create_new
from tests.isolation_helpers import temporary_agent_paths


def test_task_strip_status_and_abandon_go_through_the_ordinary_message_entry():
    with temporary_agent_paths(copy_tool_dirs=('common/write_text',)) as paths:
        session = create_new(paths)
        session.meta.turn_mode = 'agent'
        session.save()
        runtime = GoalRuntime(Path(session.session_dir))
        state = runtime.ensure_goal(goal_text='inspect current project', workspace_scope=resolve_workspace_scope(session))
        runtime.begin_run()
        runtime.request_stop()
        events = []
        bridge = WsBridge(emit=events.append, paths=paths)
        repl = _build_repl(session, paths, bridge, work_record_controller_factory=lambda *_: None)
        handler = WsSessionHandler(paths)
        bridge._auto_recognition_session = session
        executions = []
        repl.agent._run_turn_impl = lambda *a, **kw: executions.append(True)

        async def issue(action):
            events.clear()
            await handler._handle_incoming({
                'type': 'user.message', 'request_id': str(uuid.uuid4()), 'session_id': session.conversation_id,
                'text': f'/goal {action}:{state.goal_id}', 'turn_mode': 'agent',
            }, repl, bridge)
            assert not executions
            rows = [e for e in events if e['type'] == 'goal.state']
            assert rows, [(e['type'], e.get('finish_reason')) for e in events]
            assert rows[-1]['session_id'] == session.conversation_id
            assert rows[-1]['goal_id'] == state.goal_id
            assert rows[-1]['run_id'] == next(e['run_id'] for e in events if e['type'] == 'execution.state')
            return rows[-1]

        async def scenario():
            assert (await issue('status'))['pause_reason'] == 'user'
            assert not any(e['type'].startswith(('work-record.', 'error-diagnostic.')) for e in events)
            assert (await issue('abandon'))['pause_reason'] == 'abandoned'
            assert not any(e['type'].startswith(('work-record.', 'error-diagnostic.')) for e in events)
            bridge._auto_recognition_session = None
            assert (await issue('resume'))['pause_reason'] == 'abandoned'

        asyncio.run(scenario())


def test_pause_targets_one_live_goal_and_resume_rechecks_the_checkpoint():
    from agent import ToolLoopSegmentResult
    from goal_checkpoint import recovery_request
    with temporary_agent_paths(copy_tool_dirs=('common/write_text',)) as paths:
        session = create_new(paths)
        session.meta.turn_mode = 'agent'
        session.save()
        events = []
        bridge = WsBridge(emit=events.append, paths=paths)
        repl = _build_repl(session, paths, bridge, work_record_controller_factory=lambda *_: None)
        handler = WsSessionHandler(paths)
        assert bridge.begin_turn(mode='ordinary')
        run = bridge.lifecycle.snapshot().run_id
        runtime = GoalRuntime(Path(session.session_dir))
        state = runtime.ensure_goal(goal_text='inspect current project', workspace_scope=resolve_workspace_scope(session))
        runtime.begin_run()
        repl.agent._active_goal_runtime = runtime

        def pause(run_id, goal_id):
            handler._dispatch_inline({'type':'execution.stop', 'run_id':run_id, 'pause_goal_id':goal_id},bridge)
            return events[-1]['accepted']

        assert not pause('stale', state.goal_id)
        assert not pause(run, 'other')
        assert not pause(run, None)
        assert not bridge.cancel_event.is_set()
        assert pause(run, state.goal_id)
        assert bridge.cancel_event.is_set()
        assert runtime.load().status == 'active'  # request is not settlement
        runtime.request_stop('user')
        persisted = runtime.load()
        assert persisted.status == 'paused' and persisted.pause_reason == 'user_pause'
        assert recovery_request(runtime, session, True)[0] is persisted
        assert not runtime.should_auto_continue()
        bridge.end_turn()
        bridge.cancel_event.clear()
        repl.agent._run_parent_tool_loop = lambda **kwargs: ToolLoopSegmentResult(final_text='resumed', tool_rounds=1, finish_reason='stop')
        assert repl.agent.run_turn(f'/goal resume:{state.goal_id}').assistant_text == 'resumed'
        assert runtime.load().last_run_id != state.last_run_id


def test_ordinary_answer_has_no_pending_task_and_next_request_gets_its_own_goal():
    from agent import Agent
    from tests.test_agent_semantic_intent_routes import _new_session, _ScriptedMainModel, _response
    with temporary_agent_paths(copy_tool_dirs=('common/write_text',)) as paths:
        session = _new_session(paths, 'conversation-only', mode='agent')
        agent = Agent.create(session, llm=_ScriptedMainModel([_response(text='你很重视细节。'), _response(text='你好！')]))
        for question in ('说出你对我的印象', '你好'):
            agent.run_turn(question, spawn_explore=False)
            state = GoalRuntime(session.session_dir).load()
            assert state.goal_text == question
            assert state.status == 'idle'
        assert '没有待恢复' in agent.run_turn('恢复上次任务').assistant_text
