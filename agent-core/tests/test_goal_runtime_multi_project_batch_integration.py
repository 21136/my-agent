"""Real Agent batch-to-Goal finalization regression for multi-project acceptance."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import llm_client
from project_mode import create_project
from server import WsBridge, _build_repl, _run_line
from session import Session, create_new
from tests.isolation_helpers import temporary_agent_paths
from tests.test_agent_project_worker_tool import _ParentModel, _REAL_HTTPX_CLIENT


@pytest.mark.parametrize(
    "scenario", ["returned", "failed-batch", "rejected", "no-goal", "goal-persist-failure", "old-gate-rejected", "old-gate-returned", "partial-start", "partial-same-project"],
    ids=["returned", "failed-batch", "scope-rejected", "ordinary-without-goal", "active-goal-persist-failure", "old-gate-rejected", "old-gate-returned", "partial-start", "partial-same-project"],
)
def test_goal_multi_project_gate_is_written_only_at_first_worker_start(monkeypatch, scenario):
    reject_worker = scenario == "failed-batch"
    reject_confirmation = scenario in {"rejected", "old-gate-rejected"}
    old_gate = scenario.startswith("old-gate-")
    disable_goal = scenario == "no-goal"
    fail_goal_persist = scenario == "goal-persist-failure"
    with temporary_agent_paths(copy_tool_dirs=("common/write_text", "common/run_command")) as paths:
        for project_id in ("project-alpha", "project-beta"):
            create_project(paths, project_id, project_template="light")
            project_root = paths.workspace / project_id
            (project_root / "README.md").write_text(f"{project_id} source\n", encoding="utf-8")
        alpha_root = paths.workspace / "project-alpha"
        (alpha_root / "PROJECT.md").write_text(
            "# alpha\n\n## \u9a8c\u6536\u6807\u51c6\n- \u547d\u4ee4\uff1a`python accept.py`\n", encoding="utf-8",
        )
        acceptance_marker = alpha_root / "acceptance-ran.txt"
        (alpha_root / "accept.py").write_text(
            "from pathlib import Path\nPath('acceptance-ran.txt').write_text('ran')\n", encoding="utf-8",
        )
        # No per-project command is authorized by the multi-project batch path.

        session = create_new(paths, conversation_id="20261101-aaaa1111")
        session.meta.turn_mode = "agent"
        session.meta.harness = "desktop"
        session.meta.active_shell = "project"
        session.meta.project_id = "project-alpha"
        session.meta.project_root = "workspace/project-alpha"
        session.goal = "Update project-alpha and project-beta independently."
        session._ordinary_work_intent = "execute"
        session.append_message({"role": "assistant", "content": "prior turn must remain unchanged"})
        session.save()

        if old_gate:
            from goal_runtime import GoalRuntime
            old_runtime = GoalRuntime(Path(session.session_dir))
            old_runtime.ensure_goal(goal_text=session.goal)
            old_runtime.mark_multi_project_unverified(["old-alpha", "old-beta"])

        parent = _ParentModel([
            {"project_id": "project-alpha", "task": "Update alpha.",
             "read_targets": ["README.md"], "write_targets": ["PROJECT.md"]},
            {"project_id": "project-beta", "task": "Update beta.",
             "read_targets": ["README.md"], "write_targets": ["PROJECT.md"]},
        ])
        if scenario == "partial-same-project":
            parent.workers.append({"project_id": "project-alpha", "task": "Blocked alpha.",
                                   "read_targets": ["README.md"], "write_targets": ["PROJECT.md"]})
        events = []
        turn_results = []
        start_marker_snapshots = []
        rejected_batch_authorizations = []
        worker_requests = []

        def emit(event):
            events.append(event)
            if event.get("type") == "activity.update" and event.get("phase") == "started":
                state_path = Path(session.session_dir) / "goal-state.json"
                payload = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
                start_marker_snapshots.append(payload.get("multi_project_unverified"))

        bridge = WsBridge(emit=emit, paths=paths, confirm_timeout=5)
        repl = _build_repl(session, paths, bridge, work_record_controller_factory=lambda *_args: None)
        repl.agent.llm = parent
        original_run_turn = repl.agent.run_turn

        def record_turn_result(*args, **kwargs):
            result = original_run_turn(*args, **kwargs)
            turn_results.append(result)
            return result
        repl.agent.run_turn = record_turn_result
        parent.set_cancel_event(repl.agent.cancel_event)
        if disable_goal:
            import goal_runtime
            monkeypatch.setattr(goal_runtime, "goal_runtime_for_session", lambda *_args, **_kwargs: None)
        if scenario in {"partial-start", "partial-same-project"}:
            from project_worker_host import ProjectWorkerHost
            original_reserved = ProjectWorkerHost._run_reserved

            def reject_one_start(host, parent_session, request, reservation, **kwargs):
                if ((scenario == "partial-start" and request.project_id == "project-beta")
                        or (scenario == "partial-same-project" and request.task == "Blocked alpha.")):
                    kwargs["before_worker_start"] = lambda *_args: False
                return original_reserved(host, parent_session, request, reservation, **kwargs)

            monkeypatch.setattr(ProjectWorkerHost, "_run_reserved", reject_one_start)
        if fail_goal_persist:
            from goal_runtime import GoalRuntime
            monkeypatch.setattr(
                GoalRuntime, "mark_multi_project_unverified",
                lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("synthetic goal-state persistence failure")),
            )

        def provider(request: httpx.Request) -> httpx.Response:
            worker_requests.append(request)
            request_body = json.loads(request.content.decode("utf-8"))
            if reject_worker and "project_id is 'project-beta'" in request_body["messages"][0]["content"]:
                raise httpx.ConnectError("synthetic beta worker failure", request=request)
            message = {"role": "assistant", "content": "Worker turn returned; acceptance not run.", "tool_calls": []}
            return httpx.Response(200, request=request, json={
                "model": "gpt-6-luna", "choices": [{"finish_reason": "stop", "message": message}],
            })

        monkeypatch.setenv("OX567_API_KEY", "goal-batch-test-secret")
        monkeypatch.setenv("OX567_BASE_URL", "https://api-cdn.0x567.com")
        monkeypatch.setenv("OX567_MODEL_FLASH", "gpt-6-luna")
        monkeypatch.setattr(llm_client.httpx, "Client", lambda **kwargs: _REAL_HTTPX_CLIENT(
            transport=httpx.MockTransport(provider), **kwargs))

        queued = bridge.lifecycle.enqueue("ordinary")
        bridge.lifecycle_conversation_id = session.conversation_id
        bridge._turn_busy.set()

        async def run_and_confirm_every_gate():
            turn = asyncio.create_task(_run_line(
                repl, bridge,
                "Update project-alpha and project-beta in one independent worker batch.",
                paths, lock_held=True, prestarted_run_id=queued.run_id,
            ))
            deadline = asyncio.get_running_loop().time() + 15
            while not turn.done():
                pending_id = bridge._pending_confirm_id
                if pending_id:
                    prompt = next(event.get("preview", "") for event in events if event.get("request_id") == pending_id)
                    is_batch_authorization = prompt.startswith("PROJECT_WORKER_BATCH_AUTHORIZATION_CONFIRM\n")
                    choice = "n" if reject_confirmation and is_batch_authorization else "y"
                    assert bridge.deliver_confirm(pending_id, choice)
                    if choice == "n":
                        rejected_batch_authorizations.append(pending_id)
                if asyncio.get_running_loop().time() >= deadline:
                    bridge.request_cancel()
                    raise AssertionError("Goal-enabled two-project worker batch timed out")
                await asyncio.sleep(0.005)
            await turn

        asyncio.run(asyncio.wait_for(run_and_confirm_every_gate(), timeout=20))
        assert parent.calls == 2
        batch_rows = [
            json.loads(message["content"])
            for message in session.messages
            if message.get("role") == "tool"
            and json.loads(message.get("content", "{}")).get("tool") == "run_project_workers"
        ]
        assert batch_rows
        batch_result = batch_rows[-1]
        assert any(message.get("role") == "assistant"
                   and message.get("content") == "prior turn must remain unchanged"
                   for message in session.messages)
        assert not acceptance_marker.exists(), "no path may auto-run the PROJECT.md shell command"
        state_path = Path(session.session_dir) / "goal-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else None
        if disable_goal:
            rows = batch_result["data"]["workers"]
            assert {row["project_id"] for row in rows} == {"project-alpha", "project-beta"}
            assert all(row["status"] == "model_turn_finished" for row in rows)
            assert start_marker_snapshots == [None, None]
            assert not (Path(session.session_dir) / "goal-state.json").exists()
            assert not any("\u591a\u9879\u76ee worker \u6279\u6b21\u672a\u9010\u9879\u9a8c\u6536" in (message.get("content") or "")
                           for message in session.messages if message.get("role") == "assistant")
            return
        if fail_goal_persist:
            rows = batch_result["data"]["workers"]
            assert rows and all(row["status"] == "blocked" for row in rows)
            assert state["multi_project_unverified"] is False
            assert not start_marker_snapshots
            assert state["status"] == "active"
            return
        if reject_confirmation:
            assert len(rejected_batch_authorizations) == 1
            assert batch_result["ok"] is False
            assert batch_result["data"] is None
            assert batch_result["error"]["code"] == "permission_denied"
            assert "PROJECT_WORKER_BATCH_AUTHORIZATION_DENIED_OR_EXPIRED" in batch_result["error"]["message"]
            assert not worker_requests
            assert state["multi_project_unverified"] is old_gate
            assert state["multi_project_ids"] == (["old-alpha", "old-beta"] if old_gate else [])
            assert state["status"] == "active"
            if old_gate:
                assert "既有" in turn_results[-1].assistant_text
                assert "仍未逐项验收" in turn_results[-1].assistant_text
                assert "多项目 worker 批次未逐项验收" not in turn_results[-1].assistant_text
            assert turn_results and "\u4efb\u52a1\u72b6\u6001\uff1a\u591a\u9879\u76ee\u6279\u6b21\u672a\u83b7\u5b8c\u6574\u8303\u56f4\u6388\u6743\u6216\u5c1a\u672a\u542f\u52a8" in turn_results[-1].assistant_text
            assert not any("\u5c1a\u672a\u542f\u52a8" in notice for notice in turn_results[-1].notices)
            assert sum("\u5c1a\u672a\u542f\u52a8" in (message.get("content") or "")
                       for message in session.messages if message.get("role") == "assistant") == 1
            done = [event for event in events if event.get("type") == "assistant.done"]
            assert done and done[-1]["text"] == turn_results[-1].assistant_text
            reloaded = Session.load(paths, session.conversation_id)
            reloaded.ensure_messages_loaded()
            assert reloaded.messages[-1]["content"] == turn_results[-1].assistant_text
            raw_log = Path(session.session_dir) / "messages.raw.jsonl"
            raw_records = [json.loads(line) for line in raw_log.read_text(encoding="utf-8").splitlines()]
            assert any(record.get("op") == "rewrite" and any(
                row.get("content") == turn_results[-1].assistant_text for row in record.get("after", [])
            ) for record in raw_records)
            assert not start_marker_snapshots
            assert not any(event.get("type") == "activity.update" and event.get("phase") == "started"
                           for event in events)
            return

        rows = batch_result["data"]["workers"]
        assert {row["project_id"] for row in rows} == {"project-alpha", "project-beta"}
        assert all(row["acceptance_status"] == "not_run" for row in rows)
        failed_rows = [row for row in rows if row["status"] in {"blocked", "failed"}]
        assert bool(failed_rows) is (reject_worker or scenario in {"partial-start", "partial-same-project"})
        if scenario == "partial-start":
            assert len(worker_requests) == 1
            assert [row["project_id"] for row in failed_rows] == ["project-beta"]
            lines = turn_results[-1].assistant_text.splitlines()
            started_line = next(line for line in lines if "project-alpha" in line)
            blocked_line = next(line for line in lines if "project-beta" in line)
            assert "project-beta" not in started_line
            assert "project-alpha" not in blocked_line
        if scenario == "partial-same-project":
            assert len(worker_requests) == 2
            assert [row["project_id"] for row in failed_rows] == ["project-alpha"]
            lines = turn_results[-1].assistant_text.splitlines()
            status_lines = [line for line in lines if "project-alpha" in line]
            assert len(status_lines) == 2
            assert "project-beta" in status_lines[0]
            assert "project-beta" not in status_lines[1]
        warning = "\u4efb\u52a1\u72b6\u6001\uff1a\u591a\u9879\u76ee worker \u6279\u6b21\u672a\u9010\u9879\u9a8c\u6536"
        assert turn_results and warning in turn_results[-1].assistant_text
        assert not any("\u591a\u9879\u76ee worker \u6279\u6b21\u672a\u9010\u9879\u9a8c\u6536" in notice
                       for notice in turn_results[-1].notices)
        assistant_rows = [message for message in session.messages if message.get("role") == "assistant"]
        assert sum(warning in (message.get("content") or "") for message in assistant_rows) == 1
        assert assistant_rows[-1]["content"] == turn_results[-1].assistant_text
        assert "tool_calls" not in assistant_rows[-1]
        done = [event for event in events if event.get("type") == "assistant.done"]
        assert done and done[-1]["text"] == turn_results[-1].assistant_text
        reloaded = Session.load(paths, session.conversation_id)
        reloaded.ensure_messages_loaded()
        assert reloaded.messages[-1]["content"] == turn_results[-1].assistant_text
        raw_log = Path(session.session_dir) / "messages.raw.jsonl"
        raw_records = [json.loads(line) for line in raw_log.read_text(encoding="utf-8").splitlines()]
        assert any(record.get("op") == "rewrite" and any(
            row.get("content") == turn_results[-1].assistant_text for row in record.get("after", [])
        ) for record in raw_records)
        assert state["status"] == "active"
        assert state["multi_project_unverified"] is True
        assert state["multi_project_ids"] == (
            (["old-alpha", "old-beta"] if old_gate else []) + ["project-alpha", "project-beta"]
        )
        assert start_marker_snapshots and all(value is True for value in start_marker_snapshots)
        assert any(event.get("type") == "activity.update" and event.get("phase") == "started"
                   for event in events)
        assert "required_project_ids" not in state
        assert "project_verifications" not in state
        reloaded = __import__("goal_runtime").GoalRuntime(Path(session.session_dir))
        loaded = reloaded.load()
        assert loaded is not None
        # Reloading another runtime object in this same process is not a process
        # restart; an active Goal must remain active while its multi-project gate stays open.
        assert loaded.status == "active"
        assert loaded.pause_reason is None
        assert loaded.multi_project_unverified is True


@pytest.mark.parametrize("first_accepted", [True, False], ids=["started-then-rejected", "rejected-then-started"])
def test_two_batches_in_one_turn_report_started_and_rejected_separately(monkeypatch, first_accepted):
    from llm_client import LLMResponse

    with temporary_agent_paths(copy_tool_dirs=("common/write_text", "common/run_command")) as paths:
        ids = ("project-alpha", "project-beta", "project-gamma", "project-delta")
        for project_id in ids:
            create_project(paths, project_id, project_template="light")
            (paths.workspace / project_id / "README.md").write_text("source\n", encoding="utf-8")
        session = create_new(paths, conversation_id="20261101-bbbb2222")
        session.meta.turn_mode = "agent"
        session.meta.harness = "desktop"
        session.meta.active_shell = "project"
        session.meta.project_id = ids[0]
        session.meta.project_root = "workspace/" + ids[0]
        session.goal = "Update four projects."
        session._ordinary_work_intent = "execute"
        session.save()

        class TwoBatchParent(_ParentModel):
            def chat(self, messages, *, model=None, tools=None, temperature=0.0, stream=None, **kwargs):
                self.calls += 1
                if self.calls <= 2:
                    projects = ids[:2] if self.calls == 1 else ids[2:]
                    workers = [{"project_id": project_id, "task": "Update.",
                                "read_targets": ["README.md"], "write_targets": ["PROJECT.md"]}
                               for project_id in projects]
                    call = {"id": f"batch-{self.calls}", "type": "function", "function": {
                        "name": "run_project_workers", "arguments": json.dumps({"workers": workers})}}
                    return LLMResponse(model="synthetic", content=None, tool_calls=[call],
                                       finish_reason="tool_calls", usage=None, raw={})
                return LLMResponse(model="synthetic", content="Batch results.", tool_calls=[],
                                   finish_reason="stop", usage=None, raw={})

        parent = TwoBatchParent([])
        events, results, requests = [], [], []
        bridge = WsBridge(emit=events.append, paths=paths, confirm_timeout=5)
        repl = _build_repl(session, paths, bridge, work_record_controller_factory=lambda *_: None)
        repl.agent.llm = parent
        parent.set_cancel_event(repl.agent.cancel_event)
        original = repl.agent.run_turn
        def capture(*args, **kwargs):
            result = original(*args, **kwargs)
            results.append(result)
            return result
        repl.agent.run_turn = capture

        def provider(request):
            requests.append(request)
            return httpx.Response(200, request=request, json={"model": "gpt-6-luna", "choices": [{
                "finish_reason": "stop", "message": {"role": "assistant", "content": "Returned", "tool_calls": []}}]})
        monkeypatch.setenv("OX567_API_KEY", "synthetic")
        monkeypatch.setenv("OX567_BASE_URL", "https://api-cdn.0x567.com")
        monkeypatch.setenv("OX567_MODEL_FLASH", "gpt-6-luna")
        monkeypatch.setattr(llm_client.httpx, "Client", lambda **kwargs: _REAL_HTTPX_CLIENT(
            transport=httpx.MockTransport(provider), **kwargs))
        queued = bridge.lifecycle.enqueue("ordinary")
        bridge.lifecycle_conversation_id = session.conversation_id
        bridge._turn_busy.set()

        async def execute():
            task = asyncio.create_task(_run_line(repl, bridge, "Update all four projects independently.",
                                                 paths, lock_held=True, prestarted_run_id=queued.run_id))
            authorizations = 0
            deadline = asyncio.get_running_loop().time() + 15
            while not task.done():
                pending = bridge._pending_confirm_id
                if pending:
                    preview = next(e.get("preview", "") for e in events if e.get("request_id") == pending)
                    if preview.startswith("PROJECT_WORKER_BATCH_AUTHORIZATION_CONFIRM\n"):
                        authorizations += 1
                        accepted = first_accepted if authorizations == 1 else not first_accepted
                        choice = "y" if accepted else "n"
                    else:
                        choice = "y"
                    assert bridge.deliver_confirm(pending, choice)
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.005)
            await task
            assert authorizations == 2
        asyncio.run(asyncio.wait_for(execute(), timeout=20))
        assert len(requests) == 2
        accepted_ids, refused_ids = (ids[:2], ids[2:]) if first_accepted else (ids[2:], ids[:2])
        text = results[-1].assistant_text
        assert "多项目 worker 批次未逐项验收" in text
        assert "未获完整范围授权或尚未启动" in text
        started_line = next(line for line in text.splitlines() if "多项目 worker 批次未逐项验收" in line)
        refused_line = next(line for line in text.splitlines() if "未获完整范围授权或尚未启动" in line)
        assert all(project_id in started_line and project_id not in refused_line for project_id in accepted_ids)
        assert all(project_id in refused_line and project_id not in started_line for project_id in refused_ids)
        state = json.loads((Path(session.session_dir) / "goal-state.json").read_text(encoding="utf-8"))
        assert state["multi_project_unverified"] is True
        assert set(state["multi_project_ids"]) == set(accepted_ids)
        assert next(e["text"] for e in events if e.get("type") == "assistant.done") == text
        loaded = Session.load(paths, session.conversation_id)
        loaded.ensure_messages_loaded()
        assert loaded.messages[-1]["content"] == text
