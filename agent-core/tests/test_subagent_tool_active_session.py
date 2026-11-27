from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from project_mode import create_project
from session import Session, SessionMeta, create_new
from subagent import SubagentResult, SubagentRunner
from tests.isolation_helpers import temporary_agent_paths
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry


@pytest.mark.parametrize("tool_name", ["explore", "deliverable_review"])
@pytest.mark.parametrize("bound", [True, False], ids=["live", "metadata-only"])
def test_subagent_dispatch_does_not_repair_parent_pending_tool_call(
    tool_name: str,
    bound: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subagent may read its live parent context but must not repair its in-flight exchange."""
    with temporary_agent_paths() as paths:
        create_project(paths, "bound-project", project_template="light")
        parent = create_new(paths, conversation_id=f"pending-{tool_name}")
        parent.meta = SessionMeta(
            turn_mode="agent",
            active_shell="project",
            project_id="bound-project",
            project_root="workspace/bound-project",
        )
        parent.save()
        parent.scaffold_tool_turn = True  # Only the bound live context has this flag.

        task = "Inspect the bound project's current state."
        arguments: dict[str, Any] = {"task": task, "max_rounds": 1}
        if tool_name == "deliverable_review":
            arguments["scope"] = "full"
        call_id = f"call-{tool_name}"
        pending_call = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {
                    "name": tool_name,
                    # Preserve a valid but deliberately noncanonical argument encoding.
                    "arguments": '{ "task" : "Inspect the bound project\'s current state.", "max_rounds" : 1'
                    + (', "scope" : "full"' if tool_name == "deliverable_review" else "")
                    + " }",
                },
            }],
        }
        parent.append_message(pending_call)
        pending_result = ToolExecutor(
            registry=ToolRegistry.load(paths),
            session=ExecutorSession(
                session_dir=parent.session_dir,
                active_shell="project",
                project_id="bound-project",
                project_root="workspace/bound-project",
            ),
            bound_session=parent if bound else None,
            confirm_fn=lambda *_args: "y",
        )

        def check_context(kwargs: dict[str, Any]) -> None:
            context = kwargs["session"]
            assert context.conversation_id == parent.conversation_id
            assert context.meta.project_id == "bound-project"
            assert context.meta is not parent.meta
            assert context.scaffold_tool_turn is bound
            assert not hasattr(context, "append_message")

        def run_explore(self: SubagentRunner, _task: str, **kwargs: Any):
            check_context(kwargs)
            return SubagentResult(
                kind="explore", summary="Found the requested context.", paths_cited=[],
                tool_rounds=0, truncated=False, task=task,
            ), False

        def run_review(self: SubagentRunner, _task: str, **kwargs: Any):
            check_context(kwargs)
            return SubagentResult(
                kind="review", summary="Review completed.", paths_cited=[],
                tool_rounds=0, truncated=False, task=task, verdict="pass",
            )

        monkeypatch.setattr(SubagentRunner, "run_explore_with_continue", run_explore)
        monkeypatch.setattr(SubagentRunner, "run_deliverable_review", run_review)

        expected_before_result = [*parent.messages]
        messages_path = parent.messages_path
        bytes_before_dispatch = messages_path.read_bytes()
        result = pending_result.run(tool_name, arguments)

        assert result.ok, result.error
        assert messages_path.read_bytes() == bytes_before_dispatch
        assert parent.messages == expected_before_result

        real_result = {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(result.to_dict(), ensure_ascii=False),
        }
        following_user = {"role": "user", "content": "Continue with the next step."}
        parent.append_message(real_result)
        parent.append_message(following_user)

        expected_messages = [*expected_before_result, real_result, following_user]
        persisted_messages = [
            json.loads(line)
            for line in messages_path.read_text(encoding="utf-8").splitlines()
        ]
        assert persisted_messages == expected_messages
        assert sum(message.get("tool_call_id") == call_id for message in persisted_messages) == 1
        reopened = Session.load(paths, parent.conversation_id)
        assert reopened.messages[-2:] == [real_result, following_user]
        assert sum(message.get("tool_call_id") == call_id for message in reopened.messages) == 1
