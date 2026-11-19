from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from self_evolution_sandbox_rebuild import rebuild_sandbox


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture

def repos(tmp_path: Path):
    stable = tmp_path / "repo"
    stable.mkdir()
    git(stable, "init", "-b", "main")
    git(stable, "config", "user.email", "test@example.invalid")
    git(stable, "config", "user.name", "Test")
    git(stable, "config", "core.autocrlf", "false")
    (stable / "agent-core").mkdir()
    (stable / "agent-core" / "app.py").write_text("stable\n", encoding="utf-8")
    (stable / "agent-core" / "gone.py").write_text("remove me\n", encoding="utf-8")
    (stable / "data").mkdir()
    (stable / "data" / "state.json").write_text("stable-private\n", encoding="utf-8")
    (stable / "agent-core" / "settings.json").write_text("stable-config\n", encoding="utf-8")
    git(stable, "add", "agent-core/app.py", "agent-core/gone.py", "data/state.json", "agent-core/settings.json")
    git(stable, "commit", "-m", "base")
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.parent.mkdir()
    git(stable, "worktree", "add", "-b", "experiment/sandbox", str(sandbox), "HEAD")
    return stable, sandbox


def test_stable_commit_rebuilds_tracked_source_and_preserves_private_data(repos):
    stable, sandbox = repos
    (sandbox / "agent-core" / "app.py").write_text("sandbox dirty\n", encoding="utf-8")
    (sandbox / "agent-core" / "sandbox_only.py").write_text("sandbox-only\n", encoding="utf-8")
    (sandbox / "agent-core" / "settings.json").write_text("sandbox-config\n", encoding="utf-8")
    (sandbox / "data" / "state.json").write_text("sandbox-private\n", encoding="utf-8")

    result = rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)

    assert (sandbox / "agent-core" / "app.py").read_text(encoding="utf-8") == "stable\n"
    assert not (sandbox / "agent-core" / "sandbox_only.py").exists()
    assert (sandbox / "agent-core" / "gone.py").exists()
    assert (sandbox / "agent-core" / "settings.json").read_text(encoding="utf-8") == "sandbox-config\n"
    assert (sandbox / "data" / "state.json").read_text(encoding="utf-8") == "sandbox-private\n"
    assert result["source"] == "stable_commit"
    assert result["snapshot"]
    assert Path(result["snapshot"]).is_dir()
    assert not Path(result["snapshot"]).is_relative_to(stable)
    assert not Path(result["snapshot"]).is_relative_to(Path(git(sandbox, "rev-parse", "--absolute-git-dir")))


def test_stable_commit_ignores_stable_worktree_edits_and_leaves_stable_unchanged(repos):
    stable, sandbox = repos
    stable_file = stable / "agent-core" / "app.py"
    stable_file.write_text("uncommitted stable edit\n", encoding="utf-8")

    rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)

    assert (sandbox / "agent-core" / "app.py").read_text(encoding="utf-8") == "stable\n"
    assert stable_file.read_text(encoding="utf-8") == "uncommitted stable edit\n"


def test_stable_worktree_uses_staged_and_unstaged_source_additions_and_deletions(repos):
    stable, sandbox = repos
    (stable / "agent-core" / "app.py").write_text("staged source\n", encoding="utf-8")
    git(stable, "add", "agent-core/app.py")
    (stable / "agent-core" / "app.py").write_text("working source\n", encoding="utf-8")
    (stable / "agent-core" / "added.py").write_text("new source\n", encoding="utf-8")
    (stable / "agent-core" / "gone.py").unlink()

    result = rebuild_sandbox(stable, source="stable_worktree", cancelled=lambda: False)

    assert (sandbox / "agent-core" / "app.py").read_text(encoding="utf-8") == "working source\n"
    assert (sandbox / "agent-core" / "added.py").read_text(encoding="utf-8") == "new source\n"
    assert not (sandbox / "agent-core" / "gone.py").exists()
    assert result["source"] == "stable_worktree"


def test_safe_untracked_source_is_aligned_and_unknown_untracked_data_is_preserved(repos):
    stable, sandbox = repos
    (stable / "agent-core" / "new_source.py").write_text("new\n", encoding="utf-8")
    (sandbox / "agent-core" / "local_notes.bin").write_bytes(b"private")
    (sandbox / "agent-core" / "helper.py").write_text("experimental code\n", encoding="utf-8")

    rebuild_sandbox(stable, source="stable_worktree", cancelled=lambda: False)

    assert (sandbox / "agent-core" / "new_source.py").read_text(encoding="utf-8") == "new\n"
    assert (sandbox / "agent-core" / "local_notes.bin").read_bytes() == b"private"
    assert not (sandbox / "agent-core" / "helper.py").exists()


def test_staged_sandbox_source_is_backed_up_and_rebuilt(repos):
    stable, sandbox = repos
    (sandbox / "agent-core" / "app.py").write_text("staged sandbox\n", encoding="utf-8")
    (sandbox / "data" / "state.json").write_text("sandbox staged private\n", encoding="utf-8")
    git(sandbox, "add", "agent-core/app.py", "data/state.json")

    index_before = git(sandbox, "rev-parse", "--git-path", "index")
    index_path = sandbox / index_before
    index_bytes = index_path.read_bytes()
    result = rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)

    assert (sandbox / "agent-core" / "app.py").read_text(encoding="utf-8") == "stable\n"
    assert git(sandbox, "show", ":agent-core/app.py") == "staged sandbox"
    assert git(sandbox, "show", ":data/state.json") == "sandbox staged private"
    assert (sandbox / "data" / "state.json").read_text(encoding="utf-8") == "sandbox staged private\n"
    assert result["index_unchanged"] is True
    assert index_path.read_bytes() == index_bytes
    assert result["changed"] >= 1
    assert Path(result["snapshot"]).is_dir()


def test_preexisting_index_lock_is_never_modified_or_removed(repos):
    stable, sandbox = repos
    git_dir = Path(git(sandbox, "rev-parse", "--absolute-git-dir"))
    lock = git_dir / "index.lock"
    sentinel = b"owned by another git process\n"
    lock.write_bytes(sentinel)
    (sandbox / "agent-core" / "app.py").write_text("dirty\n", encoding="utf-8")
    index_path = git_dir / "index"
    index_bytes = index_path.read_bytes()

    result = rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)

    assert result["status"] == "rebuilt"
    assert result["rebuilt"] is True
    assert lock.read_bytes() == sentinel
    assert index_path.read_bytes() == index_bytes


def test_cancel_before_mutation_leaves_sandbox_unchanged(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "app.py"
    target.write_text("keep\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="cancel"):
        rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: True)

    assert target.read_text(encoding="utf-8") == "keep\n"


def test_cancel_during_transaction_rolls_back_written_files(repos):
    stable, sandbox = repos
    (stable / "agent-core" / "aaa_added.py").write_text("add\n", encoding="utf-8")
    first = sandbox / "agent-core" / "app.py"
    first.write_text("before\n", encoding="utf-8")
    def cancelled():
        return (sandbox / "agent-core" / "aaa_added.py").exists()

    with pytest.raises(RuntimeError, match="cancel"):
        rebuild_sandbox(stable, source="stable_worktree", cancelled=cancelled)

    assert first.read_text(encoding="utf-8") == "before\n"
    assert not (sandbox / "agent-core" / "aaa_added.py").exists()


def test_rejects_unregistered_or_wrong_branch_worktree(repos):
    stable, sandbox = repos
    git(sandbox, "switch", "--detach")

    with pytest.raises(ValueError, match="registered sandbox"):
        rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)


def test_rejects_path_inputs_and_unknown_source_values(repos):
    stable, _sandbox = repos
    with pytest.raises(ValueError):
        rebuild_sandbox(stable, source=str(stable / "agent-core"), cancelled=lambda: False)
    with pytest.raises(ValueError):
        rebuild_sandbox(stable, source="model-path", cancelled=lambda: False)


def test_rejects_symlinked_sandbox_source_parent(repos):
    stable, sandbox = repos
    source_dir = sandbox / "agent-core"
    moved = sandbox / "agent-core-real"
    source_dir.rename(moved)
    try:
        source_dir.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")

    with pytest.raises(ValueError, match="link|reparse|canonical"):
        rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)


def test_replaces_recognized_untracked_source_on_stable_collision(repos):
    stable, sandbox = repos
    (stable / "agent-core" / "new_source.py").write_text("source\n", encoding="utf-8")
    (sandbox / "agent-core" / "new_source.py").write_text("sandbox source\n", encoding="utf-8")

    result = rebuild_sandbox(stable, source="stable_worktree", cancelled=lambda: False)

    assert (sandbox / "agent-core" / "new_source.py").read_text(encoding="utf-8") == "source\n"
    assert "agent-core/new_source.py" not in result["preserved_untracked_collisions"]


def test_already_aligned_returns_explicit_status_without_snapshot(repos):
    stable, _sandbox = repos
    result = rebuild_sandbox(stable, source="stable_commit", cancelled=lambda: False)

    assert result["status"] == "already_aligned"
    assert result["rebuilt"] is False
    assert result["snapshot"] is None


def test_inspect_lanes_reports_bounded_source_metadata_only_and_is_read_only(repos):
    from self_evolution_sandbox_rebuild import inspect_sandbox_lanes

    stable, sandbox = repos
    (stable / "agent-core" / "stable_commit.py").write_text("stable commit\n", encoding="utf-8")
    git(stable, "add", "agent-core/stable_commit.py")
    git(stable, "commit", "-m", "stable-only")
    (sandbox / "agent-core" / "sandbox_commit.py").write_text("sandbox commit\n", encoding="utf-8")
    git(sandbox, "add", "agent-core/sandbox_commit.py")
    git(sandbox, "commit", "-m", "sandbox-only")
    (stable / "agent-core" / "app.py").write_text("stable dirty\n", encoding="utf-8")
    (stable / "agent-core" / "gone.py").write_text("stable second diff\n", encoding="utf-8")
    (stable / "agent-core" / "stable_untracked.py").write_text("private? no, source\n", encoding="utf-8")
    (stable / "workspace").mkdir()
    (stable / "workspace" / "private.py").write_text("do not expose\n", encoding="utf-8")
    (sandbox / "agent-core" / "sandbox_untracked.py").write_text("sandbox source\n", encoding="utf-8")
    (sandbox / "data").mkdir(exist_ok=True)
    (sandbox / "data" / "private.py").write_text("do not expose\n", encoding="utf-8")
    stable_index = Path(git(stable, "rev-parse", "--absolute-git-dir")) / "index"
    sandbox_index = Path(git(sandbox, "rev-parse", "--absolute-git-dir")) / "index"
    stable_index_bytes = stable_index.read_bytes()
    sandbox_index_bytes = sandbox_index.read_bytes()
    stable_lock = Path(git(stable, "rev-parse", "--absolute-git-dir")) / "index.lock"
    sandbox_lock = Path(git(sandbox, "rev-parse", "--absolute-git-dir")) / "index.lock"
    stable_lock.write_bytes(b"stable foreign lock\n")
    sandbox_lock.write_bytes(b"sandbox foreign lock\n")

    result = inspect_sandbox_lanes(stable, limit=1, cancelled=lambda: False)

    assert result["stable_sha"] == git(stable, "rev-parse", "HEAD")
    assert result["sandbox_sha"] == git(sandbox, "rev-parse", "HEAD")
    assert result["stable_only_commits"] == 1
    assert result["sandbox_only_commits"] == 1
    assert result["stable_source_diff_count"] == 2
    assert result["stable_paths_truncated"] is True
    assert result["stable_source_untracked_count"] == 1
    assert result["sandbox_source_untracked_count"] == 1
    assert result["stable_source_paths"] == ["agent-core/app.py"]
    assert result["stable_source_untracked_paths"] == ["agent-core/stable_untracked.py"]
    assert result["sandbox_source_untracked_paths"] == ["agent-core/sandbox_untracked.py"]
    assert "private.py" not in repr(result)
    assert str(stable) not in repr(result)
    assert str(sandbox) not in repr(result)
    assert "stable dirty" not in repr(result)
    assert stable_index.read_bytes() == stable_index_bytes
    assert sandbox_index.read_bytes() == sandbox_index_bytes
    assert stable_lock.read_bytes() == b"stable foreign lock\n"
    assert sandbox_lock.read_bytes() == b"sandbox foreign lock\n"


def test_source_classifier_supports_root_scripts_and_tools_but_rejects_config_and_traversal():
    from self_evolution_sandbox_rebuild import _is_source

    assert _is_source("scripts/check.py")
    assert _is_source("tools/check.py")
    assert _is_source("agent-core/tools/check.py")
    assert not _is_source("scripts/config/check.py")
    assert not _is_source("agent-core/config_loader.py")
    assert not _is_source("agent-core/settings.py")
    assert not _is_source("agent-core/settings/check.py")
    assert not _is_source("agent-core/../outside.py")
    assert not _is_source("agent-core/sub\\..\\outside.py")


def test_rebuild_caps_returned_path_lists_but_keeps_full_snapshot_audit(repos):
    import json

    stable, _sandbox = repos
    for index in range(105):
        (stable / "agent-core" / f"bulk_{index:03}.py").write_text(f"source {index}\n", encoding="utf-8")

    result = rebuild_sandbox(stable, source="stable_worktree", cancelled=lambda: False)
    manifest = json.loads((Path(result["snapshot"]) / "manifest.json").read_text(encoding="utf-8"))

    assert len(result["added"]) == 100
    assert result["added_count"] == 105
    assert result["paths_truncated"] is True
    assert len(manifest["files"]) == 105
    assert manifest["counts"]["added"] == 105


def test_rebuild_git_is_noninteractive_and_passes_only_explicit_input(monkeypatch, tmp_path):
    import os
    import self_evolution_sandbox_rebuild as rebuild
    capture = []
    git = tmp_path / ("git.exe" if os.name == "nt" else "git")
    monkeypatch.setattr(rebuild, "_git_executable", lambda: git, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "not-host-git-config")
    monkeypatch.setenv("GIT_INDEX_FILE", "not-the-experiment-index")

    def run(cmd, **kwargs):
        capture.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"ok", stderr=b"")

    monkeypatch.setattr(rebuild.subprocess, "run", run)
    assert rebuild._git(tmp_path, "rev-parse", "--show-toplevel") == b"ok"
    assert rebuild._git(tmp_path, "cat-file", "--batch", input_bytes=b"HEAD\n") == b"ok"
    cmd, args = capture[0]
    assert cmd[0] == str(git) and "--no-pager" in cmd and "core.fsmonitor=false" in cmd
    assert args["cwd"] == tmp_path and args["stdin"] == subprocess.DEVNULL
    assert args["env"]["GIT_CONFIG_GLOBAL"] == os.devnull and args["env"]["GIT_CONFIG_NOSYSTEM"] == "1"
    assert "GIT_INDEX_FILE" not in args["env"]
    assert capture[1][1]["input"] == b"HEAD\n" and "stdin" not in capture[1][1]
    if os.name == "nt":
        assert args["creationflags"] & subprocess.CREATE_NO_WINDOW


def test_rebuild_git_timeout_reports_known_probe_and_leaves_worktrees_intact(monkeypatch, repos):
    import self_evolution_sandbox_rebuild as rebuild
    stable, sandbox = repos
    watched = (stable / "agent-core/app.py", sandbox / "agent-core/app.py")
    before = [file.read_bytes() for file in watched]

    def timed_out(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(rebuild.subprocess, "run", timed_out)
    with pytest.raises(RuntimeError, match="Git") as failure:
        rebuild.rebuild_sandbox(stable, source="stable_worktree", cancelled=lambda: False)
    assert type(failure.value).__name__ == "SandboxGitTimeout"
    assert failure.value.operation == "rev-parse"
    assert "--show-toplevel" not in str(failure.value)
    assert before == [file.read_bytes() for file in watched]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable selection")
def test_rebuild_prefers_git_for_windows_over_path_wrapper(monkeypatch, tmp_path):
    import self_evolution_sandbox_rebuild as rebuild
    prefix, path_dir = tmp_path / "installed", tmp_path / "path"
    installed = prefix / "Git" / "cmd" / "git.exe"
    installed.parent.mkdir(parents=True)
    installed.touch()
    path_dir.mkdir()
    (path_dir / "git.exe").touch()
    monkeypatch.setenv("ProgramW6432", str(prefix))
    monkeypatch.setenv("ProgramFiles", str(prefix))
    monkeypatch.setenv("ProgramFiles(x86)", str(prefix))
    monkeypatch.setenv("PATH", str(path_dir))
    assert rebuild._git_executable() == installed.resolve()
    installed.unlink()
    assert rebuild._git_executable() == (path_dir / "git.exe").resolve()
