from __future__ import annotations

import json
import sys
from pathlib import Path

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from paths import AgentPaths
from session import (
    Session,
    SessionMeta,
    build_session_chat_history,
    build_session_chat_history_from_path,
    is_recovery_continuation_user_content,
)


def source_messages():
    return [
        {"role": "user", "content": "[本次会议上下文] internal anchor"},
        {"role": "user", "content": "重复但独立的用户消息"},
        {"role": "user", "content": "重复但独立的用户消息"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call-1"}]},
        {"role": "tool", "tool_call_id": "call-1", "content": "tool-only output"},
        {"role": "user", "content": "[内核] internal marker"},
        {"role": "assistant", "content": "正常答复"},
    ]


def expected_history():
    return [
        {"role": "user", "text": "重复但独立的用户消息"},
        {"role": "user", "text": "重复但独立的用户消息"},
        {"role": "assistant", "text": "正常答复"},
    ]


def test_in_memory_chat_history_keeps_consecutive_identical_user_turns_and_existing_filters(tmp_path):
    paths = AgentPaths(tmp_path, tmp_path / "workspace", tmp_path / "data", tmp_path / "evolve")
    session = Session("synthetic-session", tmp_path, "", SessionMeta(), source_messages(), paths)

    items = build_session_chat_history(session)

    assert items == expected_history()
    assert len(items) == len(expected_history())


RECOVERY_NUDGE = (
    "[内核恢复机会：前面的工具失败尚未证明任务已完成。先检查失败结果与当前状态；"
    "只选择不同且已授权的安全策略继续核查/验证，或明确说明阻塞。"
    " 前一条已向用户显示但尚未收尾的回复如下，需保留其信息，不能当作已完成：\n"
    "银狼资料草稿片段"
)


def test_kernel_recovery_nudge_never_surfaces_in_session_history(tmp_path):
    messages = [
        {"role": "user", "content": "查银狼资料"},
        {"role": "assistant", "content": "银狼 LV.999 草稿"},
        {"role": "user", "content": RECOVERY_NUDGE},
        {"role": "assistant", "content": "银狼 LV.999 草稿\n\n补全后的最终答复"},
    ]
    messages_path = tmp_path / "messages.jsonl"
    messages_path.write_text(
        "".join(json.dumps(message, ensure_ascii=False) + "\n" for message in messages),
        encoding="utf-8",
    )

    items, total = build_session_chat_history_from_path(messages_path)

    assert is_recovery_continuation_user_content(RECOVERY_NUDGE)
    assert total == 2
    assert items == [
        {"role": "user", "text": "查银狼资料"},
        {"role": "assistant", "text": "银狼 LV.999 草稿\n\n补全后的最终答复"},
    ]


def test_jsonl_chat_history_collapses_superseded_interrupted_assistant_rows(tmp_path):
    partial = "银狼 LV.999 草稿"
    settled = f"{partial}\n\n补全后的最终答复"
    messages = [
        {"role": "user", "content": "查银狼资料"},
        {
            "role": "assistant",
            "content": partial,
            "_host_internal": {"stream_incomplete": True, "stream_request_id": "01234567-89ab-cdef-0123-456789abcdef"},
        },
        {"role": "assistant", "content": settled},
    ]
    messages_path = tmp_path / "messages.jsonl"
    messages_path.write_text(
        "".join(json.dumps(message, ensure_ascii=False) + "\n" for message in messages),
        encoding="utf-8",
    )

    items, total = build_session_chat_history_from_path(messages_path)

    assert total == 2
    assert items[-1]["text"] == settled
    assert sum(item["role"] == "assistant" for item in items) == 1


def test_jsonl_chat_history_keeps_consecutive_identical_user_turns_and_existing_filters(tmp_path):
    messages_path = tmp_path / "messages.jsonl"
    messages_path.write_text(
        "".join(json.dumps(message, ensure_ascii=False) + "\n" for message in source_messages()),
        encoding="utf-8",
    )

    items, total = build_session_chat_history_from_path(messages_path)

    assert items == expected_history()
    assert total == len(expected_history())


