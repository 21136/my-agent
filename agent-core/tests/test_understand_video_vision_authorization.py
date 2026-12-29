"""Safety checks for one-shot video-frame vision authorization (offline fixtures)."""
import hashlib
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.schema import tool_ok
from tests.isolation_helpers import make_temp_agent_paths

class VideoFrameVisionTests(unittest.TestCase):
    def setUp(self):
        self.paths = make_temp_agent_paths(self)
        folder = self.paths.data / 'video-understanding'
        folder.mkdir(parents=True, exist_ok=True)
        self.file = folder / ('a' * 32 + '.jpg')
        self.content = b'\xff\xd8\xff' + b'frame-data' + b'\xff\xd9'
        self.file.write_bytes(self.content)
        self.frame = {'path': self.paths.to_agent_relative(self.file), 'time_seconds': 1.5,
                      'sha256': hashlib.sha256(self.content).hexdigest(), 'bytes': len(self.content), 'request_id': 'b'*32}
        self.model = SimpleNamespace(supports_image_input=True, id='vision-1', vendor='vendor',
                                     provider_model='vision-one', base_url='https://example.com/v1',
                                     chat_completions_url=lambda: 'https://example.com/v1/chat/completions')
        self.cancel = threading.Event()
        self.live = Mock(return_value=True)
        self.confirm = Mock(return_value=('y', 'receipt-1'))
        self.chat = Mock(side_effect=self._send)
    def _send(self, messages, *, model_id, session_id, expected_preview_json, confirm_fn, before_send_fn):
        if confirm_fn(expected_preview_json, False) != 'y' or not before_send_fn():
            raise PermissionError('not approved')
        return SimpleNamespace(content='a scene', tool_calls=[])
    def invoke(self, *, result=None):
        from agent import _analyze_video_frames_once
        result = result or tool_ok('understand_video', {'status':'complete', 'request_id':'b'*32, 'frames':[self.frame]})
        return _analyze_video_frames_once(result, self.paths, model='vision-1', model_entry=self.model,
                 confirm=self.confirm, live=self.live, cancel_event=self.cancel, chat=self.chat, session_id='session-1')
    def test_actual_backend_frame_result_accepts_matching_request(self):
        import base64
        from tools.builtin.understand_video import _materialize_result
        result = _materialize_result(self.paths, 'https://www.bilibili.com/video/BV1xx411c7mD',
            {'status':'complete', 'frame_bytes':[{'jpeg_b64':base64.b64encode(self.content).decode(), 'time_seconds':1.5}]},
            include_frames=True, duration_ms=1)
        self.assertEqual(result.data['frames'][0]['request_id'], result.data['request_id'])
        self.assertEqual(self.invoke(result=result)['status'], 'analyzed')
        self.assertEqual(self.chat.call_count, 1)

    def test_actual_backend_cross_request_mixed_frames_are_rejected(self):
        import base64
        from tools.builtin.understand_video import _materialize_result
        def extract():
            return _materialize_result(self.paths, 'https://www.bilibili.com/video/BV1xx411c7mD',
                {'status':'complete', 'frame_bytes':[{'jpeg_b64':base64.b64encode(self.content).decode(), 'time_seconds':1.5}]},
                include_frames=True, duration_ms=1)
        first, second = extract(), extract()
        self.assertNotEqual(first.data['request_id'], second.data['request_id'])
        mixed = tool_ok('understand_video', {**first.data, 'frames':[first.data['frames'][0], second.data['frames'][0]]})
        self.assertEqual(self.invoke(result=mixed)['status'], 'not_analyzed')
        self.assertEqual(self.confirm.call_count, 0)
        self.assertEqual(self.chat.call_count, 0)

    def test_missing_or_invalid_request_binding_fails_closed(self):
        for request_id, frame_id in ((None, None), ('not-a-uuid', 'not-a-uuid'), ('b'*32, None), ('b'*32, 'c'*32)):
            frame = dict(self.frame)
            if frame_id is None:
                frame.pop('request_id', None)
            else:
                frame['request_id'] = frame_id
            data = {'status':'complete', 'frames':[frame]}
            if request_id is not None:
                data['request_id'] = request_id
            self.assertEqual(self.invoke(result=tool_ok('understand_video', data))['status'], 'not_analyzed')
        self.assertEqual(self.confirm.call_count, 0)
        self.assertEqual(self.chat.call_count, 0)

    def test_confirmed_exact_frame_sent_once(self):
        result = self.invoke()
        self.assertEqual(result['status'], 'analyzed')
        self.assertEqual(self.chat.call_count, 1)
        self.assertIn('vision-one', self.confirm.call_args.args[0])
        self.assertFalse(self.confirm.call_args.args[1])
        self.assertIn('费用', self.confirm.call_args.args[0])
        self.assertEqual(self.chat.call_args.kwargs['model_id'], 'vision-1')
    def test_spoofed_metadata_and_paths_never_send(self):
        for mutation in ({'sha256':'f'*64}, {'bytes': 999}, {'path':'workspace/not-a-frame.jpg'}):
            original = dict(self.frame)
            self.frame.update(mutation)
            self.assertNotEqual(self.invoke()['status'], 'analyzed')
            self.assertEqual(self.chat.call_count, 0)
            self.frame = original
        self.assertNotEqual(self.invoke(result=tool_ok('other', {'status':'complete','request_id':'b'*32,'frames':[self.frame]}))['status'], 'analyzed')
    def test_reject_timeout_cancel_and_context_switch_never_send(self):
        for choice in ('n', 'timeout', 'a'):
            self.confirm.return_value = (choice, 'receipt')
            self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.confirm.return_value = ('y', '')
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.cancel.set()
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.cancel.clear()
        self.live.return_value = False
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(self.chat.call_count, 4)
    def test_mutation_or_model_switch_during_confirmation_never_send(self):
        def mutate(*_):
            self.file.write_bytes(b'\xff\xd8\xffchanged\xff\xd9')
            return ('y','receipt')
        self.confirm.side_effect = mutate
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(self.chat.call_count, 1)
    def test_context_change_after_approval_blocks_send(self):
        self.live.side_effect = [True, True, True, False]
        self.assertNotEqual(self.invoke()['status'], 'analyzed')

    def test_one_approval_cannot_authorize_a_second_call(self):
        self.assertEqual(self.invoke()['status'], 'analyzed')
        self.confirm.return_value = ('n', 'receipt-2')
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(self.confirm.call_count, 2)

    def test_each_frame_requires_matching_digest_and_size(self):
        other = dict(self.frame)
        other['path'] = self.paths.to_agent_relative(self.file.parent / ('b' * 32 + '.jpg'))
        result = tool_ok('understand_video', {'status':'partial', 'request_id':'b'*32, 'frames':[self.frame, other]})
        self.assertNotEqual(self.invoke(result=result)['status'], 'analyzed')
        self.assertEqual(self.chat.call_count, 0)

    def test_agent_turn_routes_fresh_tool_result_to_confirmed_vision(self):
        import httpx
        import llm_client
        import tools.executor as executor_module
        from agent import Agent
        from llm_client import LLMClient, LLMConfig, LLMResponse
        from llm_models import ModelEntry, ModelRegistry
        from session import Session, SessionMeta, utc_now_iso
        from tools.executor import ExecutorSession, ToolExecutor
        from tools.registry import ToolRegistry
        paths = self.paths
        entry = ModelRegistry.load(paths).resolve('0x567-pro')
        self.assertTrue(entry.supports_image_input)
        session = Session(conversation_id='video-vision-turn', session_dir=paths.data / 'sessions' / 'video-vision-turn',
            goal='inspect video', meta=SessionMeta(topics=[], llm_model=entry.id,
            updated_at=utc_now_iso(), phase='S4', turn_mode='agent'), messages=[], paths=paths)
        session.turn_intent = 'execute'
        client = LLMClient(LLMConfig(api_key=None, base_url='https://unused.example', model=entry.id,
            model_coding=entry.id, timeout_sec=2, context_limit_override=None), paths=paths)
        class FakeOrchestrationLLM:
            def __init__(self): self.calls = 0
            def set_cancel_event(self, event): client.set_cancel_event(event)
            def chat(self, messages, **kwargs):
                self.calls += 1
                names = {t['function']['name'] for t in kwargs.get('tools') or []}
                if self.calls == 1 and 'load_tools' in names and 'understand_video' not in names:
                    return LLMResponse(model=entry.id, content=None, tool_calls=[{'id':'load-video','type':'function',
                        'function':{'name':'load_tools','arguments':'{"names":["understand_video"]}'}}],
                        finish_reason='tool_calls', usage=None, raw={})
                if not getattr(self, 'video_requested', False):
                    assert 'understand_video' in names
                    self.video_requested = True
                    return LLMResponse(model=entry.id, content=None, tool_calls=[{'id':'video-1','type':'function',
                        'function':{'name':'understand_video','arguments':'{"url":"https://www.douyin.com/video/123","include_frames":true}'}}],
                        finish_reason='tool_calls', usage=None, raw={})
                return LLMResponse(model=entry.id, content='Finished', tool_calls=[], finish_reason='stop', usage=None, raw={})
            def chat_confirmed_json(self, messages, **kwargs):
                return client.chat_confirmed_json(messages, **kwargs)
        llm = FakeOrchestrationLLM()
        executor = ToolExecutor(registry=ToolRegistry.load(paths), session=ExecutorSession(session_dir=session.session_dir))
        executor.session.evolution_confirm_with_receipt = self.confirm
        agent = Agent(session=session, executor=executor, llm=llm)
        agent.bind_project_worker_live_context('run-1', 1, lambda candidate, run, epoch: candidate is session)
        requests = []
        real_client = httpx.Client
        def handler(req):
            requests.append(req)
            return httpx.Response(200, request=req, json={'model':entry.provider_model,
                'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'{"scene":"outdoors"}'}}]})
        def make_client(**kwargs):
            return real_client(transport=httpx.MockTransport(handler), **kwargs)
        runner = lambda arguments, *, paths, cancel_event=None: tool_ok('understand_video', {'status':'complete','request_id':'b'*32,'frames':[self.frame]})
        with patch.dict(executor_module._BUILTIN_RUNNERS, {'understand_video': runner}), \
                patch.object(ModelEntry, 'resolve_api_key', return_value='synthetic-secret'), \
                patch.object(llm_client.httpx, 'Client', side_effect=make_client), \
                patch('turn_intent.should_spawn_explore_for_turn', return_value=False):
            outcome = agent.run_turn('请动手提取此视频的关键帧并分析画面')
        self.assertEqual(outcome.assistant_text, 'Finished')
        self.assertEqual(len(requests), 1)
        self.assertIn(b'data:image/jpeg;base64,', requests[0].content)
        self.assertEqual(self.confirm.call_count, 1)
        import json
        result_rows = [json.loads(row['content']) for row in session.messages if row.get('role') == 'tool']
        self.assertEqual([row['data']['visual_analysis']['status'] for row in result_rows if row.get('tool') == 'understand_video'], ['analyzed'])

    def test_real_confirmed_transport_with_mock_http_is_one_shot(self):
        import httpx
        import llm_client
        from llm_models import ModelEntry, ModelRegistry
        from llm_client import LLMClient, LLMConfig
        entry = ModelEntry(id='vision-1', name='Vision', vendor='vendor',
            base_url='https://example.com/v1', provider_model='vision-one',
            api_key='synthetic-secret', supports_image_input=True)
        registry = ModelRegistry(models=(entry,), default_flash_id=entry.id,
            default_pro_id=entry.id, alias_map={})
        client = LLMClient(LLMConfig(api_key=None, base_url='https://unused.example',
            model=entry.id, model_coding=entry.id, timeout_sec=2, context_limit_override=None))
        requests = []
        real_client = httpx.Client
        def handler(req):
            requests.append(req)
            return httpx.Response(200, request=req, json={'model':entry.provider_model,
                'choices':[{'index':0, 'finish_reason':'stop', 'message':{'role':'assistant','content':'{"description":"scene"}'}}]})
        def make_client(**kwargs):
            return real_client(transport=httpx.MockTransport(handler), **kwargs)
        from agent import _analyze_video_frames_once
        self.model = entry
        self.chat = client.chat_confirmed_json
        with patch.object(ModelRegistry, 'load', return_value=registry), patch.object(llm_client.httpx, 'Client', side_effect=make_client):
            self.assertEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(len(requests), 1)
        self.assertNotIn('synthetic-secret', self.confirm.call_args.args[0])
        self.assertNotIn('data:image', self.confirm.call_args.args[0])
        self.assertIn(b'data:image/jpeg;base64,', requests[0].content)

    def test_frozen_transport_blocks_model_change_reject_tamper_and_cancel(self):
        import httpx
        import llm_client
        from dataclasses import replace
        from llm_models import ModelEntry, ModelRegistry
        from llm_client import LLMClient, LLMConfig
        entry = ModelEntry(id='vision-1', name='Vision', vendor='vendor', base_url='https://example.com/v1',
            provider_model='vision-one', api_key='synthetic-secret', supports_image_input=True)
        original = ModelRegistry(models=(entry,), default_flash_id=entry.id, default_pro_id=entry.id, alias_map={})
        changed = replace(entry, provider_model='other-model')
        switched = ModelRegistry(models=(changed,), default_flash_id=entry.id, default_pro_id=entry.id, alias_map={})
        client = LLMClient(LLMConfig(api_key=None, base_url='https://unused.example', model=entry.id,
            model_coding=entry.id, timeout_sec=2, context_limit_override=None))
        self.model = entry
        self.chat = client.chat_confirmed_json
        sent = []
        real_client = httpx.Client
        def make_client(**kwargs):
            return real_client(transport=httpx.MockTransport(lambda req: sent.append(req) or httpx.Response(500, request=req)), **kwargs)
        for case in ('reject', 'tamper', 'cancel', 'model_change'):
            with self.subTest(case=case):
                self.file.write_bytes(self.content)
                self.cancel.clear()
                def decide(*_):
                    if case == 'tamper': self.file.write_bytes(b'\xff\xd8\xffmutated\xff\xd9')
                    if case == 'cancel': self.cancel.set()
                    return ('n' if case == 'reject' else 'y', 'unique-receipt')
                self.confirm.side_effect = decide
                registries = [original, switched if case == 'model_change' else original]
                with patch.object(ModelRegistry, 'load', side_effect=registries), patch.object(llm_client.httpx, 'Client', side_effect=make_client):
                    self.assertNotEqual(self.invoke()['status'], 'analyzed')
                self.assertEqual(sent, [])

    def test_confirmation_timeout_exception_fails_closed(self):
        self.confirm.side_effect = TimeoutError('confirmation expired')
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(self.confirm.call_count, 1)

    def test_http_failure_is_not_retried_by_real_confirmed_transport(self):
        import httpx
        import llm_client
        from llm_models import ModelEntry, ModelRegistry
        from llm_client import LLMClient, LLMConfig
        entry = ModelEntry(id='vision-1', name='Vision', vendor='vendor', base_url='https://example.com/v1',
            provider_model='vision-one', api_key='synthetic-secret', supports_image_input=True)
        registry = ModelRegistry(models=(entry,), default_flash_id=entry.id, default_pro_id=entry.id, alias_map={})
        client = LLMClient(LLMConfig(api_key=None, base_url='https://unused.example', model=entry.id,
            model_coding=entry.id, timeout_sec=2, context_limit_override=None))
        self.model, self.chat = entry, client.chat_confirmed_json
        sent = []
        real_client = httpx.Client
        def make_client(**kwargs):
            return real_client(transport=httpx.MockTransport(lambda req: sent.append(req) or httpx.Response(503, request=req)), **kwargs)
        with patch.object(ModelRegistry, 'load', return_value=registry), patch.object(llm_client.httpx, 'Client', side_effect=make_client):
            self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.confirm.call_count, 1)

    def test_failure_or_unsupported_never_retries(self):
        self.model.supports_image_input = False
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(self.confirm.call_count, 0)
        self.model.supports_image_input = True
        self.chat.side_effect = TimeoutError('timeout')
        self.assertNotEqual(self.invoke()['status'], 'analyzed')
        self.assertEqual(self.chat.call_count, 1)

if __name__ == '__main__': unittest.main()
