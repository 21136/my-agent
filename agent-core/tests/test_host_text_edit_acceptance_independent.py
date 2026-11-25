from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path
from threading import Event

import pytest

CORE = Path(__file__).resolve().parents[1]
REPO = CORE.parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from paths import AgentPaths
from tools.builtin import read_file
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry
from host_scope import HostPathDeniedError
from host_text import normalize_host_path_arg, resolve_host_text_path

PATCH_TOOL = REPO / "evolve" / "tools" / "coding" / "patch_file"


@pytest.fixture
def host_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Build a disposable agent and host root; never access personal files."""
    agent_root = tmp_path / "agent"
    host_root = tmp_path / "registered-host"
    agent_root.mkdir()
    host_root.mkdir()
    (agent_root / "evolve" / "tools" / "coding").mkdir(parents=True)
    (agent_root / "evolve" / "_index.toml").write_text("", encoding="utf-8")
    shutil.copytree(PATCH_TOOL, agent_root / "evolve" / "tools" / "coding" / "patch_file")

    paths = AgentPaths.from_root(agent_root)
    paths.data.mkdir(parents=True, exist_ok=True)
    config = empty_host_scope()
    add_host_root(paths, config, host_id="docs", directory=host_root, label="Test docs", read=True, write=True)
    save_host_scope(paths, config)
    monkeypatch.setenv("MY_AGENT_ROOT", str(agent_root))
    return paths, host_root


def _executor(paths: AgentPaths, *, answer: str = "y", cancel_event: Event | None = None):
    prompts: list[tuple[str, bool]] = []

    def confirm(preview: str, allow_all: bool) -> str:
        prompts.append((preview, allow_all))
        return answer

    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"patch_file"})
    return ToolExecutor(
        registry=registry,
        session=session,
        confirm_fn=confirm,
        cancel_event=cancel_event,
    ), prompts


def _patch_args(path: str, *, find: str, replacement: str, base_hash: str | None = None):
    inner = {"path": path, "find": find, "replacement": replacement}
    if base_hash is not None:
        inner["base_hash"] = base_hash
    return {"tool_name": "patch_file", "arguments": inner, "dry_run": False}


def test_executor_reads_host_file_then_confirms_and_applies_patch(host_workspace):
    paths, host = host_workspace
    target = host / "notes.txt"
    original = b"alpha\r\nold\r\nomega\r\n"
    target.write_bytes(original)
    executor, prompts = _executor(paths)

    read = executor.run("read_file", {"path": "host:docs/notes.txt"})
    assert read.ok
    assert not prompts  # host reads are ordinary, non-confirming tool calls
    base_hash = read.data["base_hash"]
    assert base_hash == hashlib.sha256(original).hexdigest()
    patched = executor.run("run_evolved", _patch_args("host:docs/notes.txt", find="old", replacement="new", base_hash=base_hash))

    assert patched.ok
    assert len(prompts) == 1
    assert prompts[0][1] is False
    assert "notes.txt" in prompts[0][0]
    assert str(target) in prompts[0][0]
    assert target.read_bytes() == b"alpha\r\nnew\r\nomega\r\n"
    assert patched.data["result_hash"] == hashlib.sha256(target.read_bytes()).hexdigest()


def test_executor_rejection_leaves_host_file_unchanged(host_workspace):
    paths, host = host_workspace
    target = host / "reject.txt"
    original = b"before\n"
    target.write_bytes(original)
    executor, prompts = _executor(paths, answer="n")

    read = read_file.run({"path": "host:docs/reject.txt"}, paths=paths)
    assert read.ok
    result = executor.run("run_evolved", _patch_args("host:docs/reject.txt", find="before", replacement="after", base_hash=read.data["base_hash"]))

    assert not result.ok
    assert len(prompts) == 1
    assert target.read_bytes() == original


def test_executor_cancellation_before_confirmation_does_not_write(host_workspace):
    paths, host = host_workspace
    target = host / "cancel.txt"
    original = b"before\n"
    target.write_bytes(original)
    cancelled = Event()
    cancelled.set()
    executor, prompts = _executor(paths, cancel_event=cancelled)

    result = executor.run("run_evolved", _patch_args("host:docs/cancel.txt", find="before", replacement="after"))

    assert not result.ok
    assert not prompts
    assert target.read_bytes() == original


def test_host_path_requires_registered_writable_root_and_rejects_sensitive_files(host_workspace):
    paths, host = host_workspace
    secret = host / ".ssh" / "id_rsa"
    secret.parent.mkdir()
    secret.write_text("do-not-read", encoding="utf-8")

    with pytest.raises(HostPathDeniedError):
        resolve_host_text_path(paths, "host:docs/.ssh/id_rsa", write=True)
    with pytest.raises(PermissionError):
        resolve_host_text_path(paths, "host:missing/file.txt", write=True)


def test_absolute_host_path_must_map_to_exactly_one_writable_root(host_workspace):
    paths, host = host_workspace
    nested = host / "nested"
    nested.mkdir()
    from host_scope import add_host_root, load_host_scope

    config = load_host_scope(paths)
    add_host_root(paths, config, host_id="nested", directory=nested, label="Nested", read=True, write=True)
    save_host_scope(paths, config)

    with pytest.raises(PermissionError, match="exactly one"):
        normalize_host_path_arg(paths, str(nested / "file.txt"), write=True)


def test_utf8_bom_with_explicit_utf8_sig_round_trips_through_executor(host_workspace):
    paths, host = host_workspace
    target = host / "utf8-bom.txt"
    original = b"\xef\xbb\xbffirst\r\nold\r\nlast\r\n"
    target.write_bytes(original)
    read = read_file.run({"path": "host:docs/utf8-bom.txt", "encoding": "utf-8-sig"}, paths=paths)
    assert read.ok
    assert read.data["encoding"] == "utf-8-sig"
    executor, _ = _executor(paths)

    result = executor.run("run_evolved", _patch_args("host:docs/utf8-bom.txt", find="old", replacement="new", base_hash=read.data["base_hash"]))

    assert result.ok
    assert target.read_bytes() == b"\xef\xbb\xbffirst\r\nnew\r\nlast\r\n"


def test_utf16_bom_text_with_zero_bytes_is_readable_and_patchable(host_workspace):
    paths, host = host_workspace
    target = host / "utf16.txt"
    original = b"\xff\xfe" + "第一行\r\n旧\r\n末行\r\n".encode("utf-16-le")
    target.write_bytes(original)
    read = read_file.run({"path": "host:docs/utf16.txt"}, paths=paths)
    assert read.ok, read.error
    executor, _ = _executor(paths)

    result = executor.run("run_evolved", _patch_args("host:docs/utf16.txt", find="旧", replacement="新", base_hash=read.data["base_hash"]))

    assert result.ok
    assert target.read_bytes() == b"\xff\xfe" + "第一行\r\n新\r\n末行\r\n".encode("utf-16-le")


def test_patch_preserves_mixed_newlines_on_unmodified_lines(host_workspace):
    paths, host = host_workspace
    target = host / "mixed-newlines.txt"
    original = b"crlf-one\r\nlf-two\nold\r\nlf-four\n"
    target.write_bytes(original)
    read = read_file.run({"path": "host:docs/mixed-newlines.txt"}, paths=paths)
    assert read.ok
    executor, _ = _executor(paths)

    result = executor.run("run_evolved", _patch_args("host:docs/mixed-newlines.txt", find="old", replacement="new", base_hash=read.data["base_hash"]))

    assert result.ok, result.error
    assert target.read_bytes() == b"crlf-one\r\nlf-two\nnew\r\nlf-four\n"


def test_successful_host_patch_updates_file_mtime(host_workspace):
    paths, host = host_workspace
    target = host / "mtime.txt"
    target.write_bytes(b"before\n")
    old_ns = 946684800_000_000_000
    import os
    os.utime(target, ns=(old_ns, old_ns))
    read = read_file.run({"path": "host:docs/mtime.txt"}, paths=paths)
    assert read.ok
    executor, _ = _executor(paths)

    result = executor.run("run_evolved", _patch_args("host:docs/mtime.txt", find="before", replacement="after", base_hash=read.data["base_hash"]))

    assert result.ok
    assert target.stat().st_mtime_ns > old_ns


def test_confirmation_time_file_change_is_not_overwritten(host_workspace):
    paths, host = host_workspace
    target = host / "concurrent.txt"
    target.write_bytes(b"before\n")
    read_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"patch_file"})

    def edit_while_confirming(_preview: str, _allow_all: bool) -> str:
        target.write_bytes(b"external edit\n")
        return "y"

    executor = ToolExecutor(registry=registry, session=session, confirm_fn=edit_while_confirming)
    result = executor.run("run_evolved", _patch_args("host:docs/concurrent.txt", find="before", replacement="agent edit", base_hash=read_hash))

    assert not result.ok
    assert target.read_bytes() == b"external edit\n"


def test_read_only_root_cannot_be_patched(host_workspace):
    paths, host = host_workspace
    from host_scope import HostRoot, load_host_scope, save_host_scope

    target = host / "readonly.txt"
    target.write_bytes(b"before\n")
    config = load_host_scope(paths)
    root = config.host_by_id("docs")
    config.host_roots[0] = HostRoot(root.id, root.path, root.label, root.added_at, read=True, write=False)
    save_host_scope(paths, config)
    executor, prompts = _executor(paths)

    result = executor.run("run_evolved", _patch_args("host:docs/readonly.txt", find="before", replacement="after"))

    assert not result.ok
    assert not prompts
    assert target.read_bytes() == b"before\n"



def test_patch_file_is_registered_as_an_active_coding_tool(host_workspace):
    paths, _host = host_workspace
    tool = ToolRegistry.load(paths).get_evolved("patch_file")

    assert tool is not None
    assert tool.status == "active"
    assert tool.scope == "coding"
    assert tool.policy.confirm is True
    assert tool.policy.allow_approve_all is False


def test_host_patch_refuses_stale_read_hash_without_confirmation(host_workspace):
    paths, host = host_workspace
    target = host / "stale.txt"
    target.write_bytes(b"changed outside agent\n")
    executor, prompts = _executor(paths)

    result = executor.run("run_evolved", _patch_args(
        "host:docs/stale.txt", find="changed", replacement="patched", base_hash="0" * 64,
    ))

    assert not result.ok
    assert not prompts
    assert target.read_bytes() == b"changed outside agent\n"


def test_duplicate_anchor_is_rejected_without_modifying_file(host_workspace):
    paths, host = host_workspace
    target = host / "duplicate.txt"
    original = b"repeat\nrepeat\n"
    target.write_bytes(original)
    read = read_file.run({"path": "host:docs/duplicate.txt"}, paths=paths)
    assert read.ok
    executor, _ = _executor(paths)

    result = executor.run("run_evolved", _patch_args(
        "host:docs/duplicate.txt", find="repeat", replacement="unique", base_hash=read.data["base_hash"],
    ))

    assert not result.ok
    assert target.read_bytes() == original


def test_utf8_bom_and_explicit_utf8_sig_are_accepted(host_workspace):
    paths, host = host_workspace
    target = host / "explicit-utf8-sig.txt"
    original = b"\xef\xbb\xbffirst\nold\n"
    target.write_bytes(original)

    read = read_file.run({"path": "host:docs/explicit-utf8-sig.txt", "encoding": "utf-8-sig"}, paths=paths)

    assert read.ok, read.error
    assert read.data["content"] == "first\nold\n"
    assert read.data["encoding"] == "utf-8-sig"
    assert read.data["base_hash"] == hashlib.sha256(original).hexdigest()


def test_absolute_paths_outside_authorized_root_are_rejected(host_workspace, tmp_path):
    paths, _host = host_workspace
    outside = tmp_path / "unregistered.txt"
    outside.write_text("not in scope", encoding="utf-8")

    with pytest.raises(PermissionError, match="exactly one"):
        normalize_host_path_arg(paths, str(outside), write=True)


def test_failed_host_write_reports_outcome_uncertainty_without_claiming_success(host_workspace, monkeypatch):
    paths, host = host_workspace
    target = host / "uncertain.txt"
    target.write_bytes(b"before\n")
    read = read_file.run({"path": "host:docs/uncertain.txt"}, paths=paths)
    assert read.ok
    import host_text

    original_replace = host_text.atomic_replace_bytes

    def replace_then_raise(path, data):
        original_replace(path, data)
        raise OSError("injected post-replace failure")

    monkeypatch.setattr(host_text, "atomic_replace_bytes", replace_then_raise)
    executor, _ = _executor(paths)

    result = executor.run("run_evolved", _patch_args(
        "host:docs/uncertain.txt", find="before", replacement="after", base_hash=read.data["base_hash"],
    ))

    assert not result.ok
    assert target.read_bytes() == b"after\n"
    assert result.error.details["write_state"] == "unknown"
    assert result.error.details.get("applied") is None


def test_host_symlink_target_is_rejected_without_confirmation(host_workspace):
    paths, host = host_workspace
    outside = host / "outside.txt"
    outside.write_bytes(b"protected\n")
    link = host / "link.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable in this environment")
    executor, prompts = _executor(paths)

    result = executor.run("run_evolved", _patch_args("host:docs/link.txt", find="protected", replacement="changed"))

    assert not result.ok
    assert not prompts
    assert outside.read_bytes() == b"protected\n"


def test_cancel_during_confirmation_prevents_host_patch(host_workspace):
    paths, host = host_workspace
    target = host / "cancel-during-confirm.txt"
    original = b"before\n"
    target.write_bytes(original)
    cancelled = Event()
    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"patch_file"})

    def cancel_while_prompt_is_open(_preview: str, _allow_all: bool) -> str:
        cancelled.set()
        return "y"

    executor = ToolExecutor(registry=registry, session=session, confirm_fn=cancel_while_prompt_is_open, cancel_event=cancelled)
    result = executor.run("run_evolved", _patch_args("host:docs/cancel-during-confirm.txt", find="before", replacement="after"))

    assert not result.ok
    assert target.read_bytes() == original
