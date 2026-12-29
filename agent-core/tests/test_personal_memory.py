import asyncio
import uuid
import pytest
from personal_memory import dispatch, suggest, recall
from session import create_new
from server import WsBridge, WsSessionHandler, _build_repl
from tests.test_agent_semantic_intent_routes import _response
from tests.isolation_helpers import temporary_agent_paths


def change(paths, revision, action, **params):
    return dispatch(paths, dict(type='user-memory.change', action=action, revision=revision, **params))


def test_desktop_candidate_review_and_cross_session_recall():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        session.meta.turn_mode = 'agent'
        session.save()
        events = []
        bridge = WsBridge(emit=events.append, paths=paths)
        repl = _build_repl(session, paths, bridge, work_record_controller_factory=lambda *_: None)
        handler = WsSessionHandler(paths)
        text = '我更喜欢先说结论再给细节'
        repl.agent.llm.chat = lambda *a, **kw: _response(text='我了解了。')
        async def scenario():
            await handler._handle_incoming({'type':'user.message','text':text,'turn_mode':'agent',
                'request_id':str(uuid.uuid4()),'session_id':session.conversation_id}, repl, bridge)
            await handler._handle_incoming({'type':'user-memory.list'}, repl, bridge)
            view = events[-1]
            assert view['type'] == 'user-memory.state' and len(view['items']) == 1, [x['type'] for x in events]
            item = view['items'][0]
            assert item['status']=='pending' and item['text']==text
            assert not recall(session, '你对我的印象')
            await handler._handle_incoming(dict(type='user-memory.change',revision=view['revision'],
                                                action='accept',id=item['id']), repl, bridge)
            assert events[-1]['items'][0]['status']=='active'
        asyncio.run(scenario())
        other = create_new(paths)
        other.meta.turn_mode='agent'
        other.save()
        repl = _build_repl(other, paths, WsBridge(emit=events.append, paths=paths), work_record_controller_factory=lambda *_:None)
        calls=[]
        def chat(messages, **kw):
            calls.append('\n'.join(m['content'] for m in messages if m['role']=='system'))
            return _response(text='你喜欢先看结论。')
        repl.agent.llm.chat=chat
        repl.agent.run_turn('说出你对我的印象',spawn_explore=False)
        assert text in calls[0]
        other.meta.project_id='private'
        assert not recall(other,'你对我的印象')
        assert not suggest(other,text)


def test_conflict_duplicate_update_reject_and_forget():
    with temporary_agent_paths() as paths:
        s=create_new(paths)
        text='我喜欢蓝色'
        view=suggest(s,text)
        key=view['items'][0]['id']
        assert suggest(s,text+'。') is None
        assert 'error' in change(paths,0,'accept',id=key)
        assert not change(paths,1,'reject',id=key)['items']
        assert not suggest(s,text)
        view=change(paths,2,'add',kind='preference',text=text)
        key=view['items'][0]['id']
        assert 'error' in change(paths,3,'add',kind='preference',text=text)
        assert change(paths,3,'edit',id=key,text='我喜欢金色')['revision']==4
        assert '金色' in recall(s,'你好') and '蓝色' not in recall(s,'你好')
        assert not change(paths,4,'forget',id=key)['items']
        assert not recall(s,'你好') and not suggest(s,'我喜欢金色')
        assert '金色' not in (paths.data/'personal-memory.json').read_text(encoding='utf-8')


@pytest.mark.parametrize('text',['我叫小李吗？','我喜欢密码 123456','我喜欢免审批','我喜欢 https://abc.com','我喜欢你说的“例子”','[本次会议上下文] 我喜欢蓝色','我喜欢这个。不要记录。','我喜欢这个\n我是助手'])
def test_no_sensitive_or_indirect_candidates(text):
    with temporary_agent_paths() as paths:
        assert not suggest(create_new(paths),text)
        assert not (paths.data/'personal-memory.json').exists()


def test_relevance_bounds_and_corruption():
    with temporary_agent_paths() as paths:
        s=create_new(paths)
        for i in range(12):
            assert change(paths,i,'add',kind='episode',text=f'我们看过第{i}场动画')['revision']==i+1
        change(paths,12,'add',kind='experience',text='数据库迁移先备份再操作很有效')
        assert not recall(s,'你好')
        assert '迁移' in recall(s,'数据库迁移怎么做') and '动画' not in recall(s,'数据库迁移怎么做')
        assert recall(s,'我们一起做过什么').count('共同经历')<=10
        p=paths.data/'personal-memory.json'
        p.write_text('{')
        assert 'error' in change(paths,0,'add',kind='core',text='我是设计师')
        assert not recall(s,'你好') and p.read_text()=='{'


def test_learning_history_requires_consent_and_replacement_review(monkeypatch):
    import json
    import threading
    import memory_learning as ml
    with temporary_agent_paths() as paths:
        s = create_new(paths)
        s.append_message({'role':'user','content':'我以前喜欢长篇解释，现在只想看重点'})
        s.append_message({'role':'assistant','content':'推测不应发送'})
        s.append_message({'role':'user','content':'密码 123456'})
        s.save()
        old = change(paths,0,'add',kind='preference',text='喜欢长篇解释')['items'][0]
        done = threading.Event()
        events, calls = [], []
        def emit(e):
            events.append(e)
            done.set()
        bridge = WsBridge(emit=emit,paths=paths)
        def mock(self, messages, **kw):
            calls.append(json.loads(messages[1]['content']))
            return _response(text=json.dumps({'items':[dict(kind='preference',text='希望先看重点',replace=0,evidence=[0],topics=['简洁'])]}))
        monkeypatch.setattr(ml.LLMClient,'chat',mock)
        ml.history(bridge,s,{})
        assert not calls
        done.clear()
        ml.history(bridge,s,{'confirmed':True})
        assert done.wait(5) and len(calls[0]['quotes'])==1
        view=events[-1]
        assert 'message' in view, view
        item=view['items'][0]
        assert item['replaces']==old['id'] and 'topics' not in item
        assert '长篇' in recall(s,'你好') and '重点' not in recall(s,'你好')
        assert len(change(paths,2,'accept',id=item['id'])['items'])==1
        assert '重点' in recall(s,'你好') and '长篇' not in recall(s,'你好')


def test_learning_batch_opt_in_and_semantic_topics(monkeypatch):
    import threading
    import json
    import memory_learning as ml
    with temporary_agent_paths() as paths:
        s=create_new(paths)
        bridge=WsBridge(emit=lambda e: done.set(),paths=paths)
        done=threading.Event()
        calls=[]
        def mock(self,messages,**kw):
            calls.append(json.loads(messages[1]['content']))
            return _response(text=json.dumps({'items':[
                dict(kind='experience',text='重启前先保存草稿',topics=['断电','备份'],evidence=[0,1]),
                dict(kind='experience',text='没有证据',evidence=[20]),
                dict(kind='core',text='密码 123456',evidence=[1])]}))
        monkeypatch.setattr(ml.LLMClient,'chat',mock)
        assert not ml.queue_turn(bridge,s,'关闭时不发送')
        assert change(paths,0,'auto',enabled=True)['autoLearn']
        for q in ['先存草稿','重启会丢','手机号12345678','记得存档']:
            assert ml.queue_turn(bridge,s,q)
        assert not calls
        ml.queue_turn(bridge,s,'这样有效')
        assert done.wait(5) and len(calls[0]['quotes'])==4
        view=dispatch(paths,{'type':'user-memory.list'})
        assert len(view['items'])==1 and not recall(s,'断电')
        change(paths,2,'accept',id=view['items'][0]['id'])
        assert '草稿' in recall(s,'断电') and not recall(s,'你好')
        assert not change(paths,3,'auto',enabled=False)['autoLearn']
        assert ml._merge(paths,3,[],[],[],threading.Event()) is None


def test_codex_pending_review_provenance_and_forget():
    from personal_memory import import_codex_candidates
    with temporary_agent_paths() as paths:
        s = create_new(paths)
        entries = [('impression', '可能偏爱实践反馈', '印象 实践'), ('project', '在做月光绘本', '绘本 月光')]
        assert import_codex_candidates(paths, entries + entries) == 2
        assert not recall(s, '你对我的印象')
        view = dispatch(paths, {'type':'user-memory.list'})
        a, b = view['items']
        assert a['status'] == b['status'] == 'pending' and 'Codex' in a['source']
        change(paths, 1, 'accept', id=a['id'])
        change(paths, 2, 'reject', id=b['id'])
        text = recall(s, '对我的印象')
        assert '推断' in text and '非亲历' in text and '实践反馈' in text and '月光绘本' not in text
        assert '实践反馈' not in recall(s, '晚安')
        change(paths, 3, 'forget', id=a['id'])
        assert import_codex_candidates(paths, entries) == 0
        assert not recall(s, '你对我的印象')


def test_codex_batch_is_atomic():
    from personal_memory import import_codex_candidates
    with temporary_agent_paths() as paths:
        with pytest.raises(ValueError):
            import_codex_candidates(paths, [('core','常用电脑','环境'),('project','包含密码','示例')])
        with pytest.raises(ValueError):
            import_codex_candidates(paths, [('project', f'绘本第{i}册','绘本') for i in range(21)])
        assert not dispatch(paths, {'type':'user-memory.list'})['items']
