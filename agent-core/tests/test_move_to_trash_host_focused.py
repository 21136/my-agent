from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
ROOT = CORE.parent
sys.path.insert(0, str(CORE))

from host_scope import HostRoot, HostScopeConfig
from paths import AgentPaths

spec = importlib.util.spec_from_file_location(
    "move_to_trash_host_tests", ROOT / "evolve/tools/common/move_to_trash/main.py"
)
assert spec and spec.loader
trash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trash)


@pytest.fixture
def setup_host(tmp_path, monkeypatch):
    agent = tmp_path / "agent"
    host = tmp_path / "host"
    agent.mkdir()
    host.mkdir()
    paths = AgentPaths(agent, agent / "workspace", agent / "data", agent / "evolve")
    config = HostScopeConfig(host_roots=[HostRoot("desktop", host, "fixture", "2026-01-01", True, True)])
    monkeypatch.setattr(AgentPaths, "discover", classmethod(lambda cls, **kw: paths))
    monkeypatch.setattr("host_scope.load_host_scope", lambda paths: config)
    return paths, host, config


def test_authorized_host_dry_run_is_explicit_and_has_no_side_effect(setup_host):
    _, host, _ = setup_host
    source = host / "example.txt"
    source.write_text("fixture", encoding="utf-8")
    result = trash.run_trash({"path": "host:desktop/example.txt", "dry_run": True})
    assert result["ok"] and result["dry_run"]
    assert result["path"] == "host:desktop/example.txt"
    assert result["disposal"] in {"windows_recycle_bin", "controlled_recoverable_move"}
    assert source.read_text(encoding="utf-8") == "fixture"
    assert list(host.iterdir()) == [source]


def test_read_only_host_fails_as_host_authorization_not_os_permission(setup_host):
    _, host, config = setup_host
    (host / "example.txt").write_text("fixture", encoding="utf-8")
    config.host_roots[0] = HostRoot("desktop", host, "fixture", "2026-01-01", True, False)
    result = trash.run_trash({"path": "host:desktop/example.txt", "dry_run": True})
    assert not result["ok"]
    assert result["code"] == "host_scope_permission_denied"
    assert "not writable" in result["error"]


def test_host_root_itself_is_never_a_trash_target(setup_host):
    _, host, _ = setup_host
    result = trash.run_trash({"path": "host:desktop/", "dry_run": True})
    assert not result["ok"]
    assert host.is_dir()


def test_host_denylist_is_not_bypassed(setup_host):
    _, host, config = setup_host
    (host / "private.txt").write_text("fixture", encoding="utf-8")
    config.deny_globs = ["private.txt"]
    result = trash.run_trash({"path": "host:desktop/private.txt", "dry_run": True})
    assert not result["ok"]
    assert result["code"] == "host_scope_path_denied"


def test_agent_root_preview_remains_compatible(setup_host):
    paths, _, _ = setup_host
    (paths.agent_root / "sample.txt").write_text("fixture", encoding="utf-8")
    result = trash.run_trash({"path": "sample.txt", "dry_run": True})
    assert result["ok"] and result["dry_run"]
    assert result["path"] == "sample.txt"
    assert result["trash_path"] == "_trash/sample.txt"
    assert (paths.agent_root / "sample.txt").is_file()


def test_host_file_move_and_collision_are_recoverable(setup_host):
    _, host, _ = setup_host
    source = host / "example.txt"
    source.write_text("original", encoding="utf-8")
    old = host / ".my-agent-trash" / "example.txt"
    old.parent.mkdir()
    old.write_text("older", encoding="utf-8")
    result = trash.run_trash({"path": "host:desktop/example.txt"})
    assert result["ok"], result
    assert result["disposal"] == "controlled_recoverable_move"
    assert result["trash_path"].startswith("host:desktop/.my-agent-trash/")
    destination = host / result["trash_path"].split("host:desktop/", 1)[1]
    assert destination.read_text(encoding="utf-8") == "original"
    assert old.read_text(encoding="utf-8") == "older"
    assert not source.exists()


def test_host_directory_with_readonly_git_is_moved_without_traversal(setup_host):
    import stat
    _, host, _ = setup_host
    source = host / "project"
    git = source / ".git"
    git.mkdir(parents=True)
    item = git / "object"
    item.write_text("fixture", encoding="utf-8")
    item.chmod(stat.S_IREAD)
    try:
        result = trash.run_trash({"path": "host:desktop/project"})
        assert result["ok"], result
        moved = host / result["trash_path"].split("host:desktop/", 1)[1]
        assert (moved / ".git" / "object").read_text(encoding="utf-8") == "fixture"
        assert not source.exists()
    finally:
        for candidate in (item, *host.glob(".my-agent-trash/*/.git/object")):
            if candidate.exists():
                candidate.chmod(stat.S_IWRITE | stat.S_IREAD)


def test_trash_and_its_contents_cannot_be_trashed(setup_host):
    _, host, _ = setup_host
    directory = host / ".my-agent-trash"
    directory.mkdir()
    (directory / "item").write_text("fixture", encoding="utf-8")
    for path in ("host:desktop/.my-agent-trash", "host:desktop/.my-agent-trash/item"):
        result = trash.run_trash({"path": path, "dry_run": True})
        assert not result["ok"], result
    assert (directory / "item").exists()


def test_failure_to_rename_never_falls_back_to_copy(setup_host, monkeypatch):
    import errno
    _, host, _ = setup_host
    source = host / "example.txt"
    source.write_text("fixture", encoding="utf-8")
    def fail_rename(*args, **kwargs):
        raise OSError(errno.EXDEV, "cross-device simulated")
    monkeypatch.setattr("os.rename", fail_rename)
    result = trash.run_trash({"path": "host:desktop/example.txt"})
    assert not result["ok"] and "cross-device simulated" in result["error"]
    assert source.read_text(encoding="utf-8") == "fixture"
    assert not list((host / ".my-agent-trash").iterdir())


def test_trash_destination_cannot_be_redirected_by_junction(setup_host, tmp_path):
    import subprocess
    _, host, _ = setup_host
    outside = tmp_path / "outside"
    outside.mkdir()
    source = host / "example.txt"
    source.write_text("fixture", encoding="utf-8")
    link = host / ".my-agent-trash"
    completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    if completed.returncode:
        pytest.skip("junction creation unavailable")
    try:
        for dry in (True, False):
            result = trash.run_trash({"path": "host:desktop/example.txt", "dry_run": dry})
            assert not result["ok"], result
        assert source.exists() and list(outside.iterdir()) == []
    finally:
        link.rmdir()


def test_source_junction_cannot_escape_host(setup_host, tmp_path):
    import subprocess
    _, host, _ = setup_host
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "item").write_text("fixture", encoding="utf-8")
    link = host / "redirect"
    completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    if completed.returncode:
        pytest.skip("junction creation unavailable")
    try:
        result = trash.run_trash({"path": "host:desktop/redirect/item", "dry_run": True})
        assert not result["ok"]
        assert (outside / "item").exists()
    finally:
        link.rmdir()


def test_creation_failure_reports_error_without_moving(setup_host, monkeypatch):
    _, host, _ = setup_host
    source = host / "example.txt"
    source.write_text("fixture", encoding="utf-8")
    original = Path.mkdir
    def fail_trash(self, *args, **kwargs):
        if self.name == ".my-agent-trash":
            raise PermissionError("fixture mkdir denied")
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", fail_trash)
    result = trash.run_trash({"path": "host:desktop/example.txt"})
    assert not result["ok"] and "fixture mkdir denied" in result["error"]
    assert source.exists()


def test_destination_denylist_is_enforced(setup_host):
    _, host, config = setup_host
    (host / "item").write_text("fixture", encoding="utf-8")
    config.deny_globs = [".my-agent-trash", ".my-agent-trash/**"]
    result = trash.run_trash({"path": "host:desktop/item", "dry_run": True})
    assert not result["ok"] and result["code"] == "host_scope_path_denied"
    assert (host / "item").exists()


def test_host_trash_dir_override_is_not_silently_ignored(setup_host):
    _, host, _ = setup_host
    (host / "item").write_text("fixture", encoding="utf-8")
    result = trash.run_trash({"path": "host:desktop/item", "trash_dir": "elsewhere", "dry_run": True})
    assert not result["ok"] and "trash_dir" in result["error"]


def test_collision_at_rename_never_overwrites(setup_host, monkeypatch):
    import os
    _, host, _ = setup_host
    source = host / "example.txt"
    source.write_text("source", encoding="utf-8")
    original = os.rename
    def competing_rename(src, dest):
        Path(dest).write_text("competitor", encoding="utf-8")
        return original(src, dest)
    monkeypatch.setattr(os, "rename", competing_rename)
    result = trash.run_trash({"path": "host:desktop/example.txt"})
    assert not result["ok"]
    assert source.read_text(encoding="utf-8") == "source"
    assert (host / ".my-agent-trash" / "example.txt").read_text(encoding="utf-8") == "competitor"


def test_link_inside_root_cannot_redirect_source(setup_host):
    import subprocess
    _, host, _ = setup_host
    folder = host / "actual"
    folder.mkdir()
    (folder / "item").write_text("fixture", encoding="utf-8")
    link = host / "redirect"
    completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(folder)], capture_output=True)
    if completed.returncode:
        pytest.skip("junction creation unavailable")
    try:
        result = trash.run_trash({"path": "host:desktop/redirect/item", "dry_run": True})
        assert not result["ok"] and "junction" in result["error"]
        assert (folder / "item").exists()
    finally:
        link.rmdir()


def test_manifest_exposes_host_and_dry_run_schema():
    import tomllib
    manifest = tomllib.loads((ROOT / "evolve/tools/common/move_to_trash/tool.toml").read_text(encoding="utf-8"))
    assert manifest["schema"]["input"]["properties"]["dry_run"]["type"] == "boolean"
    assert ".my-agent-trash" in manifest["tool"]["description"]
    assert "不是系统回收站" in manifest["tool"]["description"]


def test_evolved_subprocess_preview_and_move_use_isolated_host(tmp_path):
    import json
    import os
    import shutil
    import subprocess
    from host_scope import add_host_root, empty_host_scope, save_host_scope

    agent = tmp_path / "isolated-agent"
    tool_dir = agent / "evolve/tools/common/move_to_trash"
    tool_dir.mkdir(parents=True)
    (agent / "evolve/_index.core.toml").write_text('[[topic]]\nid = "common"\n', encoding="utf-8")
    (agent / "data").mkdir()
    shutil.copy2(ROOT / "evolve/tools/common/move_to_trash/main.py", tool_dir / "main.py")
    host = tmp_path / "isolated-host"
    host.mkdir()
    source = host / "fixture.txt"
    source.write_text("synthetic", encoding="utf-8")
    paths = AgentPaths.from_root(agent)
    config = empty_host_scope()
    add_host_root(paths, config, host_id="desktop", directory=host, label="fixture", read=True, write=True)
    save_host_scope(paths, config)
    env = os.environ.copy()
    env.update(MY_AGENT_ROOT=str(agent), PYTHONPATH=str(CORE), PYTHONDONTWRITEBYTECODE="1")
    def call(dry):
        result = subprocess.run([sys.executable, "-B", str(tool_dir / "main.py")],
                                input=json.dumps({"path": "host:desktop/fixture.txt", "dry_run": dry}),
                                text=True, capture_output=True, encoding="utf-8", env=env, timeout=20)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    preview = call(True)
    assert preview["ok"] and preview["dry_run"] and source.exists()
    result = call(False)
    assert result["ok"] and result["disposal"] == "controlled_recoverable_move"
    assert not source.exists()
    assert (host / result["trash_path"].split("host:desktop/", 1)[1]).read_text(encoding="utf-8") == "synthetic"


def test_host_executor_confirm_not_bypassed_by_workspace_approval():
    from tools.registry import ToolRegistry
    from tools.executor import ToolExecutor, ExecutorSession

    registry = ToolRegistry.load(AgentPaths.from_root(ROOT))
    builtin = registry.get_builtin("run_evolved")
    evolved = registry.get_evolved("move_to_trash")
    assert builtin and evolved
    executor = ToolExecutor(registry=registry, session=ExecutorSession(workspace_evolved_approved=True))
    args = {"tool_name": "move_to_trash", "arguments": {"path": "host:desktop/fixture.txt"}}
    assert executor._needs_confirm(builtin, evolved, args, tool_name="run_evolved")
    assert executor._ordinary_confirm_is_destructive(builtin, evolved, args, tool_name="run_evolved")


def test_unsupported_platform_is_explicit_after_authorization(setup_host, monkeypatch):
    import os
    from types import SimpleNamespace
    _, host, config = setup_host
    (host / "item").write_text("fixture", encoding="utf-8")
    monkeypatch.setattr(trash, "os", SimpleNamespace(name="posix", path=os.path, rename=os.rename))
    config.host_roots[0] = HostRoot("desktop", host, "fixture", "2026-01-01", True, False)
    denied = trash.run_trash({"path": "host:desktop/item", "dry_run": True})
    assert denied["code"] == "host_scope_permission_denied"
    config.host_roots[0] = HostRoot("desktop", host, "fixture", "2026-01-01", True, True)
    unsupported = trash.run_trash({"path": "host:desktop/item", "dry_run": True})
    assert unsupported["code"] == "unsupported_platform"
    assert (host / "item").is_file()


def test_agent_root_live_move_unchanged(setup_host):
    paths, _, _ = setup_host
    source = paths.agent_root / "old.txt"
    source.write_text("fixture", encoding="utf-8")
    result = trash.run_trash({"path": "old.txt"})
    assert result["ok"] and result["trash_path"] == "_trash/old.txt"
    assert not source.exists()
    assert (paths.agent_root / "_trash/old.txt").read_text(encoding="utf-8") == "fixture"


def test_host_missing_unknown_and_invalid_dry_run_have_clear_errors(setup_host):
    _, host, _ = setup_host
    (host / "item").write_text("fixture", encoding="utf-8")
    unknown = trash.run_trash({"path": "host:unknown/item", "dry_run": True})
    assert not unknown["ok"] and unknown["code"] == "host_root_not_found"
    missing = trash.run_trash({"path": "host:desktop/missing", "dry_run": True})
    assert not missing["ok"] and missing["code"] == "filesystem_error"
    invalid = trash.run_trash({"path": "host:desktop/item", "dry_run": "false"})
    assert not invalid["ok"] and invalid["code"] == "validation_error"
    assert (host / "item").exists()
