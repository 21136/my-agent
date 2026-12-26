import asyncio
import json
from types import SimpleNamespace

from feedback_review import submit, _TASKS
from experiment_learning import TurnObservation, _read
from personal_memory import dispatch
from server import WsBridge
from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tests.test_agent_semantic_intent_routes import _response


def test_feedback_review_opt_in_and_anonymous_proposal(monkeypatch):
    import feedback_review as review
    with temporary_agent_paths() as paths:
        (paths.evolve/'_index.core.toml').write_text('[[topic]]\nid="workflow"\nname="workflow"\ndescription="test"\nprompt="workflow.md"\n',encoding='utf8')
        session = create_new(paths)
        session.meta.turn_mode='agent'
        events, requests = [], []
        bridge = WsBridge(emit=events.append, paths=paths)
        handler = SimpleNamespace(paths=paths, stop_control=SimpleNamespace(stopping=False,paused=lambda:False),
                                  self_evolution_auto_policy=None,self_evolution_auto=None)
        def model(self,messages,**kwargs):
            assert not kwargs.get('tools')
            requests.append(json.loads(messages[1]['content']))
            return _response(text=json.dumps(dict(mismatch=True,area='verification',gap='缺少交付物',
                hypothesis='只检查了返回码',check='独立核对输出是否存在')))
        monkeypatch.setattr(review.LLMClient,'chat',model)
        async def turn(text):
            old,bridge.review_sample=bridge.review_sample,None
            start=len(session.messages)
            session.append_message({'role':'user','content':text})
            session.append_message({'role':'assistant','content':'我已经完成了交付'})
            session.save()
            submit(handler,bridge,session,old,start,text,TurnObservation(trace=[['read_file',True,1]],state='settled'))
            await asyncio.gather(*list(_TASKS))
        asyncio.run(turn('未开启时的请求'))
        assert bridge.review_sample is None
        assert dispatch(paths,dict(type='user-memory.change',revision=0,action='review',enabled=True))['autoReview']
        asyncio.run(turn('检查私人示例甲'))
        assert not requests
        asyncio.run(turn('你没给我交付物'))
        assert len(requests)==1 and not _read(paths)
        asyncio.run(turn('还是没看到交付物'))
        assert len(requests)==2 and requests[0]['tools']==[['read_file',True,1]]
        rows=_read(paths)
        assert len(rows)==1 and next(iter(rows)).startswith('prop-'),events
        assert '私人示例甲' not in json.dumps(rows,ensure_ascii=False)
        assert '只检查了返回码' not in json.dumps(rows,ensure_ascii=False)
        assert any('模型推测' in e['text'] for e in events)
        asyncio.run(turn('密码是1234567'))
        asyncio.run(turn('另一个新任务'))
        assert len(requests)==2
        handler.stop_control.stopping=True
        asyncio.run(turn('这次依然不对'))
        assert len(requests)==2


def test_no_mismatch_or_invalid_response_does_not_create_signal():
    import feedback_review as review
    import pytest
    previous=review.Sample('id','model',1,'做一个表格','表格已经完成',(),'settled')
    client=SimpleNamespace(chat=lambda *a,**kw:_response(text='{"mismatch":false}'))
    assert review.analyze(client,previous,'再加一列') is None
    client.chat=lambda *a,**kw:_response(text='{"mismatch":true,"area":"bad"}')
    with pytest.raises(ValueError):
        review.analyze(client,previous,'做错了')


def test_main_chat_routes_review_and_disable(monkeypatch):
    import uuid
    from server import WsSessionHandler, _build_repl
    import feedback_review as review
    with temporary_agent_paths() as paths:
        s=create_new(paths)
        s.meta.turn_mode='agent'
        s.save()
        events=[]
        bridge=WsBridge(emit=events.append,paths=paths)
        repl=_build_repl(s,paths,bridge,work_record_controller_factory=lambda *_:None)
        handler=WsSessionHandler(paths)
        repl.agent.llm.chat=lambda *a,**kw:_response(text='我已经完成交付')
        calls=[]
        monkeypatch.setattr(review,'analyze',lambda c,p,q:calls.append((p.request,q)))
        async def run():
            async def toggle(enabled,rev):
                await handler._handle_incoming(dict(type='user-memory.change',action='review',enabled=enabled,revision=rev),repl,bridge)
                assert events[-1]['autoReview'] is enabled
            await toggle(True,0)
            for text in ['做一个表格','没有收到表格']:
                await handler._handle_incoming(dict(type='user.message',text=text,turn_mode='agent',request_id=str(uuid.uuid4()),session_id=s.conversation_id),repl,bridge)
                await asyncio.gather(*list(_TASKS))
            assert calls==[('做一个表格','没有收到表格')], [e.get('type') for e in events]
            await toggle(False,1)
            assert bridge.review_sample is None
        asyncio.run(run())

