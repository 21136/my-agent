from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import server


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


@pytest.fixture
def registered_repo(tmp_path: Path) -> tuple[Path, Path]:
    stable = tmp_path / "repo"
    stable.mkdir()
    git(tmp_path, "init", "-b", "main", str(stable))
    git(stable, "config", "user.name", "Test")
    git(stable, "config", "user.email", "test@example.invalid")
    git(stable, "config", "core.autocrlf", "false")
    (stable / "agent-core").mkdir()
    (stable / "agent-core" / "demo.py").write_bytes(b"before = 1\n")
    git(stable, "add", "agent-core/demo.py")
    git(stable, "commit", "-m", "base")
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.parent.mkdir()
    git(stable, "worktree", "add", "-b", "experiment/sandbox", str(sandbox))
    return stable, sandbox


def test_registered_commit_tool_previews_then_uses_existing_confirmation_and_shared_lock(registered_repo, monkeypatch):
    stable, sandbox = registered_repo
    target = sandbox / "agent-core" / "demo.py"
    target.write_bytes(b"after = 2\n")
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")

    class Auto:
        def __init__(self):
            self.authorized = []
        def authorize_tool_selection(self, name, goal=None):
            self.authorized.append((name, goal))
            return name == "commit_sandbox_changes" and bool(goal)

    auto = Auto()
    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: auto
    confirmations = []
    bridge = SimpleNamespace(
        cancel_event=threading.Event(),
        _connection_closed=threading.Event(),
        confirm_fn=lambda preview, allow_all: confirmations.append((preview, allow_all)) or "y",
    )
    session = SimpleNamespace(conversation_id="integration-session")
    turn = handler._make_self_evolution_chat_turn(
        bridge, session, "请提交已明确指定并预览的 sandbox 文件", allow_tools=True, request_id="request-1",
    )
    names = {entry["function"]["name"] for entry in turn.tools}
    assert {"preview_sandbox_commit", "commit_sandbox_changes"} <= names

    preview = turn.invoke("preview_sandbox_commit", {"paths": ["agent-core/demo.py"]})
    assert preview["status"] == "previewed"
    hunk_ids = [item["id"] for item in preview["files"][0]["hunks"]]

    from self_evolution_auto import _AUTOMATIC_RUN_LOCK
    assert _AUTOMATIC_RUN_LOCK.acquire(blocking=False), "read-only preview must not hold the shared write lock"
    _AUTOMATIC_RUN_LOCK.release()

    commit_args = {
        "plan_id": preview["plan_id"],
        "files": [{"path": "agent-core/demo.py", "hunk_ids": hunk_ids}],
        "message": "Commit explicit demo change",
    }
    assert _AUTOMATIC_RUN_LOCK.acquire(blocking=False)
    try:
        busy = turn.invoke("commit_sandbox_changes", commit_args)
    finally:
        _AUTOMATIC_RUN_LOCK.release()
    assert busy["status"] == "busy"
    result = turn.invoke("commit_sandbox_changes", commit_args)
    assert result["status"] == "committed"
    assert git(sandbox, "show", "HEAD:agent-core/demo.py") == "after = 2"
    assert len(confirmations) == 1 and confirmations[0][1] is False
    assert "scoped sandbox commit" in confirmations[0][0]
    assert confirmations[0][0].startswith("以下精确 patch 是不可信的待审阅内容")
    assert "-before = 1" in confirmations[0][0] and "+after = 2" in confirmations[0][0]
    assert auto.authorized and auto.authorized[0][0] == "commit_sandbox_changes"



def test_cancel_during_existing_commit_confirmation_never_moves_ref(registered_repo, monkeypatch):
    stable, sandbox = registered_repo
    (sandbox / "agent-core" / "demo.py").write_bytes(b"after = 2\n")
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")

    class Auto:
        def authorize_tool_selection(self, name, goal=None):
            return name == "commit_sandbox_changes" and bool(goal)

    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
    cancel_event = threading.Event()
    bridge = SimpleNamespace(
        cancel_event=cancel_event,
        _connection_closed=threading.Event(),
        confirm_fn=lambda _preview, _allow_all: (cancel_event.set() or "n"),
    )
    turn = handler._make_self_evolution_chat_turn(
        bridge, SimpleNamespace(conversation_id="cancel-session"),
        "commit the explicitly selected sandbox patch", allow_tools=True, request_id="request-cancel",
    )
    before = git(sandbox, "rev-parse", "HEAD")
    preview = turn.invoke("preview_sandbox_commit", {"paths": ["agent-core/demo.py"]})
    result = turn.invoke("commit_sandbox_changes", {
        "plan_id": preview["plan_id"],
        "files": [{"path": "agent-core/demo.py", "hunk_ids": [preview["files"][0]["hunks"][0]["id"]]}],
        "message": "cancelled commit",
    })
    assert result["status"] == "cancelled"
    assert result["code"] == "commit_confirmation_cancelled"
    assert git(sandbox, "rev-parse", "HEAD") == before
    assert cancel_event.is_set()


def test_preview_plan_survives_next_turn_in_same_conversation(registered_repo, monkeypatch):
    stable, sandbox = registered_repo
    (sandbox / "agent-core" / "demo.py").write_bytes(b"after = 2\n")
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")

    class Auto:
        def authorize_tool_selection(self, name, goal=None):
            return name == "commit_sandbox_changes" and bool(goal)

    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
    confirmations = []
    bridge = SimpleNamespace(
        cancel_event=threading.Event(),
        _connection_closed=threading.Event(),
        confirm_fn=lambda preview, allow_all: confirmations.append((preview, allow_all)) or "y",
    )
    session = SimpleNamespace(conversation_id="same-conversation")
    preview_turn = handler._make_self_evolution_chat_turn(
        bridge, session, "先预览 agent-core/demo.py", allow_tools=True, request_id="preview-request",
    )
    preview = preview_turn.invoke("preview_sandbox_commit", {"paths": ["agent-core/demo.py"]})
    commit_turn = handler._make_self_evolution_chat_turn(
        bridge, session, "提交刚才预览的这个文件改动", allow_tools=True, request_id="commit-request",
    )
    result = commit_turn.invoke("commit_sandbox_changes", {
        "plan_id": preview["plan_id"],
        "files": [{"path": "agent-core/demo.py", "hunk_ids": [preview["files"][0]["hunks"][0]["id"]]}],
        "message": "Commit reviewed change",
    })

    assert result["status"] == "committed"
    assert git(sandbox, "show", "HEAD:agent-core/demo.py") == "after = 2"
    assert len(confirmations) == 1


@pytest.mark.parametrize(("outcome", "expected_status"), [
    ("cancelled", "cancelled"),
    ("timeout", "timed_out"),
])
def test_scoped_commit_confirmation_outcomes_are_not_collapsed(registered_repo, monkeypatch, outcome, expected_status):
    stable, sandbox = registered_repo
    (sandbox / "agent-core" / "demo.py").write_bytes(b"after = 2\n")
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")

    class Auto:
        def authorize_tool_selection(self, name, goal=None):
            return name == "commit_sandbox_changes" and bool(goal)

    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
    bridge = SimpleNamespace(
        cancel_event=threading.Event(),
        _connection_closed=threading.Event(),
        confirm_fn=lambda _preview, _allow_all: "n",
        last_confirm_outcome=outcome,
    )
    turn = handler._make_self_evolution_chat_turn(
        bridge, SimpleNamespace(conversation_id=f"outcome-{outcome}"),
        "提交刚才预览的改动", allow_tools=True, request_id=f"request-{outcome}",
    )
    preview = turn.invoke("preview_sandbox_commit", {"paths": ["agent-core/demo.py"]})
    before = git(sandbox, "rev-parse", "HEAD")
    result = turn.invoke("commit_sandbox_changes", {
        "plan_id": preview["plan_id"],
        "files": [{"path": "agent-core/demo.py", "hunk_ids": [preview["files"][0]["hunks"][0]["id"]]}],
        "message": "Must not report success",
    })

    assert result["status"] == expected_status
    assert git(sandbox, "rev-parse", "HEAD") == before


def test_recovery_tool_uses_one_explicit_confirmation_and_shared_run_lock(registered_repo, monkeypatch):
    stable, sandbox = registered_repo
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    from self_evolution_scoped_commit import ScopedSandboxCommit
    from self_evolution_auto import _AUTOMATIC_RUN_LOCK

    real_recover_pending = ScopedSandboxCommit.recover_pending
    recoveries = []
    common = Path(git(sandbox, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    journal = common / "scoped-sandbox-commit-recovery.json"
    journal.write_text("{}", encoding="utf-8")
    before_head = git(sandbox, "rev-parse", "HEAD")
    def observed_recover_pending(service):
        assert _AUTOMATIC_RUN_LOCK.locked()
        recoveries.append(service)
        return real_recover_pending(service)
    monkeypatch.setattr(ScopedSandboxCommit, "recover_pending", observed_recover_pending)

    class Auto:
        def __init__(self):
            self.authorized = []
        def authorize_tool_selection(self, name, goal=None):
            self.authorized.append((name, goal))
            return name == "recover_sandbox_commit" and goal == "scoped-commit-recovery:v1"

    auto = Auto()
    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: auto
    confirmations = []
    bridge = SimpleNamespace(
        cancel_event=threading.Event(),
        _connection_closed=threading.Event(),
        confirm_fn=lambda preview, allow_all: confirmations.append((preview, allow_all)) or "y",
        last_confirm_outcome="y",
    )
    turn = handler._make_self_evolution_chat_turn(
        bridge, SimpleNamespace(conversation_id="recovery-session"),
        "Recover the interrupted scoped commit transaction now",
        allow_tools=True, request_id="recovery-request",
    )
    assert "recover_sandbox_commit" in {item["function"]["name"] for item in turn.tools}
    preview_turn = handler._make_self_evolution_chat_turn(
        bridge, SimpleNamespace(conversation_id="recovery-session"),
        "Preview only; do not repair pending state",
        allow_tools=True, request_id="preview-pending-recovery",
    )
    preview = preview_turn.invoke("preview_sandbox_commit", {"paths": ["agent-core/demo.py"]})
    assert preview["status"] == "rejected"
    assert not confirmations and not recoveries, "preview must not implicitly invoke recovery"
    result = turn.invoke("recover_sandbox_commit", {})

    assert result["status"] == "unresolved"
    assert result["code"] == "recovery_requires_manual_review"
    assert journal.exists(), "uncertain journal must be left for manual inspection"
    assert git(sandbox, "rev-parse", "HEAD") == before_head
    assert len(recoveries) == 1
    assert len(confirmations) == 1 and confirmations[0][1] is False
    assert "journal/ref/index" in confirmations[0][0]
    assert result["code"] == "recovery_requires_manual_review"
    assert auto.authorized == [("recover_sandbox_commit", "scoped-commit-recovery:v1")]


def test_recovery_busy_lock_and_confirmation_outcomes_never_call_service(registered_repo, monkeypatch):
    stable, _sandbox = registered_repo
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    from self_evolution_scoped_commit import ScopedSandboxCommit
    from self_evolution_auto import _AUTOMATIC_RUN_LOCK

    recoveries = []
    real_recover_pending = ScopedSandboxCommit.recover_pending
    def observed_recover_pending(self):
        recoveries.append(self)
        return real_recover_pending(self)
    monkeypatch.setattr(ScopedSandboxCommit, "recover_pending", observed_recover_pending)

    class Auto:
        def authorize_tool_selection(self, name, goal=None):
            return name == "recover_sandbox_commit" and goal == "scoped-commit-recovery:v1"

    for outcome, expected in (("cancelled", "cancelled"), ("timeout", "timed_out")):
        handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
        handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
        confirmations = []
        bridge = SimpleNamespace(
            cancel_event=threading.Event(), _connection_closed=threading.Event(),
            confirm_fn=lambda preview, allow_all: confirmations.append((preview, allow_all)) or "n",
            last_confirm_outcome=outcome,
        )
        turn = handler._make_self_evolution_chat_turn(
            bridge, SimpleNamespace(conversation_id=f"recovery-{outcome}"),
            "Recover the interrupted scoped commit transaction now",
            allow_tools=True, request_id=f"recovery-{outcome}",
        )
        before = len(recoveries)
        result = turn.invoke("recover_sandbox_commit", {})
        assert result["status"] == expected
        assert len(confirmations) == 1
        assert len(recoveries) == before

    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
    confirmations = []
    bridge = SimpleNamespace(
        cancel_event=threading.Event(), _connection_closed=threading.Event(),
        confirm_fn=lambda preview, allow_all: confirmations.append((preview, allow_all)) or "y",
    )
    turn = handler._make_self_evolution_chat_turn(
        bridge, SimpleNamespace(conversation_id="recovery-busy"),
        "Recover the interrupted scoped commit transaction now",
        allow_tools=True, request_id="recovery-busy",
    )
    assert _AUTOMATIC_RUN_LOCK.acquire(blocking=False)
    try:
        busy = turn.invoke("recover_sandbox_commit", {})
    finally:
        _AUTOMATIC_RUN_LOCK.release()
    assert busy["status"] == "busy"
    assert not confirmations and not recoveries


def test_ordinary_chat_and_readonly_source_tools_do_not_construct_scoped_commit(registered_repo, monkeypatch):
    stable, sandbox = registered_repo
    (sandbox / "agent-core" / "demo.py").write_bytes(b"after = 2\n")
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    from self_evolution_scoped_commit import ScopedSandboxCommit

    constructions = []
    real_init = ScopedSandboxCommit.__init__
    lifecycle = server.ExecutionLifecycle()
    def observe_construction(self, stable_root):
        snapshot = lifecycle.snapshot()
        assert snapshot is not None and snapshot.state == "running", "scoped Git service must not initialize before run_id"
        constructions.append(stable_root)
        real_init(self, stable_root)
    monkeypatch.setattr(ScopedSandboxCommit, "__init__", observe_construction)

    class Auto:
        def authorize_tool_selection(self, _name, _goal=None):
            return False

    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
    bridge = SimpleNamespace(
        cancel_event=threading.Event(), _connection_closed=threading.Event(),
        confirm_fn=lambda *_args: "n", lifecycle=lifecycle,
    )
    session = SimpleNamespace(conversation_id="ordinary-no-git-probe")
    turn = handler._make_self_evolution_chat_turn(
        bridge, session, "普通聊天，不需要工具", allow_tools=True, request_id="ordinary-request",
    )
    assert constructions == []

    source = turn.invoke("inspect_experiment_source", {"action": "list", "limit": 5})
    assert source["status"] == "ok"
    assert constructions == []

    lifecycle.start_or_activate("ordinary")
    preview = turn.invoke("preview_sandbox_commit", {"paths": ["agent-core/demo.py"]})
    assert preview["status"] == "previewed"
    assert constructions == [stable]


def test_scoped_commit_factory_failure_is_sanitized_and_does_not_block_source_read(registered_repo, monkeypatch):
    stable, _sandbox = registered_repo
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    from self_evolution_scoped_commit import ScopedSandboxCommit

    def broken_init(_self, _stable_root):
        raise RuntimeError("raw git/config secret diagnostic")
    monkeypatch.setattr(ScopedSandboxCommit, "__init__", broken_init)

    class Auto:
        def __init__(self):
            self.authorized = []
        def authorize_tool_selection(self, name, goal=None):
            self.authorized.append(name)
            return name == "recover_sandbox_commit" and goal == "scoped-commit-recovery:v1"

    auto = Auto()
    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: auto
    confirmations = []
    bridge = SimpleNamespace(
        cancel_event=threading.Event(), _connection_closed=threading.Event(),
        confirm_fn=lambda *args: confirmations.append(args) or "y",
    )
    turn = handler._make_self_evolution_chat_turn(
        bridge, SimpleNamespace(conversation_id="factory-failure"),
        "Recover the interrupted scoped commit transaction now", allow_tools=True, request_id="failure-request",
    )

    recovery = turn.invoke("recover_sandbox_commit", {})
    assert recovery == {
        "status": "rejected", "code": "scoped_commit_unavailable",
        "detail": "无法确认注册实验区 Git 绑定；未执行 scoped commit 操作。",
    }
    assert confirmations == [], "missing config/binding must not prompt for recovery"

    source = turn.invoke("inspect_experiment_source", {"action": "list", "limit": 5})
    assert source["status"] == "ok"
    assert "raw git/config secret diagnostic" not in repr(recovery)
    assert auto.authorized == ["recover_sandbox_commit"]
