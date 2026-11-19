from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from self_evolution_chat_tools import TOOL_SCHEMAS, TOOL_SYSTEM_INSTRUCTIONS, SelfEvolutionChatTools


class FakeAuto:
    def __init__(self):
        self.authorizations = []
        self.calls = []
        self.allow = True

    def authorize_tool_selection(self, tool_name, goal=None):
        self.authorizations.append((tool_name, goal))
        return self.allow

    def run(self, goal, *, cancelled):
        self.calls.append(("evolve", goal, cancelled))
        return SimpleNamespace(status="published", detail="candidate", commit="a" * 40)

    def run_and_promote(self, goal, *, cancelled):
        self.calls.append(("evolve_and_promote", goal, cancelled))
        return SimpleNamespace(status="promoted", detail="done")

    def promote_last_candidate(self, *, cancelled):
        self.calls.append(("promote_last_candidate", cancelled))
        return SimpleNamespace(status="blocked", detail="none")

    def sync_selected(self, goal, *, cancelled):
        self.calls.append(("sync_selected", goal, cancelled))
        return SimpleNamespace(status="candidate", detail="sync review")


def _adapter(auto=None, rebuild=None):
    root = Path("C:/stable/repo")
    auto = auto or FakeAuto()
    rebuild_calls = []

    def rebuild_fn(stable_root: Path, *, source: str, cancelled):
        rebuild_calls.append((stable_root, source, cancelled))
        return {"status": "rebuilt", "source": source}

    return (SelfEvolutionChatTools(auto, stable_root=root,
                                   rebuild_sandbox=rebuild or rebuild_fn),
            auto, rebuild_calls)


def _call(adapter, name, arguments, **kwargs):
    return adapter.invoke(name, arguments, latest_user_message="本轮用户明确要求执行。", **kwargs)


def test_tool_schemas_cover_five_operations_and_are_json_serializable():
    names = {item["function"]["name"] for item in TOOL_SCHEMAS}
    assert names == {"evolve", "promote_last_candidate", "evolve_and_promote",
                     "sync_selected", "rebuild_sandbox"}
    json.dumps(TOOL_SCHEMAS, ensure_ascii=False)
    rebuild = next(item["function"] for item in TOOL_SCHEMAS
                   if item["function"]["name"] == "rebuild_sandbox")
    assert rebuild["parameters"]["properties"]["source"]["default"] == "stable_commit"
    guidance = TOOL_SYSTEM_INSTRUCTIONS.lower()
    assert "history" in guidance and "alone never authorizes" in guidance
    assert "stable is the source" in guidance and "sandbox is the target" in guidance
    assert "both stable_commit and stable_worktree" in guidance and "discard=true" in guidance
    assert "at most one worker lifecycle operation" in guidance
    assert "do not combine such operation with direct source edits" in guidance
    assert "direct source tools may edit multiple in-scope files" in guidance
    assert "git probe timeouts" in guidance and "not user approval timeouts" in guidance


def test_goal_operations_bind_one_time_tool_authorization_and_return_plain_dicts():
    adapter, auto, _ = _adapter()
    result = _call(adapter, "evolve", {"goal": "fix cancellation"})
    assert result == {"status": "published", "detail": "candidate", "commit": "a" * 40}
    assert auto.authorizations == [("evolve", "fix cancellation")]
    assert auto.calls[0][0:2] == ("evolve", "fix cancellation")
    json.dumps(result)


def test_all_non_rebuild_tools_dispatch_to_matching_autoevolution_api():
    cases = [
        ("promote_last_candidate", {}, "promote_last_candidate"),
        ("evolve_and_promote", {"goal": "fix then adopt"}, "evolve_and_promote"),
        ("sync_selected", {"goal": "sync selected fix"}, "sync_selected"),
    ]
    for name, arguments, expected in cases:
        adapter, auto, _ = _adapter()
        result = _call(adapter, name, arguments)
        assert result["status"] in {"promoted", "candidate", "blocked"}
        assert auto.authorizations == [(name, arguments.get("goal"))]
        assert auto.calls[0][0] == expected
        json.dumps(result)


def test_both_rebuild_modes_require_explicit_discard_true():
    for arguments in ({"discard": False}, {"source": "stable_commit", "discard": False},
                      {"source": "stable_worktree", "discard": False},
                      {"source": "stable_commit"}):
        adapter, auto, rebuild_calls = _adapter()
        result = _call(adapter, "rebuild_sandbox", arguments)
        assert result["status"] == "rejected"
        assert not auto.authorizations and not rebuild_calls

    adapter, auto, rebuild_calls = _adapter()
    result = _call(adapter, "rebuild_sandbox", {"discard": True})
    assert result == {"status": "rebuilt", "source": "stable_commit"}
    assert rebuild_calls[0][1] == "stable_commit"
    assert auto.authorizations == [("rebuild_sandbox", None)]


def test_rebuild_worktree_requires_explicit_discard_acknowledgement():
    adapter, _auto, _calls = _adapter()
    result = _call(adapter, "rebuild_sandbox", {"source": "stable_worktree", "discard": False})
    assert result["status"] == "rejected"

    adapter, _auto, rebuild_calls = _adapter()
    result = _call(adapter, "rebuild_sandbox", {
        "source": "stable_worktree", "discard": True,
    })
    assert result["source"] == "stable_worktree"
    assert rebuild_calls[0][1] == "stable_worktree"


def test_only_one_write_operation_is_allowed_per_adapter_turn_even_after_batch_retry():
    adapter, auto, _ = _adapter()
    _call(adapter, "evolve", {"goal": "first"})
    result = _call(adapter, "sync_selected", {"goal": "second"})
    assert result["status"] == "rejected"
    assert auto.authorizations == [("evolve", "first")]
    assert len(auto.calls) == 1


def test_malformed_or_unknown_tool_call_never_authorizes_or_runs():
    adapter, auto, _ = _adapter()
    assert _call(adapter, "evolve", {"goal": "  "})["status"] == "rejected"
    assert not auto.authorizations and not auto.calls

    adapter, auto, _ = _adapter()
    result = _call(adapter, "shell", {"command": "echo nope"})
    assert result["status"] == "rejected" and "unknown" in result["error"]
    assert not auto.authorizations and not auto.calls


def test_empty_latest_user_message_is_not_a_tool_authorization_source():
    adapter, auto, _ = _adapter()
    result = adapter.invoke("evolve", {"goal": "remembered goal"}, latest_user_message="  ")
    assert result["status"] == "rejected" and "latest user" in result["error"]
    assert not auto.authorizations and not auto.calls


def test_false_or_failing_authorization_refuses_operation():
    auto = FakeAuto()
    auto.allow = False
    adapter, auto, _ = _adapter(auto=auto)
    result = _call(adapter, "evolve", {"goal": "do it"})
    assert result["status"] == "rejected" and "authorization" in result["error"]
    assert not auto.calls


def test_rebuild_result_must_be_json_serializable():
    adapter, _auto, _calls = _adapter(rebuild=lambda *_args, **_kwargs: {"bad": object()})
    result = _call(adapter, "rebuild_sandbox", {"discard": True})
    assert result["status"] == "rejected" and "JSON serializable" in result["error"]


def test_authorization_api_must_return_true():
    auto = FakeAuto()
    auto.authorize_tool_selection = lambda _tool_name, _goal=None: None
    adapter, _auto, _calls = _adapter(auto=auto)
    result = _call(adapter, "evolve", {"goal": "user asked this turn"})
    assert result["status"] == "rejected"


def test_cancelled_before_authorization_does_not_authorize_or_dispatch():
    auto = FakeAuto()
    adapter, auto, _ = _adapter(auto=auto)
    adapter._cancelled = lambda: True
    result = _call(adapter, "evolve", {"goal": "do it"})
    assert result["status"] == "rejected"
    assert not auto.authorizations and not auto.calls


def test_cancelled_after_authorization_does_not_dispatch():
    auto = FakeAuto()
    calls = 0

    def cancelled():
        nonlocal calls
        calls += 1
        return calls >= 2

    adapter, auto, _ = _adapter(auto=auto)
    adapter._cancelled = cancelled
    result = _call(adapter, "evolve", {"goal": "do it"})
    assert result["status"] == "rejected"
    assert auto.authorizations == [("evolve", "do it")]
    assert not auto.calls

class SandboxGitTimeout(RuntimeError):
    def __init__(self, operation: str):
        self.operation = operation
        super().__init__(f"Git command timed out: git {operation}")


def test_rebuild_git_probe_timeout_is_localized_and_not_retried_within_turn(monkeypatch):
    import self_evolution_sandbox_rebuild

    monkeypatch.setattr(self_evolution_sandbox_rebuild, "SandboxGitTimeout", SandboxGitTimeout, raising=False)
    auto = FakeAuto()
    calls = []

    def timed_out_rebuild(*_args, **_kwargs):
        calls.append("called")
        raise SandboxGitTimeout("rev-parse --show-toplevel")

    adapter, auto, _ = _adapter(auto=auto, rebuild=timed_out_rebuild)
    first = _call(adapter, "rebuild_sandbox", {"discard": True})
    second = _call(adapter, "rebuild_sandbox", {"discard": True})

    assert first == {
        "status": "rejected",
        "code": "git_probe_timeout",
        "detail": "Git 仓库检查超时；没有等待确认弹窗，也没有写入实验区。",
        "operation": "rev-parse --show-toplevel",
        "retryable": True,
    }
    assert "git rev-parse" not in json.dumps(first, ensure_ascii=False)
    assert second["status"] == "rejected"
    assert calls == ["called"]
    assert auto.authorizations == [("rebuild_sandbox", None)]
    assert not auto.calls
