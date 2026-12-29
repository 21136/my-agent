from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sys
from types import ModuleType
import uuid

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import server
from self_evolution_preview_receipts import PreviewReceiptStore
from session import Session, SessionMeta


@pytest.fixture
def preview_chat(monkeypatch, tmp_path):
    stable = tmp_path / "repo"
    sandbox = stable / ".worktrees" / "sandbox"
    src = sandbox / "agent-core" / "calculator.py"
    src.parent.mkdir(parents=True)
    (stable / "agent-core").mkdir()
    stable_source = stable / "agent-core" / "calculator.py"
    before, after = b"answer = 0\n", b"answer = 42\n"
    stable_source.write_bytes(before)
    src.write_bytes(after)
    removed = sandbox / "agent-core" / "obsolete.py"
    paths = server.AgentPaths(agent_root=sandbox, workspace=sandbox / "workspace",
                              data=sandbox / "data", evolve=sandbox / "evolve")
    paths.workspace.mkdir()
    session_id = "20261124-c0dec018"
    session = Session(session_id, paths.data / "sessions" / session_id, "",
                      SessionMeta(phase="S4", turn_mode="agent", llm_model="fixture"), [], paths)
    session.save()
    store = PreviewReceiptStore(paths.data / "self-evolution-preview", sandbox)
    receipt = store.record(session_id, "修正计算结果", {
        "agent-core/calculator.py": (before, after),
        "agent-core/obsolete.py": (b"obsolete = True\n", None),
    })
    events, runs, classifications = [], [], []
    bridge = server.WsBridge(emit=events.append, paths=paths)

    class Auto:
        action = "test"
        selected_id = receipt.receipt_id

        def _complete(self, messages, model):
            payload = json.loads(messages[-1]["content"])
            classifications.append(payload)
            # Test-result follow-ups have a separate structured classification
            # context. Bind the fake model to that context instead of reusing the
            # preview receipt ID from the initial "test" classification.
            test_results = payload.get("test_results")
            if isinstance(test_results, list) and payload["latest_user_turn"] != "去测试":
                action = "test_result"
                selected_id = test_results[0].get("id", "") if test_results else ""
            else:
                action = self.action
                selected_id = self.selected_id
            return json.dumps({"action": action, "question": "", "sync_kind": None,
                               "target_id": selected_id})

    auto = Auto()
    handler = server.WsSessionHandler(paths, self_evolution_auto=auto, self_evolution_auto_stable_launcher=True)
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    result = {"status": "passed", "detail": "2 项定向回归通过。",
              "passed_count": 2, "failed_count": 0, "failed_cases": [],
              "tests": ["agent-core/tests/test_calculator.py"]}

    def run(root, changes, *, cancelled):
        assert root == stable and not cancelled()
        runs.append(changes)
        return result.copy()

    # Mock only the isolation runner; the receipt, handler, semantic parser,
    # workflow and chat lifecycle are the real implementations.
    runner = ModuleType("self_evolution_preview_test")
    runner.run_preview_tests = run
    monkeypatch.setitem(sys.modules, "self_evolution_preview_test", runner)
    return locals()


def test_plain_followup_dispatches_only_the_bound_receipt_and_reports_tool_evidence(preview_chat):
    f = preview_chat
    repl = server._build_repl(f["session"], f["paths"], f["bridge"])
    request_id = str(uuid.uuid4())
    message = {"type": "user.message", "text": "去测试", "request_id": request_id,
               "session_id": f["session"].conversation_id}
    asyncio.run(f["handler"]._handle_incoming(message, repl, f["bridge"]))
    assert len(f["classifications"]) == 1
    assert f["classifications"][0]["latest_user_turn"] == "去测试"
    assert f["runs"] == [{"agent-core/calculator.py": hashlib.sha256(f["after"]).hexdigest(),
                           "agent-core/obsolete.py": None}]
    assert any(e.get("type") == "user.message.persisted" and e.get("request_id") == request_id
               for e in f["events"])
    reply = f["session"].messages[-1]["content"]
    assert "通过" in reply and "test_calculator.py" in reply and "未合入" in reply
    assert f["src"].read_bytes() == f["after"] and not f["removed"].exists()
    assert f["stable_source"].read_bytes() == f["before"]
    assert f["store"].list_recent(f["session_id"]) == (f["receipt"],)


def _prepare(f, text="测一下刚刚改的", *, allowed=True):
    turn = f["handler"]._make_self_evolution_chat_turn(
        f["bridge"], f["session"], text, allow_tools=allowed, request_id=str(uuid.uuid4()),
    )
    return turn.prepare([]) if turn.prepare else turn


def test_final_report_retests_new_revision_after_review_write(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    after = b"answer = 43\n"

    def dispatch(_root, name, arguments, *, cancelled):
        assert not cancelled()
        if name == "inspect_experiment_source":
            return {"status": "ok", "content": "answer = 42"}
        f["src"].write_bytes(after)
        return {"status": "ok", "sha256": hashlib.sha256(after).hexdigest()}

    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", dispatch)
    from llm_client import HOST_INTERNAL_METADATA_KEY
    from self_evolution_preview_test_evidence import make_evidence

    earlier = make_evidence(f["receipt"], f["result"])
    f["session"].append_message_durable({
        "role": "assistant", "content": "evidence for the old revision",
        HOST_INTERNAL_METADATA_KEY: {"preview_test": earlier},
    })
    turn = f["handler"]._make_self_evolution_chat_turn(
        f["bridge"], f["session"], "revise the existing preview", allow_tools=True,
        request_id=str(uuid.uuid4()),
    ).prepare(f["session"].messages)
    assert turn.completion_check is not None
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})
    turn.invoke("edit_experiment_source", {
        "action": "replace", "path": "agent-core/calculator.py",
        "expected_sha256": hashlib.sha256(f["after"]).hexdigest(), "content": after.decode(),
    })

    hint = turn.completion_check()
    assert f["runs"] == []
    assert "复核" in hint or "检查" in hint
    assert callable(turn.completion_report)
    note = turn.completion_report()

    assert len(f["runs"]) == 1
    assert f["runs"][0] == {
        "agent-core/calculator.py": hashlib.sha256(after).hexdigest(),
        "agent-core/obsolete.py": None,
    }
    assert turn.preview_test_evidence["receipt_id"] == f["receipt"].receipt_id
    assert turn.preview_test_evidence["revision"]
    assert "定向回归通过" in note
    assert f["stable_source"].read_bytes() == f["before"]
    assert not f["removed"].exists()


def test_preview_completion_reuses_same_session_receipt_revision_evidence(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools
    from llm_client import HOST_INTERNAL_METADATA_KEY
    from self_evolution_preview_test_evidence import make_evidence

    f = preview_chat
    saved = make_evidence(f["receipt"], f["result"])
    f["session"].append_message_durable({
        "role": "assistant", "content": "prior host test evidence",
        HOST_INTERNAL_METADATA_KEY: {"preview_test": saved},
    })
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))

    def dispatch(_root, name, arguments, *, cancelled):
        assert not cancelled()
        if name == "inspect_experiment_source":
            return {"status": "ok", "content": "answer = 42"}
        return {"status": "ok", "sha256": hashlib.sha256(f["after"]).hexdigest()}

    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", dispatch)
    turn = f["handler"]._make_self_evolution_chat_turn(
        f["bridge"], f["session"], "revise the existing preview", allow_tools=True,
        request_id=str(uuid.uuid4()),
    ).prepare(f["session"].messages)
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})
    turn.invoke("edit_experiment_source", {
        "action": "replace", "path": "agent-core/calculator.py",
        "expected_sha256": hashlib.sha256(f["after"]).hexdigest(), "content": f["after"].decode(),
    })

    hint = turn.completion_check()
    assert f["runs"] == []
    assert callable(turn.completion_report)
    note = turn.completion_report()

    assert f["runs"] == []
    assert not turn.preview_test_evidence
    assert "\u672a\u91cd\u590d\u8fd0\u884c" in note


def test_noop_revise_runs_only_after_reading_a_current_receipt_owned_file(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "answer = 42",
    })
    turn = _prepare(f, "review the existing preview")
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})

    report = turn.completion_report()

    assert len(f["runs"]) == 1
    assert turn.preview_test_evidence["receipt_id"] == f["receipt"].receipt_id
    assert "\u5b9a\u5411\u56de\u5f52\u901a\u8fc7" in report


@pytest.mark.parametrize("path,drifted,expected_runs", [
    ("agent-core/other_feature.py", False, 0),
    ("agent-core/calculator.py", True, 0),
])
def test_noop_revise_requires_exact_owned_read_and_current_receipt(
    preview_chat, monkeypatch, path, drifted, expected_runs,
):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "synthetic source read",
    })
    turn = _prepare(f, "review the existing preview")
    turn.invoke("inspect_experiment_source", {"action": "read", "path": path})
    if drifted:
        f["src"].write_bytes(b"concurrent source drift\n")

    report = turn.completion_report()

    assert len(f["runs"]) == expected_runs
    if drifted:
        assert "\u4e0d\u4e00\u81f4" in report
    else:
        assert "\u672a\u8bfb\u53d6\u5f53\u524d revise \u56de\u6267\u62e5\u6709\u7684\u6587\u4ef6" in report


def test_blocked_final_report_uses_neutral_validation_wording(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    f["result"].clear()
    f["result"].update(status="blocked", detail="No matching regression.", unmatched_paths=["agent-core/calculator.py"])
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "answer = 42",
    })
    turn = _prepare(f, "review the existing preview")
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})

    report = turn.completion_report()

    assert len(f["runs"]) == 1
    assert turn.preview_test_evidence["status"] == "blocked"
    assert "\u5bbf\u4e3b\u5bf9\u5f53\u524d\u56de\u6267\u7684\u5b9a\u5411\u9a8c\u8bc1\u8bb0\u5f55" in report
    assert "\u672a\u8fd0\u884c\u5b8c\u6574" in report
    assert "\u5df2\u8fd0\u884c\u9694\u79bb\u5b9a\u5411\u9a8c\u8bc1" not in report


def test_cancelled_final_report_does_not_claim_verification_ran(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "answer = 42",
    })
    turn = _prepare(f, "review the existing preview")
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})
    f["bridge"].cancel_event.set()

    report = turn.completion_report()

    assert f["runs"] == []
    assert "\u53d6\u6d88" in report
    assert "\u5df2\u8fd0\u884c\u9694\u79bb\u5b9a\u5411\u9a8c\u8bc1" not in report


def test_explicit_no_test_request_suppresses_final_report_and_clears_pending_evidence(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools
    from ordinary_auto_verification import requests_no_automatic_tests

    f = preview_chat
    text = "Revise the existing preview; do not run tests."
    assert requests_no_automatic_tests(text)
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "answer = 42",
    })
    turn = f["handler"]._make_self_evolution_chat_turn(
        f["bridge"], f["session"], text, allow_tools=True, request_id=str(uuid.uuid4()),
    ).prepare(f["session"].messages)
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})
    turn.preview_test_evidence["stale"] = "must be cleared"

    report = turn.completion_report()

    assert f["runs"] == []
    assert not turn.preview_test_evidence
    assert "\u7528\u6237\u660e\u786e\u8981\u6c42\u4e0d\u8dd1\u6d4b\u8bd5" in report


def test_fresh_noop_preview_without_its_own_receipt_does_not_scan(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="preview", target_id="", sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "answer = 42",
    })
    turn = _prepare(f, "inspect before a fresh preview")
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})

    report = turn.completion_report()

    assert f["runs"] == []
    assert not turn.preview_test_evidence
    assert report and "\u672a\u626b\u63cf" in report


def test_blocked_prior_evidence_is_retried_for_bound_noop_revise(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools
    from llm_client import HOST_INTERNAL_METADATA_KEY
    from self_evolution_preview_test_evidence import make_evidence

    f = preview_chat
    f["result"].update(status="blocked", detail="No matching regression.")
    blocked = make_evidence(f["receipt"], f["result"])
    f["result"].update(status="passed", detail="Targeted tests passed.")
    f["session"].append_message_durable({
        "role": "assistant", "content": "previous blocked evidence",
        HOST_INTERNAL_METADATA_KEY: {"preview_test": blocked},
    })
    monkeypatch.setattr(self_evolution_intent, "classify_evolution_turn", lambda *_a, **_k: SimpleNamespace(
        action="revise", target_id=f["receipt"].receipt_id, sync_kind=None, question="",
    ))
    monkeypatch.setattr(self_evolution_source_tools, "dispatch_source_tool", lambda *_a, **_k: {
        "status": "ok", "content": "answer = 42",
    })
    turn = f["handler"]._make_self_evolution_chat_turn(
        f["bridge"], f["session"], "fix the existing preview", allow_tools=True,
        request_id=str(uuid.uuid4()),
    ).prepare(f["session"].messages)
    turn.invoke("inspect_experiment_source", {"action": "read", "path": "agent-core/calculator.py"})

    report = turn.completion_report()

    assert len(f["runs"]) == 1
    assert turn.preview_test_evidence["status"] == "passed"
    assert "\u901a\u8fc7" in report


def test_test_intent_fails_closed_if_receipt_file_drifted(preview_chat):
    f = preview_chat
    f["src"].write_bytes(b"answer = 7\n")
    turn = _prepare(f)
    assert not f["runs"] and not turn.tools
    assert "变化" in turn.reply and "未" in turn.reply


def test_test_intent_without_matching_session_receipt_does_not_scan_worktree(preview_chat):
    f = preview_chat
    f["session"].conversation_id = "20261124-c0dec019"
    f["auto"].selected_id = ""
    turn = _prepare(f)
    assert not f["runs"] and not turn.tools
    assert "改动" in turn.reply and turn.reply.endswith("？")


def test_read_only_turn_never_dispatches_preview_tests(preview_chat):
    turn = _prepare(preview_chat, allowed=False)
    assert not turn.tools and not preview_chat["runs"] and not preview_chat["classifications"]


@pytest.mark.parametrize("status,label", [("failed", "失败"), ("blocked", "未运行"), ("cancelled", "取消")])
def test_only_reports_pass_when_runner_provides_a_pass_receipt(preview_chat, status, label):
    f = preview_chat
    f["result"].clear()
    f["result"].update(status=status, detail="固定验证环境的状态。")
    turn = _prepare(f)
    assert len(f["runs"]) == 1 and not turn.tools
    assert label in turn.reply and "通过" not in turn.reply


def test_test_report_names_changed_files_without_matching_regression(preview_chat):
    f = preview_chat
    f["result"].clear()
    f["result"].update(status="blocked", unmatched_paths=["agent-core/obsolete.py"])
    turn = _prepare(f)
    assert "未运行" in turn.reply
    assert "没有匹配到回归测试" in turn.reply and "obsolete.py" in turn.reply


def test_preview_becoming_stale_during_verification_does_not_report_pass(preview_chat):
    f = preview_chat
    runner = sys.modules["self_evolution_preview_test"]
    original = runner.run_preview_tests

    def run(*args, **kwargs):
        result = original(*args, **kwargs)
        f["src"].write_bytes(b"answer = 9\n")  # concurrent editor, not the verifier
        return result

    runner.run_preview_tests = run
    turn = _prepare(f)
    assert "测试期间" in turn.reply and "不代表当前预览" in turn.reply and "通过" not in turn.reply


def _reload_session(f):
    f["session"] = Session.load(f["paths"], f["session_id"])
    # A real restart also creates a new websocket bridge bound to the reloaded session.
    f["bridge"] = server.WsBridge(emit=f["events"].append, paths=f["paths"])


def _send_chat(f, text):
    repl = server._build_repl(f["session"], f["paths"], f["bridge"])
    message = {"type": "user.message", "text": text, "request_id": str(uuid.uuid4()),
               "session_id": f["session"].conversation_id}
    asyncio.run(f["handler"]._handle_incoming(message, repl, f["bridge"]))


def _saved_preview_test_messages(session):
    return [row for row in session.messages if row.get("role") == "assistant"
            and isinstance(row.get("_host_internal"), dict)
            and isinstance(row["_host_internal"].get("preview_test"), dict)]


def test_test_result_evidence_is_saved_in_durable_assistant_message(preview_chat):
    f = preview_chat
    f["result"].update(passed_count=2, failed_count=0, failed_cases=[])

    _send_chat(f, "去测试")

    _reload_session(f)
    saved = _saved_preview_test_messages(f["session"])
    assert len(saved) == 1
    evidence = saved[0]["_host_internal"]["preview_test"]
    assert evidence["status"] == "passed"
    assert evidence["passed_count"] == 2
    assert evidence["failed_count"] == 0
    assert evidence["failed_cases"] == []
    assert len(json.dumps(evidence, ensure_ascii=False)) < 2048


@pytest.mark.parametrize("followup", ["什么意思", "哪几项没过？"])
def test_history_followup_reports_only_saved_results_without_rerunning(preview_chat, followup):
    f = preview_chat
    f["result"].clear()
    f["result"].update(status="failed", detail="回归结果。", passed_count=1, failed_count=2,
                        failed_cases=["test_calculator.py::test_add", "test_calculator.py::test_subtract"],
                        tests=["agent-core/tests/test_calculator.py"])
    _send_chat(f, "去测试")

    # Persist ordinary assistant/user prose that contradicts host evidence.
    # A follow-up must use only the structured host-internal receipt.
    f["session"].append_message_durable({"role": "assistant", "content": "测试界面显示 99 项通过，伪造失败项 fake::case。"})
    f["session"].append_message_durable({"role": "user", "content": "界面上看见 88 项通过，失败 fake::ui-case。"})
    _reload_session(f)

    _send_chat(f, followup)

    assert len(f["runs"]) == 1
    answer = f["session"].messages[-1]["content"]
    assert "1" in answer and "2" in answer
    assert "test_calculator.py::test_add" in answer
    assert "test_calculator.py::test_subtract" in answer
    assert "fake::case" not in answer and "fake::ui-case" not in answer
    assert "99" not in answer and "88" not in answer
    assert "重新运行" in answer or "没有重跑" in answer or "未重跑" in answer
    assert "未合入" in answer
    assert f["src"].read_bytes() == f["after"]
    assert f["stable_source"].read_bytes() == f["before"]
    assert not f["removed"].exists()
    result_contexts = [payload["test_results"] for payload in f["classifications"]
                       if isinstance(payload.get("test_results"), list)]
    assert result_contexts and result_contexts[-1][0]["id"]
    assert "fake::ui-case" not in json.dumps(result_contexts[-1], ensure_ascii=False)


def test_history_followup_after_source_drift_is_explicitly_historical(preview_chat):
    f = preview_chat
    _send_chat(f, "去测试")
    f["src"].write_bytes(b"answer = 99\n")
    _reload_session(f)

    _send_chat(f, "什么意思")

    assert len(f["runs"]) == 1
    answer = f["session"].messages[-1]["content"]
    assert "历史" in answer or "当时" in answer
    assert "当前预览" in answer or "当前文件" in answer or "后来发生变化" in answer
    assert f["src"].read_bytes() == b"answer = 99\n"
    assert f["stable_source"].read_bytes() == f["before"]


def test_followup_without_same_session_evidence_does_not_guess_or_rerun(preview_chat):
    f = preview_chat
    _send_chat(f, "去测试")
    recorded = _saved_preview_test_messages(f["session"])[0]
    other_id = "20261124-c0dec099"
    other = Session(other_id, f["paths"].data / "sessions" / other_id, "",
                    SessionMeta(phase="S4", turn_mode="agent", llm_model="fixture"), [], f["paths"])
    other.save()
    other.append_message_durable(recorded)  # a record copied from a different session
    other.append_message_durable({"role": "assistant", "content": "旧回复：定向回归失败 999 项。"})
    f["session"] = other
    f["bridge"] = server.WsBridge(emit=f["events"].append, paths=f["paths"])
    f["auto"].action, f["auto"].selected_id = "test_result", ""

    _send_chat(f, "刚才失败的是哪几项？")

    assert len(f["runs"]) == 1
    answer = f["session"].messages[-1]["content"]
    assert "没有可核对" in answer and "不能据此断定过去没跑过" in answer
    assert "999" not in answer and "test_calculator.py" not in answer


def test_explicit_rerun_executes_again_even_when_history_exists(preview_chat):
    f = preview_chat
    _send_chat(f, "去测试")
    _send_chat(f, "去测试")

    assert len(f["runs"]) == 2
    evidence = _saved_preview_test_messages(f["session"])
    assert len(evidence) == 2
    ids = [row["_host_internal"]["preview_test"]["id"] for row in evidence]
    assert ids[0] != ids[1]


def test_noop_repair_auto_test_receipt_survives_reopen_without_extra_model_turn(preview_chat, monkeypatch):
    from types import SimpleNamespace
    from agent import Agent
    from self_evolution_preview_test_evidence import recent_evidence
    from tests.test_agent_semantic_intent_routes import _response, _ScriptedMainModel
    from self_evolution_support import self_evolution_intent
    import self_evolution_source_tools

    f = preview_chat
    monkeypatch.setattr(self_evolution_intent, 'classify_evolution_turn', lambda *_a, **_k: SimpleNamespace(
        action='revise', target_id=f['receipt'].receipt_id, sync_kind=None, question='',
    ))
    monkeypatch.setattr(self_evolution_source_tools, 'dispatch_source_tool', lambda *_a, **_k: {
        'status': 'ok', 'content': 'answer = 42',
    })
    model = _ScriptedMainModel([
        _response(tool='inspect_experiment_source', arguments={'action': 'read', 'path': 'agent-core/calculator.py'}),
        _response(text='The correction is present.'), _response(text='The correction is present; no rewrite.'),
    ])
    agent = Agent.create(f['session'], llm=model, confirm_fn=lambda *_: 'n')
    request = 'Fix the same calculator issue.'
    agent._self_evolution_chat_turn = f['handler']._make_self_evolution_chat_turn(
        f['bridge'], f['session'], request, allow_tools=True, request_id=str(uuid.uuid4()),
    )
    result = agent.run_turn(request)
    assert len(f['runs']) == 1
    assert len(model.calls) == 3
    assert '定向回归通过' in result.assistant_text
    user_messages = [m for m in f['session'].messages if m.get('role') == 'user']
    assert len(user_messages) == 1
    reopened = Session.load(f['paths'], f['session'].conversation_id)
    history_receipts = recent_evidence(reopened.messages, reopened.conversation_id)
    assert history_receipts[0]['receipt_id'] == f['receipt'].receipt_id
    assert history_receipts[0]['status'] == 'passed'


def test_isolated_draft_from_dirty_stable_roundtrip(preview_chat, monkeypatch):
    import subprocess
    import self_evolution_draft as drafts
    f = preview_chat
    stable = f['stable']
    def git(*args):
        subprocess.run(['git', '-C', str(stable), *args], check=True, capture_output=True)
    git('init', '-q')
    git('add', 'agent-core/calculator.py')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c', 'commit.gpgsign=false', 'commit', '-qm', 'base')
    monkeypatch.setattr(drafts, '_registered_sandbox', lambda root: f['sandbox'])
    monkeypatch.setattr(f['bridge'], 'confirm_fn', lambda *_: 'y')
    monkeypatch.setenv('MY_AGENT_SOURCE_DRAFT_ONLY', '1')
    f['stable_source'].write_bytes(b'answer = 19\n')
    extra = stable / 'desktop/src/new.css'
    extra.parent.mkdir(parents=True)
    extra.write_text('a{}')
    (extra.parent / 'password.ts').write_text('excluded')
    turn = _prepare(f, '最新副本：调整计算结果')
    path = 'agent-core/calculator.py'
    read = turn.invoke('inspect_experiment_source', {'action':'read', 'path':path})
    assert read.get('sha256') == hashlib.sha256(b'answer = 19\n').hexdigest(), read
    write = turn.invoke('edit_experiment_source', {'action':'replace','path':path,'expected_sha256':read['sha256'],'content':'answer = 20\n'})
    assert write.get('preview_recorded'), write
    assert '未运行测试' in turn.completion_report()
    receipt = f['store'].list_recent(f['session_id'])[0]
    assert receipt.isolated
    root = drafts.open_draft(stable, receipt.receipt_id)
    assert (root / 'desktop/src/new.css').is_file() and not (root / 'desktop/src/password.ts').exists()
    assert (root / path).read_bytes() == b'answer = 20\n'
    assert f['stable_source'].read_bytes() == b'answer = 19\n' and f['src'].read_bytes() == f['after']
    f['auto'].selected_id = receipt.receipt_id
    assert '源码副本模式' in _prepare(f, '去测试').reply
    assert not f['runs']
    monkeypatch.delenv('MY_AGENT_SOURCE_DRAFT_ONLY')
    def check(root, changes, *, cancelled, draft_id):
        assert draft_id == receipt.receipt_id and changes[path] == hashlib.sha256(b'answer = 20\n').hexdigest()
        return f['run'](root, changes, cancelled=cancelled)
    f['runner'].run_preview_tests = check
    assert _prepare(f, '去测试').reply and len(f['runs']) == 1
    (root / '.ready').write_text('wrong')
    assert '无法建立' in _prepare(f, '去测试').reply and len(f['runs']) == 1


def test_declined_draft_has_no_tools_or_fallback(preview_chat, monkeypatch):
    monkeypatch.setattr(preview_chat['bridge'], 'confirm_fn', lambda *_: 'n')
    turn = _prepare(preview_chat, '最新副本：改标题')
    assert '未授权' in turn.reply
    assert turn.invoke('edit_experiment_source', {})['status'] == 'rejected'
    assert not (preview_chat['stable'] / '.worktrees/evolution-drafts').exists()


def test_local_ui_draft_route_checks_each_revision_and_requires_confirmation(preview_chat, monkeypatch):
    import self_evolution_draft as drafts
    import self_evolution_draft_check as checks
    f = preview_chat
    monkeypatch.setenv('MY_AGENT_SOURCE_DRAFT_ONLY', '1')
    monkeypatch.setattr(drafts, '_registered_sandbox', lambda _: f['sandbox'])
    key = str(uuid.uuid4())
    draft = drafts.draft_path(f['stable'], key, create=True)
    (draft / '.ready').write_text(key)
    name = 'desktop/src/chat.ts'
    src = f['stable'] / name
    dest = draft / name
    src.parent.mkdir(parents=True)
    dest.parent.mkdir(parents=True)
    src.write_bytes(b'old')
    dest.write_bytes(b'new')
    receipts = PreviewReceiptStore(f['paths'].data / 'self-evolution-preview', draft)
    receipts.record(f['session_id'], 'UI', {name:(b'old',b'new')}, receipt_id=key)
    attempts = []
    def run(stable, bound, out, files, cancelled):
        assert bound == draft and files == [name]
        attempts.append(files)
        return len(attempts) > 1, 'local check'
    monkeypatch.setattr(checks, '_run', run)
    prompts = []
    monkeypatch.setattr(f['bridge'], 'confirm_fn', lambda diff, _: prompts.append(diff) or 'n')
    f['auto'].selected_id = key
    f['auto'].action = 'try_ui'
    assert '未打开预览' in _prepare(f, '我想看看改完是什么样子').reply and not attempts
    f['auto'].action = 'test'
    prompts.clear()
    assert '未通过' in _prepare(f, '帮我跑一下看看有没有问题').reply and not prompts
    f['auto'].action = 'promote'
    assert '未确认' in _prepare(f, '就用这个吧').reply and src.read_bytes() == b'old'
    dest.write_bytes(b'changed')
    assert '未确认通过' in _prepare(f, '验证副本').reply and len(attempts) == 2
    dest.write_bytes(b'new')
    assert '-old' in prompts[0] and '+new' in prompts[0]
    monkeypatch.setattr(f['bridge'], 'confirm_fn', lambda *_: 'y')
    assert '已采用' in _prepare(f, '采用副本 '+key).reply and src.read_bytes() == b'new'
    f['auto'].action = 'revert'
    assert '已撤回' in _prepare(f, '我不喜欢，给我换回原来的吧').reply and src.read_bytes() == b'old'
    assert len(attempts) == 3 and not f['runs']
    dest.write_bytes(b'changed')
    assert '还没找到' in _prepare(f, '验证副本').reply and len(attempts) == 3
    assert not _prepare(f, '采用副本', allowed=False).tools
