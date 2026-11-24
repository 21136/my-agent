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
            return json.dumps({"action": self.action, "question": "", "sync_kind": None,
                               "target_id": self.selected_id})

    auto = Auto()
    handler = server.WsSessionHandler(paths, self_evolution_auto=auto, self_evolution_auto_stable_launcher=True)
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    result = {"status": "passed", "detail": "2 项定向回归通过。",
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
