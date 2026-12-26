import unittest
from unittest.mock import patch

from context import compact_context, session_memory_event
from context_ledger import digest_budget, fit_digest, evidence_hits, recall_digest
from session import SessionMeta
from tests.test_context_integrity import make_session, SummaryLLM


class LedgerTests(unittest.TestCase):
    def test_source_pointers_and_rollback(self):
        s = make_session(self, 'ledger')
        s.messages[2]['content'] = '实验空间最终目标必须独立，原话绝密标识'
        s.messages[4]['content'] = '实验空间必须隐藏'
        s.messages[4]['_host_internal'] = {'work_instruction': True}
        s.save()
        with patch.object(s, 'save', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                compact_context(s, SummaryLLM('## 目标\n整理资料'), force=True)
        assert not s.digest_path.exists() and not s.meta.context_evidence
        assert not s.meta.compact_before_index
        assert compact_context(s, SummaryLLM('## 目标\n整理资料'), force=True).compacted
        assert SessionMeta.from_dict(s.meta.to_dict()).context_evidence == [2]
        assert evidence_hits(s, '之前实验空间的设想是什么') == [3]
        assert not evidence_hits(s, '之前音乐播放器呢')
        event = session_memory_event(s)
        assert event['compact_count'] == 1 and '匹配较低' in event['compact_status']
        assert '绝密标识' not in str(event)

    def test_budget_and_superseded_summary(self):
        s = make_session(self, 'history')
        s.meta.compact_before_index = 6
        s.digest_path.write_text('# 压缩 1（累计）\n## 用户约束\n实验空间必须隔离\n实验空间密码是香蕉\n# 压缩 2（累计）\n## 目标\n新任务', encoding='utf8')
        extra, sources = recall_digest(s, '之前实验空间有什么要求', '新任务', 300)
        assert '实验空间必须隔离' in extra and '密码' not in extra and len(extra) <= 300
        assert sources == ['摘要 §1 · 用户约束']
        assert not recall_digest(s, '今天吃什么', '新任务', 300)[0]
        assert not recall_digest(s, '实验空间', '实验空间必须隔离', 300)[0]
        assert digest_budget(8192, 3, conversational=True) < digest_budget(8192, 1, conversational=True)
        fitted = fit_digest('## 目标\n研发\n## 已做\n' + '日志'*2000 + '\n## 用户约束\n必须隔离', 500)
        assert '必须隔离' in fitted and '研发' in fitted and len(fitted) <= 500

    def test_actual_prompt_separates_recall_from_execution_and_raw_text(self):
        from loader import build_system_prompt
        s = make_session(self, 'prompt-history')
        s.meta.compact_before_index = 6
        s.meta.context_evidence = [2]
        s.messages[2]['content'] = '实验空间必须有原文保密标识'
        s.digest_path.write_text('# 压缩 1（累计）\n## 用户约束\n实验空间必须独立\n# 压缩 2（累计）\n## 目标\n新版工作', encoding='utf8')
        query = '之前实验空间的设想是什么'
        prompt = build_system_prompt(s, memory_query=query)
        assert '实验空间必须独立' in prompt.dynamic_prompt
        assert '原文保密标识' not in prompt.prompt
        assert 'recall_current_dialogue' in prompt.dynamic_prompt
        assert 'decision_recall' not in build_system_prompt(s, memory_query=query, execution_context=True).section_names
        assert 'decision_recall' not in build_system_prompt(s, memory_query='音乐播放').section_names

    def test_production_summary_requires_all_six_sections(self):
        from context import DIGEST_TEMPLATE_SECTIONS, _valid_digest_body
        assert not _valid_digest_body('## 目标\n只有一个', allow_legacy=False)
        assert not _valid_digest_body('无意义的回复', allow_legacy=False)
        assert not _valid_digest_body('\n'.join(DIGEST_TEMPLATE_SECTIONS), allow_legacy=False)
        assert _valid_digest_body('\n'.join(h+'\n（无）' for h in DIGEST_TEMPLATE_SECTIONS), allow_legacy=False)
