import asyncio
import uuid
from loader import saved_companion_name, is_companion_name_question
from server import WsBridge, WsSessionHandler, _build_repl
from session import create_new, session_banner_event
from tests.test_agent_semantic_intent_routes import _response
from tests.isolation_helpers import temporary_agent_paths


def test_identity_uses_saved_name_through_desktop_entry():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        session.meta.turn_mode = 'agent'
        session.append_message({'role':'assistant', 'content':'我是 Codex。'})
        session.save()
        events = []
        bridge = WsBridge(emit=events.append, paths=paths)
        repl = _build_repl(session, paths, bridge, work_record_controller_factory=lambda *_: None)
        bridge._auto_recognition_session = session
        handler = WsSessionHandler(paths)
        calls = []
        def chat(messages, **kw):
            system = '\n'.join(row['content'] for row in messages if row['role'] == 'system')
            name = saved_companion_name(paths.evolve)
            assert f'当前搭档昵称是 "{name}"' in system
            assert 'llm_model: ' + kw['model'] in system.splitlines()
            assert kw['model'] == session_banner_event(session)['llm_model']
            assert not kw.get('tools')
            calls.append(name)
            return _response(text=f'我叫{name}，这是模型生成的回答。')
        repl.agent.llm.chat = chat
        async def scenario():
            for text, name in [('你是谁', '忆梦'), ('你叫什么名字？', '星月')]:
                await handler._handle_incoming({'type':'companion.sync', 'partner_name':name, 'save_name':True}, repl, bridge)
                assert any(e.get('saved') and e.get('partner_name') == name for e in events)
                for stale in ['小魔王', '旧昵称']:
                    await handler._handle_incoming({'type':'companion.sync', 'partner_name':stale}, repl, bridge)
                    assert session_banner_event(session)['partner_name'] == name
                events.clear()
                await handler._handle_incoming({
                    'type': 'user.message', 'request_id': str(uuid.uuid4()), 'session_id': session.conversation_id,
                    'text': text, 'turn_mode': 'agent',
                }, repl, bridge)
                assert calls[-1] == name
                assert not any(e['type'].startswith(('work-record.', 'error-diagnostic.', 'goal.state')) for e in events)
                assert session.messages[-1]['content'] == f'我叫{name}，这是模型生成的回答。'
                assert any(name in str(e) for e in events), [e['type'] for e in events]
        asyncio.run(scenario())
        for other in ('你是谁，帮我查看文件', '你是什么模型？', '翻译“你是谁”', '你是 Codex 吗？'):
            assert not is_companion_name_question(other)


def test_model_fallback_refreshes_identity_and_trace_without_leaking_text(monkeypatch):
    from agent import Agent
    from llm_client import LLMApiError
    from llm_request_trace import _prompt_metrics
    from loader import sync_companion_profile_to_evolve
    from tests.test_agent_semantic_intent_routes import _new_session, _ScriptedMainModel

    with temporary_agent_paths() as paths:
        session = _new_session(paths, 'retry-identity', mode='agent')
        session.set_llm_model('0x567-pro')
        sync_companion_profile_to_evolve(paths.evolve, partner_name='昵称不应进日志')
        (paths.evolve / 'persona.md').write_text('测试人设保密', encoding='utf-8')
        monkeypatch.setattr('exec_reliability.llm_transport_max_attempts', lambda _: 2)
        monkeypatch.setattr('exec_reliability.llm_transport_backoff_seconds', lambda *a, **kw: 0)
        monkeypatch.setattr('exec_reliability.resolve_main_turn_transport_fallback_model', lambda _: '0x567-flash')
        seen = []
        def chat(messages, **kw):
            seen.append(kw['model'])
            metrics = _prompt_metrics({'messages': messages}, paths, kw['model'])
            assert 'persona_loaded=1 nickname=match route_matches_prompt=1' in metrics
            assert '昵称不应进日志' not in metrics and '测试人设保密' not in metrics
            if len(seen) == 1:
                raise LLMApiError('temporarily unavailable', status_code=503)
            return _response(text='自然回答')
        model = _ScriptedMainModel([])
        model.chat = chat
        result = Agent.create(session, llm=model).run_turn('你是谁', spawn_explore=False)
        assert result.assistant_text == '自然回答'
        assert seen == ['0x567-pro', '0x567-flash']
        assert session_banner_event(session)['llm_model'] == '0x567-pro'
