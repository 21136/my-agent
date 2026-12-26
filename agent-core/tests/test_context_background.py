import unittest
from threading import Event
from unittest.mock import patch

import context_background as bg
from context import session_memory_event
from tests.test_context_integrity import make_session, SummaryLLM


class Client(SummaryLLM):
    def set_cancel_event(self, event):
        self.event = event

    def cancel_current_request(self):
        self.event.set()


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.s = make_session(self, 'background')
        self.client = Client('## 目标\n检查目录')
        self.stop = Event()

    def start(self):
        self.assertTrue(bg.schedule(self.s, None, 'test', client_factory=lambda: self.client))
        return self.s._summary_job.future

    def poll(self):
        return bg.poll(self.s, 'test', hard=False, stop=self.stop)

    def test_append_and_single_flight(self):
        gate = Event()
        chat = self.client.chat
        self.client.chat = lambda *a, **kw: (gate.wait(5), chat())[1]
        try:
            future = self.start()
            self.assertIs(future, self.start())
            self.assertIsNone(self.poll())
            self.assertEqual(session_memory_event(self.s)['compact_background'], '后台摘要中')
            self.s.messages.append({'role': 'user', 'content': 'new'})
        finally:
            gate.set()
        future.result(5)
        self.assertFalse(self.s.digest_path.exists())
        self.assertTrue(self.poll().compacted)
        self.assertEqual(self.s.messages[-1]['content'], 'new')
        self.assertEqual(session_memory_event(self.s)['compact_experiment'], '保留默认策略')
        self.assertIsNone(self.poll())

    def test_stale_inputs(self):
        for mutate in (lambda: self.s.messages[1].update(content='edited'),
                       lambda: setattr(self.s.meta, 'llm_model', 'changed'),
                       lambda: self.s.digest_path.write_text('changed', encoding='utf8')):
            self.start().result(5)
            mutate()
            self.assertIsNone(self.poll())
            self.assertEqual(bg.status(self.s), '旧摘要已丢弃')

    def test_cancel_and_invalid(self):
        self.start().result(5)
        bg.cancel(self.s)
        self.assertIsNone(self.poll())
        self.client.content = ''
        self.start().result(5)
        self.assertIsNone(self.poll())
        self.assertFalse(self.s.digest_path.exists())

    def test_failed_generation(self):
        with patch.object(self.client, 'chat', side_effect=RuntimeError('offline')):
            with self.assertRaises(RuntimeError):
                self.start().result(5)
        self.assertIsNone(self.poll())
        self.assertFalse(self.s.digest_path.exists())

    def test_real_client_boundary_without_network(self):
        from llm_client import LLMClient, LLMConfig
        from types import SimpleNamespace
        llm = LLMClient(LLMConfig(None, 'http://localhost', 'test', 'test', 1, None), paths=self.s.paths)
        body = '## 目标\n继续实现\n\n## 已做\n第一项\n\n## 未决\n第二项\n\n## 活跃项目\nworkspace/demo\n\n## 关键路径与命令\npython check.py\n\n## 用户约束\n不要覆盖用户改动'
        with patch.object(LLMClient, 'chat', return_value=SimpleNamespace(content=body, finish_reason='stop')):
            self.assertTrue(bg.schedule(self.s, llm, 'test'))
            self.assertIsNot(self.s._summary_job.client, llm)
            self.assertTrue(bg.poll(self.s, 'test', hard=True, stop=self.stop).compacted)
