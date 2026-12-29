from __future__ import annotations

import sys
from pathlib import Path

import pytest

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from agent import Agent
from tests.isolation_helpers import temporary_agent_paths
from tests.test_agent_semantic_intent_routes import _new_session, _response, _ScriptedMainModel
from tools.schema import tool_fail, tool_ok


def _system_message_text(content):
    """Read provider-facing system content, including cached/split prompt parts."""
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [part["text"] for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)]
    return []

def _ordinary_agent_turn(monkeypatch, harness: str):
    monkeypatch.setenv("MY_AGENT_HARNESS", harness)
    with temporary_agent_paths(copy_tool_dirs=("common/write_text", "project/structured_test")) as paths:
        session = _new_session(paths, "thin-harness-comparison", mode="agent")
        session.meta.active_shell = "project"
        session.meta.project_id = "demo"
        session.meta.project_root = "workspace/demo"
        session.save()
        root = paths.workspace / "demo"
        root.mkdir()
        (root / "app.py").write_text("answer = 42\n", encoding="utf-8")
        (root / "test_app.py").write_text("def test_answer():\n    assert True\n", encoding="utf-8")

        model = _ScriptedMainModel([
            _response(tool="read_file", arguments={"path": "workspace/demo/app.py"}),
            _response(tool="verify_related_changes", arguments={"paths": ["workspace/demo/app.py"]}),
            _response(text="Checked the related test."),
        ])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "y")
        calls = []

        def run(name, arguments):
            calls.append((name, arguments))
            if name == "read_file":
                return tool_ok(name, {"path": arguments["path"], "content": "answer = 42\n", "exists": True})
            assert name == "run_evolved"
            assert arguments["tool_name"] == "structured_test"
            assert arguments["arguments"]["extra_args"][-1] == "test_app.py"
            return tool_ok(name, {"status": "passed", "exit_code": 0, "failed": []})

        agent.executor.run = run
        result = agent.run_turn("Fix the answer and verify it.", spawn_explore=False)
        first_call = model.calls[0]
        tool_names = {item["function"]["name"] for item in first_call["tools"]}
        prompt_text = "\n".join(
            content
            for message in first_call["messages"]
            if message.get("role") == "system"
            for content in _system_message_text(message.get("content"))
        )
        return result, calls, tool_names, prompt_text


def test_thin_harness_preserves_ordinary_verification_and_recap_read_only(monkeypatch):
    thin, thin_calls, thin_tools, thin_prompt = _ordinary_agent_turn(monkeypatch, "thin")
    classic, classic_calls, classic_tools, classic_prompt = _ordinary_agent_turn(monkeypatch, "classic")

    assert "verify_related_changes" in thin_tools
    deferred_tools = {"generate_image", "generate_video", "understand_video", "show_images"}
    assert thin_tools == (classic_tools - deferred_tools) | {"load_tools"}
    assert [name for name, _ in thin_calls] == ["read_file", "run_evolved"]
    assert [name for name, _ in classic_calls] == ["read_file", "run_evolved"]
    assert "定向回归通过" in thin.assistant_text
    assert "定向回归通过" in classic.assistant_text
    assert "[验证]" in thin_prompt and "[验证]" in classic_prompt
    assert "等待自动 explore" not in thin_prompt
    assert "subagent: none" in thin_prompt
    assert "turn_intent:" not in thin_prompt
    assert len(thin_prompt) < len(classic_prompt)

    # A standalone recap must still expose only its read-only recall capability,
    # even when the model asks for a write and thin harness mode is enabled.
    monkeypatch.setenv("MY_AGENT_HARNESS", "thin")
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "thin-harness-recap", mode="agent")
        model = _ScriptedMainModel([
            _response(tool="write_text", arguments={
                "path": "workspace/demo/should-not-exist.txt", "content": "nope",
            }),
        ])
        from tests.test_agent_semantic_intent_routes import _with_recall

        agent = _with_recall(
            session, paths, model,
            lambda *_: (_ for _ in ()).throw(AssertionError("recap attempted a write")),
        )
        agent.executor.run = lambda *_: (_ for _ in ()).throw(AssertionError("recap attempted a write"))

        result = agent.run_turn("上一轮的结论是什么？", spawn_explore=False)

        assert [item["function"]["name"] for item in model.calls[0]["tools"]] == [
            "recall_current_dialogue",
        ]
        assert "只读" in result.assistant_text


def test_default_harness_load_tools_appends_only_selected_raw_definitions(monkeypatch):
    monkeypatch.delenv("MY_AGENT_HARNESS", raising=False)
    deferred = {"generate_image", "generate_video", "understand_video", "show_images"}
    selected = ["generate_image", "understand_video"]
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "thin-load-tools", mode="agent")
        model = _ScriptedMainModel([
            _response(tool="load_tools", arguments={"names": selected}),
            *[_response(text="Loaded the requested tools.") for _ in range(20)],
        ])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "n")
        executor_calls = []
        agent.executor.run = lambda name, args: executor_calls.append((name, args)) or tool_fail(
            name, "unexpected_executor_call", "load_tools must be handled by the agent loop"
        )

        agent.run_turn("Prepare the image and video tools.", spawn_explore=False)

        first_names = {tool["function"]["name"] for tool in model.calls[0]["tools"]}
        second_names = {tool["function"]["name"] for tool in model.calls[1]["tools"]}
        assert not (first_names & deferred)
        assert any(m.get("role") == "tool" and "loaded" in m["content"] for m in model.calls[1]["messages"])
        assert first_names - {"load_tools"} == second_names - set(selected) - {"load_tools"}
        assert second_names - first_names == set(selected)
        assert not executor_calls
        # Compare with canonical definitions to guard against lossy summaries.
        from agent import build_builtin_tool_definition

        second_by_name = {tool["function"]["name"]: tool for tool in model.calls[1]["tools"]}
        for name in selected:
            assert second_by_name[name] == build_builtin_tool_definition(name)


@pytest.mark.parametrize("requested", ["generate_image", "not_a_tool"])
def test_thin_harness_rejects_unloaded_tool_calls(monkeypatch, requested):
    monkeypatch.setenv("MY_AGENT_HARNESS", "thin")
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "thin-load-tools-reject", mode="agent")
        model = _ScriptedMainModel([
            _response(tool=requested, arguments={"prompt": "a simple blue circle"}),
            *[_response(text="The tool request was rejected.") for _ in range(20)],
        ])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "n")
        executor_calls = []
        agent.executor.run = lambda name, args: executor_calls.append((name, args)) or tool_fail(
            name, "unexpected_executor_call", "unavailable tool reached executor"
        )

        agent.run_turn("Use the requested tool.", spawn_explore=False)

        first_names = {tool["function"]["name"] for tool in model.calls[0]["tools"]}
        assert requested not in first_names
        assert not executor_calls


def test_thin_harness_load_tools_rejects_unknown_names(monkeypatch):
    monkeypatch.setenv("MY_AGENT_HARNESS", "thin")
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "thin-load-tools-invalid", mode="agent")
        model = _ScriptedMainModel([
            _response(tool="load_tools", arguments={"names": ["generate_image", "not_a_tool"]}),
            *[_response(text="The invalid selection was rejected.") for _ in range(20)],
        ])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "n")
        executor_calls = []
        agent.executor.run = lambda name, args: executor_calls.append((name, args)) or tool_fail(
            name, "unexpected_executor_call", "load_tools must not reach the executor"
        )

        agent.run_turn("Prepare the requested image tool.", spawn_explore=False)

        first_names = {tool["function"]["name"] for tool in model.calls[0]["tools"]}
        assert not ({"generate_image", "generate_video", "understand_video", "show_images"} & first_names)
        assert not executor_calls


@pytest.mark.parametrize("profile,expected_calls", [("thin", 2), ("classic", 3)])
def test_local_lookup_does_not_force_another_model_call_in_thin(monkeypatch, profile, expected_calls):
    monkeypatch.setenv("MY_AGENT_HARNESS", profile)
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "lookup", mode="agent")
        model = _ScriptedMainModel([
            _response(tool="read_file", arguments={"path": "workspace/missing.md"}),
            _response(text="The requested file was not found."),
            _response(text="The requested file was not found."),
        ])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "n")
        agent.executor.run = lambda name, args: tool_fail(name, "not_found", "missing")
        result = agent.run_turn("Check whether workspace/missing.md exists.", spawn_explore=False)
        assert "not found" in result.assistant_text
        assert len(model.calls) == expected_calls
        assert not session.thin_harness and not session.turn_guidance


def test_mixed_loader_batch_is_atomic(monkeypatch):
    monkeypatch.setenv("MY_AGENT_HARNESS", "thin")
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "mixed-load", mode="agent")
        mixed = _response(tool="read_file", arguments={"path": "workspace/example"})
        mixed.tool_calls.extend(_response(tool="load_tools", arguments={"names": ["show_images"]}).tool_calls)
        model = _ScriptedMainModel([mixed, _response(text="No tools ran.")])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "n")
        agent.executor.run = lambda *_: pytest.fail("mixed batch reached executor")
        agent.run_turn("Show me the example.", spawn_explore=False)
        assert "show_images" not in {t["function"]["name"] for t in model.calls[1]["tools"]}
        assert len([m for m in model.calls[1]["messages"] if m["role"] == "tool"]) == 2


def test_thin_read_only_does_not_arm_next_turn(monkeypatch):
    monkeypatch.setenv("MY_AGENT_HARNESS", "thin")
    with temporary_agent_paths() as paths:
        session = _new_session(paths, "intent-boundary", mode="agent")
        session.meta.active_shell = "project"
        session.meta.project_id = "demo"
        session.meta.project_root = "workspace/demo"
        (paths.workspace / "demo").mkdir()
        session.next_work_intent = "read_only"
        model = _ScriptedMainModel([_response(text="Read only.")])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *_: "n")
        monkeypatch.setattr("project_mode.should_treat_ordinary_direct_implement",
                            lambda *_a, **_k: pytest.fail("unexpected direct route"))
        agent.run_turn("直接实现这个方案", spawn_explore=False)
        assert agent.executor.session.ordinary_work_intent == "read_only"
        assert session.next_work_intent is None
        assert not session.direct_implement_turn


def test_plain_answer_does_not_present_prior_tool_usage_as_current_work(monkeypatch):
    from goal_runtime import goal_runtime_for_session
    monkeypatch.setenv('MY_AGENT_HARNESS', 'thin')
    with temporary_agent_paths() as paths:
        session = _new_session(paths, 'previous-goal-stream', mode='agent')
        runtime = goal_runtime_for_session(session)
        runtime.ensure_goal(goal_text='创建测试文件夹', workspace_scope='grow')
        runtime.begin_run('agent')
        runtime.record_segment_usage(tool_turns=3)
        runtime.save()
        agent = Agent.create(session, llm=_ScriptedMainModel([_response(text='用滑动窗口。')]), confirm_fn=lambda *_: 'n')
        events = []
        agent.on_turn_event = events.append
        agent.run_turn('看看你的解法', spawn_explore=False)
        active = [e for e in events if e.get('type') == 'goal.state' and e.get('status') == 'active']
        assert active and active[0]['budgets']['tool_turns_used'] == 3
        assert all(e.get('awaiting_first_action') for e in active)
