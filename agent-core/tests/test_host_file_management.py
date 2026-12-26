from __future__ import annotations

import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from tests.isolation_helpers import temporary_agent_paths
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry

TOOL_DIRS = (
    "common/create_file",
    "common/append_file",
    "common/rename_entry",
    "common/file_info",
    "common/create_directory",
)
TOOL_NAMES = {"create_file", "append_file", "rename_entry", "file_info", "create_directory"}


def _executor(paths, root: Path, *, read: bool = True, write: bool = True):
    scope = empty_host_scope()
    add_host_root(paths, scope, host_id="desktop", directory=root, label="Desktop", read=read, write=write)
    save_host_scope(paths, scope)
    confirmations = []
    executor = ToolExecutor(
        registry=ToolRegistry.load(paths),
        session=ExecutorSession(allowed_evolved=set(TOOL_NAMES)),
        confirm_fn=lambda preview, allow: confirmations.append((preview, allow)) or "y",
    )
    return executor, confirmations


def _run(executor, tool: str, arguments: dict):
    return executor.run("run_evolved", {"tool_name": tool, "arguments": arguments})


def test_host_file_management_creates_appends_renames_and_inspects_through_real_executor():
    with temporary_agent_paths(copy_tool_dirs=TOOL_DIRS) as paths, tempfile.TemporaryDirectory() as td:
        desktop = Path(td) / "desktop"
        desktop.mkdir()
        executor, confirmations = _executor(paths, desktop)

        created = _run(executor, "create_file", {"path": "host:desktop/notes.txt", "content": "第一行\n"})
        assert created.ok, created.error
        assert (desktop / "notes.txt").read_text(encoding="utf-8") == "第一行\n"

        empty = _run(executor, "create_file", {"path": "host:desktop/empty.txt"})
        assert empty.ok, empty.error
        assert (desktop / "empty.txt").read_bytes() == b""

        appended = _run(executor, "append_file", {"path": "host:desktop/notes.txt", "content": "第二行\n"})
        assert appended.ok, appended.error
        assert (desktop / "notes.txt").read_text(encoding="utf-8") == "第一行\n第二行\n"

        renamed = _run(executor, "rename_entry", {"path": "host:desktop/notes.txt", "new_name": "renamed.txt"})
        assert renamed.ok, renamed.error
        assert not (desktop / "notes.txt").exists()
        assert (desktop / "renamed.txt").read_text(encoding="utf-8") == "第一行\n第二行\n"

        info = _run(executor, "file_info", {"path": "host:desktop/renamed.txt"})
        assert info.ok, info.error
        assert isinstance(info.data, dict) and info.data
        assert len(confirmations) >= 4


def test_host_file_management_creates_nested_directories_and_rejects_unsafe_or_conflicting_paths():
    with temporary_agent_paths(copy_tool_dirs=TOOL_DIRS) as paths, tempfile.TemporaryDirectory() as td:
        desktop = Path(td) / "desktop"
        desktop.mkdir()
        executor, _ = _executor(paths, desktop)

        nested = _run(executor, "create_directory", {"path": "host:desktop/a/b/c", "parents": True})
        assert nested.ok, nested.error
        assert (desktop / "a/b/c").is_dir()

        (desktop / "keep.txt").write_text("original", encoding="utf-8")
        (desktop / "taken.txt").write_text("destination", encoding="utf-8")
        bad_calls = [
            ("create_file", {"path": "host:desktop/keep.txt", "content": "overwrite"}),
            ("append_file", {"path": "host:desktop/missing.txt", "content": "no parent"}),
            ("rename_entry", {"path": "host:desktop/keep.txt", "new_name": "../escape.txt"}),
            ("rename_entry", {"path": "host:desktop/keep.txt", "new_name": "taken.txt"}),
            ("rename_entry", {"path": "host:desktop/keep.txt", "new_name": "subdir/other.txt"}),
            ("file_info", {"path": "host:desktop/missing.txt"}),
            ("create_file", {"path": "host:desktop/../outside.txt", "content": "blocked"}),
            ("create_directory", {"path": "host:desktop/NUL", "parents": True}),
        ]
        for tool, arguments in bad_calls:
            result = _run(executor, tool, arguments)
            assert not result.ok, (tool, arguments, result.data)
        assert (desktop / "keep.txt").read_text(encoding="utf-8") == "original"
        assert (desktop / "taken.txt").read_text(encoding="utf-8") == "destination"
        assert not (Path(td) / "outside.txt").exists()


def test_host_file_management_respects_read_only_scope_and_revocation():
    with temporary_agent_paths(copy_tool_dirs=TOOL_DIRS) as paths, tempfile.TemporaryDirectory() as td:
        desktop = Path(td) / "desktop"
        desktop.mkdir()
        (desktop / "readme.txt").write_text("safe", encoding="utf-8")
        executor, _ = _executor(paths, desktop, read=True, write=False)

        info = _run(executor, "file_info", {"path": "host:desktop/readme.txt"})
        assert info.ok, info.error
        for tool, arguments in [
            ("create_file", {"path": "host:desktop/new.txt", "content": "blocked"}),
            ("append_file", {"path": "host:desktop/readme.txt", "content": "blocked"}),
            ("rename_entry", {"path": "host:desktop/readme.txt", "new_name": "renamed.txt"}),
            ("create_directory", {"path": "host:desktop/new-dir", "parents": True}),
        ]:
            result = _run(executor, tool, arguments)
            assert not result.ok, (tool, arguments, result.data)
        assert (desktop / "readme.txt").read_text(encoding="utf-8") == "safe"
        assert not (desktop / "new.txt").exists()
        assert not (desktop / "renamed.txt").exists()
        assert not (desktop / "new-dir").exists()

        save_host_scope(paths, empty_host_scope())
        revoked = _run(executor, "file_info", {"path": "host:desktop/readme.txt"})
        assert not revoked.ok
        assert (desktop / "readme.txt").read_text(encoding="utf-8") == "safe"


def test_managed_preview_and_file_formats():
    with temporary_agent_paths(copy_tool_dirs=TOOL_DIRS) as paths, tempfile.TemporaryDirectory() as td:
        root = Path(td)
        executor, _ = _executor(paths, root)
        args = {"path": "host:desktop/草稿.md", "content": "正文", "dry_run": True}
        preview = _run(executor, "create_file", args)
        assert preview.ok and preview.data["dry_run"] and not (root / "草稿.md").exists()
        assert not _run(executor, "create_file", {"path": "host:desktop/报告.docx"}).ok
        (root / "binary.txt").write_bytes(b"\xff")
        assert not _run(executor, "append_file", {"path": "host:desktop/binary.txt", "content": "x"}).ok
        assert (root / "binary.txt").read_bytes() == b"\xff"
        (root / "old").mkdir()
        assert _run(executor, "rename_entry", {"path": "host:desktop/old", "new_name": "new"}).ok
        assert (root / "new").is_dir() and not (root / "old").exists()
