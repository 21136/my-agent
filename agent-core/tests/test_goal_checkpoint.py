import json
import pytest
from agent import Agent, ToolLoopSegmentResult
from goal_runtime import GoalRuntime, resolve_workspace_scope
from goal_checkpoint import Checkpoint, recovery_request
from tools.schema import tool_ok
from tests.isolation_helpers import temporary_agent_paths
from tests.test_agent_semantic_intent_routes import (
    _new_session,
    _response,
    _ScriptedMainModel,
)


def prepare(paths):
    session = _new_session(paths, "checkpoint-case", mode="agent")
    session.meta.active_shell = "project"
    session.meta.project_id = "demo"
    session.meta.project_root = "workspace/demo"
    session.save()
    (paths.workspace / "demo").mkdir(exist_ok=True)
    runtime = GoalRuntime(session.session_dir)
    runtime.ensure_goal(
        goal_text="create a file with two lines",
        workspace_scope=resolve_workspace_scope(session),
    )
    runtime.begin_run()
    return session, runtime


def test_crash_before_receipt_never_replays():
    with temporary_agent_paths() as paths:
        session, runtime = prepare(paths)
        cp = Checkpoint(runtime, paths)

        def crash():
            raise RuntimeError("lost process")

        with pytest.raises(RuntimeError):
            cp.execute("run_command", {"command": "secret input"}, crash)
        assert "secret input" not in cp.path.read_text(encoding="utf8")
        runtime.request_stop()
        assert not recovery_request(runtime, session, True)[0]
        assert "不明" in recovery_request(runtime, session, True)[1]


def test_verified_write_skips_duplicate_and_detects_drift():
    with temporary_agent_paths() as paths:
        session, runtime = prepare(paths)
        cp = Checkpoint(runtime, paths)
        name = "workspace/demo/sample.txt"
        args = {"path": name, "content": "sample"}
        path = paths.agent_root / name
        path.write_text("sample")
        cp.execute("write_text", args, lambda: tool_ok("write_text", {"path": name}))
        runtime.request_stop()
        assert recovery_request(runtime, session, True)[0]
        cp = Checkpoint(runtime, paths, recover=True)
        assert cp.execute("write_text", args, lambda: pytest.fail("duplicate")).data[
            "skipped"
        ]
        path.write_text("external change")
        assert not recovery_request(runtime, session, True)[0]
        session.meta.project_id = "other"
        assert "工作区" in recovery_request(runtime, session, True)[1]


def test_status_does_not_execute_and_resume_preserves_identity():
    with temporary_agent_paths(copy_tool_dirs=("common/write_text",)) as paths:
        session, runtime = prepare(paths)
        runtime.record_segment_usage(tool_turns=4)
        runtime.request_stop()
        agent = Agent.create(session, llm=_ScriptedMainModel([]))
        calls = []

        def loop(**kwargs):
            calls.append(session.subagent_overlay)
            return ToolLoopSegmentResult(
                final_text="resumed", tool_rounds=1, finish_reason="stop"
            )

        agent._run_parent_tool_loop = loop
        assert "当前状态：已停止" in agent.run_turn("查看任务进度").assistant_text
        assert not calls
        result = agent.run_turn("恢复上次任务")
        loaded = GoalRuntime(session.session_dir).load()
        assert result.assistant_text == "resumed" and "断点恢复" in calls[0]
        assert (
            loaded.goal_id == runtime.state.goal_id
            and loaded.last_run_id != runtime.state.last_run_id
        )
        assert loaded.budgets.tool_turns_used == 5


def test_isolated_review_rejects_and_repairs_once(monkeypatch):
    with temporary_agent_paths(copy_tool_dirs=("common/write_text",)) as paths:
        session, runtime = prepare(paths)
        name = "workspace/demo/sample.txt"

        def write(content):
            return _response(
                tool="write_text", arguments={"path": name, "content": content}
            )

        model = _ScriptedMainModel(
            [
                write("one"),
                _response(text="false success"),
                _response(
                    text=json.dumps({"verdict": "repair", "reason": "missing line"})
                ),
                write("one\ntwo"),
                _response(text="fixed"),
                _response(text=json.dumps({"verdict": "pass", "reason": "both lines"})),
            ]
        )
        agent = Agent.create(session, llm=model)

        def execute(tool, args):
            (paths.agent_root / name).write_bytes(args["content"].encode())
            return tool_ok(tool, {"path": name})

        monkeypatch.setattr(agent.executor, "run", execute)
        result = agent.run_turn("Write two lines to sample.txt", spawn_explore=False)
        assert (
            "fixed" in result.assistant_text
            and "false success" not in result.assistant_text
        )
        assert (paths.agent_root / name).read_text() == "one\ntwo"
        assert len(model.calls[2]["messages"]) == 2 and model.calls[2]["tools"] == []
        assert "false success" not in str(model.calls[2])
        assert GoalRuntime(session.session_dir).load().budgets.repair_count == 1
