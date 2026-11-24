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
