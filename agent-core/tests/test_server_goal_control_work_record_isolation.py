from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


@pytest.mark.parametrize(
    "text",
    [
        "查看任务进度",
        "/goal status",
        "/goal status:goal_123",
        "/GOAL STATUS:goal-123",
        "/goal abandon:goal_123",
        "  /goal status:goal_123  ",
    ],
)
def test_goal_status_and_abandon_are_control_messages_not_work_records(text):
    assert server._is_goal_status_or_abandon_control(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "请查看 /goal status:goal_123 这段命令怎么实现",
        "/goal resume:goal_123",
        "/goal new:完成测试",
        "goal status:goal_123",
        None,
    ],
)
def test_only_exact_status_or_abandon_commands_are_excluded(text):
    assert server._is_goal_status_or_abandon_control(text) is False


def test_real_dispatch_error_remains_uncertain_and_visible_to_recognition():
    # The control-message exclusion must not hide an actual failed work turn.
    assert server._auto_record_fallback_reason(
        dispatch_status="exception", terminal_snapshot=None, request_id_valid=True,
    ) == "uncertain"
