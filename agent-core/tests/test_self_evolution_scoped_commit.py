from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from self_evolution_scoped_commit import ScopedSandboxCommit


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, Path]:
    stable = tmp_path / "repo"
    stable.mkdir()
    git(tmp_path, "init", "-b", "main", str(stable))
    git(stable, "config", "user.name", "Test")
    git(stable, "config", "user.email", "test@example.invalid")
    git(stable, "config", "core.autocrlf", "false")
    lines = [f"line-{i}" for i in range(20)]
    (stable / "agent-core").mkdir()
    (stable / "agent-core/src.txt").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    git(stable, "add", "agent-core/src.txt")
    git(stable, "commit", "-m", "base")
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.parent.mkdir()
    git(stable, "worktree", "add", "-b", "experiment/sandbox", str(sandbox))
    git(sandbox, "config", "user.name", "Test")
    git(sandbox, "config", "user.email", "test@example.invalid")
    return stable, sandbox


def test_commits_only_selected_hunk_and_keeps_other_hunk_unstaged(repo):
    stable, sandbox = repo
    lines = (sandbox / "agent-core/src.txt").read_text(encoding="utf-8").splitlines()
    lines[0] = "TOP"
    lines[-1] = "BOTTOM"
    (sandbox / "agent-core/src.txt").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    assert preview["status"] == "previewed", preview
    hunks = preview["files"][0]["hunks"]
    assert len(hunks) == 2, preview
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [hunks[0]["id"]]},
                            "Commit top line", approve=lambda text: "TOP" in text and "BOTTOM" not in text)
    assert result["status"] == "committed"
    assert git(sandbox, "show", "HEAD:agent-core/src.txt").splitlines()[0] == "TOP"
    assert git(sandbox, "show", "HEAD:agent-core/src.txt").splitlines()[-1] == "line-19"
    assert git(sandbox, "diff", "--cached", "--quiet") == ""
    assert "BOTTOM" in git(sandbox, "diff", "--", "agent-core/src.txt")


def test_refuses_nonempty_index_without_changing_existing_staging(repo):
    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"STAGED\n")
    git(sandbox, "add", "agent-core/src.txt")
    index_tree_before = git(sandbox, "write-tree")
    service = ScopedSandboxCommit(stable)
    result = service.preview(["agent-core/src.txt"])
    assert result["status"] == "rejected"
    assert git(sandbox, "write-tree") == index_tree_before
    assert git(sandbox, "rev-parse", "HEAD") == git(sandbox, "rev-parse", "experiment/sandbox")


def test_rejects_unpreviewed_hunks_and_requires_one_exact_preview_confirmation(repo):
    stable, sandbox = repo
    file = sandbox / "agent-core/src.txt"
    file.write_bytes(file.read_bytes().replace(b"line-0", b"TOP").replace(b"line-19", b"BOTTOM"))
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    calls = []
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": ["not-previewed"]}, "No", approve=lambda text: calls.append(text) or True)
    assert result["status"] == "rejected" and calls == []
    hunk = preview["files"][0]["hunks"][0]
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [hunk["id"]]}, "No approval",
                            approve=lambda text: calls.append(text) or False)
    assert result["status"] == "rejected"
    assert "@@" in calls[0] and "TOP" in calls[0]
    assert git(sandbox, "rev-parse", "HEAD") == git(sandbox, "rev-parse", "experiment/sandbox")


def test_supports_explicit_new_and_deleted_files(repo):
    stable, sandbox = repo
    (sandbox / "agent-core/new.txt").write_bytes(b"new content\n")
    (sandbox / "agent-core/src.txt").unlink()
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/new.txt", "agent-core/src.txt"])
    assert preview["status"] == "previewed", preview
    selection = {row["path"]: [h["id"] for h in row["hunks"]] for row in preview["files"]}
    result = service.commit(preview["plan_id"], selection, "Add and remove files", approve=lambda text: "new content" in text and "line-0" in text)
    assert result["status"] == "committed"
    assert git(sandbox, "show", "HEAD:agent-core/new.txt") == "new content"
    assert subprocess.run(["git", "-C", str(sandbox), "cat-file", "-e", "HEAD:agent-core/src.txt"], check=False).returncode != 0


def test_detects_head_change_after_preview(repo):
    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    git(sandbox, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "racer")
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]}, "stale",
                            approve=lambda _text: True)
    assert result["status"] == "rejected"
    assert git(sandbox, "log", "-1", "--pretty=%s") == "racer"


def test_does_not_execute_reference_transaction_hook(repo):
    stable, sandbox = repo
    marker = sandbox / "hook-ran"
    hooks = Path(git(sandbox, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "hooks"
    hook = hooks / "reference-transaction"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
    hook.chmod(0o755)
    git(sandbox, "config", "core.hooksPath", str(hooks))
    git(sandbox, "config", "core.hooksPath", str(hooks))
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]}, "safe",
                            approve=lambda _text: True)
    assert result["status"] == "committed"
    assert not marker.exists()










def test_recovers_index_if_ref_update_succeeds_then_reports_timeout(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    original_commit = module._PreparedRefUpdate.commit
    lost_once = False

    def commit_then_lose_ack(tx):
        nonlocal lost_once
        original_commit(tx)
        if not lost_once:
            lost_once = True
            raise TimeoutError("synthetic lost response after durable ref commit")

    monkeypatch.setattr(module._PreparedRefUpdate, "commit", commit_then_lose_ack)
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                            "recover", approve=lambda text: "changed" in text)
    assert result["status"] == "committed_recovered"
    assert git(sandbox, "write-tree") == git(sandbox, "rev-parse", "HEAD^{tree}")
    assert not Path(git(sandbox, "rev-parse", "--git-common-dir"), "scoped-sandbox-commit-recovery.json").exists()

def test_refuses_to_recover_over_changed_index(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    index_path, _, _ = module._index_info(sandbox)
    changed_index = b"user-index-changed-after-interruption"
    original_commit = module._PreparedRefUpdate.commit
    lost_once = False

    def commit_then_mutate_index(tx):
        nonlocal lost_once
        original_commit(tx)
        if not lost_once:
            lost_once = True
            index_path.write_bytes(changed_index)
            raise TimeoutError("synthetic lost response after index mutation")

    monkeypatch.setattr(module._PreparedRefUpdate, "commit", commit_then_mutate_index)
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                            "uncertain", approve=lambda _text: True)
    assert result["status"] == "unknown"
    assert index_path.read_bytes() == changed_index
    assert service._recovery_paths()[0].exists()
    assert Path(str(index_path) + ".lock").exists()

def test_nonselected_staged_files_are_preserved_while_selected_path_commits(repo):
    stable, sandbox = repo
    staged_paths = ["agent-core/other-a.txt", "agent-core/other-b.txt"]
    staged_blobs = {}
    staged_diffs = {}
    for index, relative in enumerate(staged_paths):
        target = sandbox / relative
        target.write_bytes(f"staged-{index}\n".encode())
        git(sandbox, "add", relative)
        staged_blobs[relative] = git(sandbox, "show", f":{relative}")
        staged_diffs[relative] = git(sandbox, "diff", "--cached", "--binary", "--full-index", "HEAD", "--", relative)
        target.write_bytes(f"staged-{index} plus unstaged\n".encode())
    (sandbox / "agent-core/src.txt").write_bytes(b"selected unstaged\n")
    service = ScopedSandboxCommit(stable)
    result = service.preview(["agent-core/src.txt"])
    assert result["status"] == "previewed", result
    selection = {"agent-core/src.txt": [h["id"] for h in result["files"][0]["hunks"]]}
    committed = service.commit(result["plan_id"], selection, "commit selected only", approve=lambda _text: True)
    assert committed["status"] == "committed", committed
    for relative in staged_paths:
        assert git(sandbox, "show", f":{relative}") == staged_blobs[relative]
        assert git(sandbox, "diff", "--cached", "--binary", "--full-index", "HEAD", "--", relative) == staged_diffs[relative]
        assert (sandbox / relative).read_bytes().startswith(b"staged-")
        assert b"plus unstaged" in (sandbox / relative).read_bytes()
    assert set(git(sandbox, "diff", "--cached", "--name-only").splitlines()) == set(staged_paths)


def test_rejects_selected_path_with_preexisting_staged_and_unstaged_changes(repo):
    stable, sandbox = repo
    path = sandbox / "agent-core/src.txt"
    path.write_bytes(b"staged version\n")
    git(sandbox, "add", "agent-core/src.txt")
    before_index = git(sandbox, "write-tree")
    path.write_bytes(b"working-tree version\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    assert preview["status"] == "previewed", preview
    result = service.commit(preview["plan_id"], {
        "agent-core/src.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "must reject staged overlap", approve=lambda _text: True)
    assert result["status"] == "rejected", result
    assert git(sandbox, "write-tree") == before_index
    assert git(sandbox, "show", ":agent-core/src.txt") == "staged version"
    assert "working-tree version" in path.read_text(encoding="utf-8")


def test_refuses_symlink_selected_file(repo, tmp_path):
    stable, sandbox = repo
    original = sandbox / "agent-core/src.txt"
    original.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"do not read")
    try:
        original.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable on this Windows host: {exc}")
    result = ScopedSandboxCommit(stable).preview(["agent-core/src.txt"])
    assert result["status"] == "rejected"
    assert outside.read_bytes() == b"do not read"


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_rejects_index_entry_flags_even_when_index_tree_matches_head(repo, flag):
    stable, sandbox = repo
    git(sandbox, "update-index", flag, "agent-core/src.txt")
    lines = (sandbox / "agent-core/src.txt").read_bytes().replace(b"line-0", b"changed")
    (sandbox / "agent-core/src.txt").write_bytes(lines)
    assert git(sandbox, "write-tree") == git(sandbox, "rev-parse", "HEAD^{tree}")
    result = ScopedSandboxCommit(stable).preview(["agent-core/src.txt"])
    assert result["status"] == "rejected"
    assert "index flags" in result["error"]



def test_preview_does_not_modify_real_index_bytes(repo):
    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    git(sandbox, "config", "core.splitIndex", "true")
    service = ScopedSandboxCommit(stable)
    index_path, before, _digest = __import__("self_evolution_scoped_commit")._index_info(sandbox)
    result = service.preview(["agent-core/src.txt"])
    assert result["status"] == "previewed"
    assert index_path.read_bytes() == before


def test_ref_change_during_index_install_is_blocked_until_confirmation(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    initial = git(sandbox, "rev-parse", "HEAD")
    actual_install = module._install_index
    competing_results = []
    def install_while_ref_prepared(source, destination):
        competing = subprocess.run(["git", "-C", str(sandbox), "update-ref",
                                    "refs/heads/experiment/sandbox", initial, initial],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        competing_results.append(competing.returncode)
        return actual_install(source, destination)
    monkeypatch.setattr(module, "_install_index", install_while_ref_prepared)
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                            "scoped change", approve=lambda _text: True)
    assert competing_results and competing_results[0] != 0, "concurrent ref update passed the prepared CAS lock"
    assert result["status"] == "committed", result
    assert git(sandbox, "rev-parse", "HEAD") != initial
    assert not service._recovery_paths()[0].exists()


def test_service_rejects_replaced_registered_worktree_before_preview(repo):
    stable, sandbox = repo
    service = ScopedSandboxCommit(stable)
    git(stable, "worktree", "remove", "--force", str(sandbox))
    git(stable, "worktree", "add", "--force", str(sandbox), "experiment/sandbox")
    result = service.preview(["agent-core/src.txt"])
    assert result["status"] == "rejected"
    assert "worktree binding" in result["error"]


def test_service_rejects_worktree_replaced_during_confirmation(repo):
    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    before = git(sandbox, "rev-parse", "HEAD")
    def replace_during_approval(_preview):
        git(stable, "worktree", "remove", "--force", str(sandbox))
        git(stable, "worktree", "add", "--force", str(sandbox), "experiment/sandbox")
        return True
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                            "scoped change", approve=replace_during_approval)
    assert result["status"] == "rejected"
    assert "worktree binding" in result["error"]
    assert git(sandbox, "rev-parse", "HEAD") == before


def test_recovers_crash_after_index_lock_link_before_link_cleanup(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    link = module._link_index_lock
    def link_then_crash(*args, **kwargs):
        link(*args, **kwargs)
        raise SystemExit("simulated process death after lock link")
    monkeypatch.setattr(module, "_link_index_lock", link_then_crash)
    with pytest.raises(SystemExit, match="simulated process death"):
        service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                       "scoped change", approve=lambda _text: True)
    index_path, before, _digest = module._index_info(sandbox)
    assert Path(str(index_path) + ".lock").exists()
    recovery = service._recovery_paths()[0]
    assert recovery.exists()

    fresh_service = ScopedSandboxCommit(stable)
    blocked = fresh_service.preview(["agent-core/src.txt"])
    assert blocked["status"] == "rejected" and "recover_pending" in blocked["error"]
    assert Path(str(index_path) + ".lock").exists()
    assert recovery.exists() and index_path.read_bytes() == before
    recovered = fresh_service.recover_pending()
    assert recovered["status"] == "recovered", recovered
    result = fresh_service.preview(["agent-core/src.txt"])
    assert result["status"] == "previewed"
    assert not Path(str(index_path) + ".lock").exists()
    assert not recovery.exists()
    assert index_path.read_bytes() == before


# Windows integration coverage; the temporary volume is explicitly configurable.
import os
import tempfile
import self_evolution_scoped_commit as scoped


def _scoped_test_temp_parent() -> Path:
    configured = os.environ.get("SCOPED_SANDBOX_TEST_TEMP_PARENT")
    candidate = Path(configured) if configured else Path(tempfile.gettempdir())
    if not candidate.is_dir():
        candidate = Path(tempfile.gettempdir())
    return candidate.resolve(strict=True)


def scoped_git(root: Path, *args: str, input: bytes | None = None) -> bytes:
    env = os.environ.copy()
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "test",
                "GIT_AUTHOR_EMAIL": "test@localhost", "GIT_COMMITTER_NAME": "test",
                "GIT_COMMITTER_EMAIL": "test@localhost"})
    result = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(root), *args], input=input,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, env=env)
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))
    return result.stdout


@pytest.fixture
def configured_temp_worktree(monkeypatch):
    temp_parent = _scoped_test_temp_parent()
    prefix = "scoped-commit-test-"
    base = Path(tempfile.mkdtemp(prefix=prefix, dir=temp_parent))
    stable = base / "stable"
    stable.mkdir()
    scoped_git(stable, "init", "-b", "main")
    (stable / "selected.txt").write_text("first\nsecond\nthird\n", encoding="utf-8")
    (stable / "other.txt").write_text("base\n", encoding="utf-8")
    scoped_git(stable, "add", "--", "selected.txt", "other.txt")
    scoped_git(stable, "commit", "-m", "initial")
    scoped_git(stable, "branch", "experiment/sandbox")
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.parent.mkdir()
    scoped_git(stable, "worktree", "add", str(sandbox), "experiment/sandbox")
    original_env = scoped._env
    def trusted_env():
        env = original_env()
        env.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "safe.directory",
                    "GIT_CONFIG_VALUE_0": str(stable), "GIT_CONFIG_KEY_1": "safe.directory",
                    "GIT_CONFIG_VALUE_1": str(sandbox)})
        return env
    monkeypatch.setattr(scoped, "_env", trusted_env)
    try:
        yield stable, sandbox
    finally:
        scoped._safe_rmtree_created_temp(base, temp_parent, prefix)


def prepare_selected_change(sandbox: Path) -> scoped.ScopedSandboxCommit:
    (sandbox / "selected.txt").write_text("first changed\nsecond\nthird\n", encoding="utf-8")
    return scoped.ScopedSandboxCommit(sandbox.parent.parent)


def scoped_approve(_text: str) -> bool:
    return True
def test_index_lock_install_does_not_require_hardlinks_on_configured_temp_volume(monkeypatch):
    temp_parent = _scoped_test_temp_parent()
    prefix = "index-lock-test-"
    base = Path(tempfile.mkdtemp(prefix=prefix, dir=temp_parent))
    staged = base / "prepared-index"
    lock = base / "index.lock"
    staged.write_bytes(b"prepared index")

    def unsupported(*_args, **_kwargs):
        raise OSError("hard links are unavailable on the simulated target filesystem")

    monkeypatch.setattr(scoped.os, "link", unsupported)
    scoped._link_index_lock(staged, lock)

    assert lock.read_bytes() == b"prepared index"
    assert not staged.exists()
    scoped._safe_rmtree_created_temp(base, temp_parent, prefix)


def test_index_lock_install_never_overwrites_existing_git_lock(tmp_path):
    staged = tmp_path / "prepared-index"
    lock = tmp_path / "index.lock"
    staged.write_bytes(b"ours")
    lock.write_bytes(b"another git process")

    with pytest.raises((FileExistsError, OSError)):
        scoped._link_index_lock(staged, lock)

    assert lock.read_bytes() == b"another git process"
    assert staged.read_bytes() == b"ours"


def test_commit_preserves_unrelated_existing_staged_changes(configured_temp_worktree):
    stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    (sandbox / "other.txt").write_text("staged but not selected\n", encoding="utf-8")
    scoped_git(sandbox, "add", "--", "other.txt")
    (sandbox / "other.txt").write_text("then unstaged on top\n", encoding="utf-8")

    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    outcome = service.commit(preview["plan_id"], {
        "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "selected only", approve=scoped_approve)

    assert outcome["status"] == "committed", outcome
    assert scoped_git(sandbox, "show", "HEAD:selected.txt").replace(b"\r\n", b"\n") == b"first changed\nsecond\nthird\n"
    assert scoped_git(sandbox, "show", ":other.txt").replace(b"\r\n", b"\n") == b"staged but not selected\n"
    assert (sandbox / "other.txt").read_bytes().replace(b"\r\n", b"\n") == b"then unstaged on top\n"
    assert scoped_git(sandbox, "show", "HEAD:other.txt").replace(b"\r\n", b"\n") == b"base\n"
    assert scoped_git(sandbox, "diff", "--cached", "--", "other.txt")
    assert not scoped_git(sandbox, "diff", "--cached", "--", "selected.txt")


def test_selected_path_with_existing_staged_changes_is_rejected_without_mutation(configured_temp_worktree):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    (sandbox / "selected.txt").write_text("staged version\nsecond\nthird\n", encoding="utf-8")
    scoped_git(sandbox, "add", "--", "selected.txt")
    # There must still be an unstaged difference on the same path to select.
    (sandbox / "selected.txt").write_text("selected working version\nsecond\nthird\n", encoding="utf-8")
    before_head = scoped_git(sandbox, "rev-parse", "HEAD")
    before_index = (Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())).read_bytes()

    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    outcome = service.commit(preview["plan_id"], {
        "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "must not merge staged overlap", approve=scoped_approve)

    assert outcome["status"] == "rejected", outcome
    assert scoped_git(sandbox, "rev-parse", "HEAD") == before_head
    index = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
    assert index.read_bytes() == before_index
    assert scoped_git(sandbox, "show", ":selected.txt").replace(b"\r\n", b"\n") == b"staged version\nsecond\nthird\n"


def test_ref_is_locked_until_index_install_finishes(configured_temp_worktree, monkeypatch):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    ref = b"refs/heads/experiment/sandbox"
    initial = scoped_git(sandbox, "rev-parse", "HEAD").decode().strip()
    seen = []
    original = getattr(scoped, "_install_index")

    def inspect_during_install(*args, **kwargs):
        proc = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(sandbox), "update-ref", ref.decode(), initial,
                               initial], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        stage_proc = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(sandbox), "add", "--", "other.txt"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        seen.append((proc.returncode, stage_proc.returncode))
        return original(*args, **kwargs)

    monkeypatch.setattr(scoped, "_install_index", inspect_during_install)
    outcome = service.commit(preview["plan_id"], {
        "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "ref lock scope", approve=scoped_approve)

    assert outcome["status"] == "committed", {"outcome": outcome, "seen": seen}
    assert seen and seen[0][0] != 0, "Git accepted a concurrent ref transaction while index was being installed"
    assert seen[0][1] != 0, "Git staged through the active index.lock namespace guard"


def test_recovery_refuses_to_relabel_unrelated_ref_as_our_commit(configured_temp_worktree):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    journal, _lock = service._recovery_paths()
    head = scoped_git(sandbox, "rev-parse", "HEAD").decode().strip()
    journal.write_text('{"old_head":"' + head + '","new_head":"' + "0" * 40 + '"}', encoding="utf-8")

    with pytest.raises(RuntimeError, match="unresolved"):
        service._recover()
    assert scoped_git(sandbox, "rev-parse", "HEAD").decode().strip() == head








def test_reference_transaction_hook_is_disabled_for_scoped_ref_update(configured_temp_worktree):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    common = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip())
    hooks = common / "hooks"
    hooks.mkdir(exist_ok=True)
    marker = sandbox.parent.parent / "hook-ran.txt"
    hook = hooks / "reference-transaction"
    marker_posix = "/" + marker.as_posix().replace(":", "").lstrip("/")
    hook.write_text(f'#!/bin/sh\nprintf "%s\n" "$1" >> "{marker_posix}"\n', encoding="utf-8")
    hook.chmod(0o755)
    try:
        # Demonstrate the marker is live for ordinary update-ref in this isolated repo.
        head = scoped_git(sandbox, "rev-parse", "HEAD").decode().strip()
        scoped_git(sandbox, "update-ref", "refs/heads/experiment/sandbox", head, head)
        assert marker.exists(), "reference-transaction marker did not fire for control update"
        marker.unlink()
        outcome = service.commit(preview["plan_id"], {
            "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
        }, "hook isolation", approve=scoped_approve)
    finally:
        hook.unlink(missing_ok=True)
    assert outcome["status"] == "committed", outcome
    assert not marker.exists(), "reference-transaction hook ran during scoped update-ref"


def test_killed_prepared_ref_lock_is_never_auto_removed(configured_temp_worktree):
    _stable, sandbox = configured_temp_worktree
    service = scoped.ScopedSandboxCommit(sandbox.parent.parent)
    old = scoped_git(sandbox, "rev-parse", "HEAD").decode().strip()
    tree = scoped_git(sandbox, "rev-parse", "HEAD^{tree}").decode().strip()
    new = scoped_git(sandbox, "-c", "user.name=test", "-c", "user.email=test@localhost",
               "commit-tree", tree, "-p", old, "-m", "orphan lock probe").decode().strip()
    tx = scoped._PreparedRefUpdate(sandbox, "refs/heads/experiment/sandbox", old, new)
    ref_lock = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()) / "refs" / "heads" / "experiment" / "sandbox.lock"
    assert ref_lock.exists(), "prepared update-ref did not hold the ref lock"
    tx._terminate()  # Process-death fault injection: leave Git's ref lock untouched.
    assert ref_lock.exists()

    journal, _operation_lock_path = service._recovery_paths()
    index_path = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
    token = "a" * 32
    guard_stage = index_path.with_name(index_path.name + ".scoped-guard-" + token)
    record = {"version": 2, "branch": "refs/heads/experiment/sandbox", "old_head": old, "new_head": new,
              "old_index_sha256": scoped._sha(index_path.read_bytes()), "new_index_sha256": "f" * 64,
              "staged_index_size": 0, "staged_index_path": str(index_path.with_name("unused-stage")),
              "backup_index_identity": [0, 0, 0], "backup_index_path": str(index_path.with_name("unused-backup")),
              "backup_index_sha256": "0" * 64, "index_lock_token": token, "index_guard_stage": str(guard_stage),
              "staged_paths_b64": [], "staged_patch_sha256": scoped._sha(b"")}
    journal.write_text(__import__("json").dumps(record), encoding="utf-8")
    with pytest.raises(RuntimeError, match="unresolved"):
        service._recover()
    assert ref_lock.exists(), "recovery removed Git's possibly foreign orphan lock"
    assert journal.exists(), "recovery discarded the journal while ref outcome was unresolved"
    assert Path(str(index_path) + ".lock").exists(), "recovery failed to retain its index guard"


def test_ref_commit_ack_loss_recovers_to_committed_not_unknown(configured_temp_worktree, monkeypatch):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    real_commit = scoped._PreparedRefUpdate.commit
    lost_once = False

    def commit_then_lose_ack(tx):
        nonlocal lost_once
        real_commit(tx)
        if not lost_once:
            lost_once = True
            raise TimeoutError("fault injection: acknowledgement lost after durable ref commit")

    monkeypatch.setattr(scoped._PreparedRefUpdate, "commit", commit_then_lose_ack)
    outcome = service.commit(preview["plan_id"], {
        "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "lost ack", approve=scoped_approve)

    assert outcome["status"] == "committed_recovered", outcome
    assert scoped_git(sandbox, "rev-parse", "HEAD") == scoped_git(sandbox, "rev-parse", "refs/heads/experiment/sandbox")
    assert not service._recovery_paths()[0].exists()
    index = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
    assert not Path(str(index) + ".lock").exists()


def test_recovery_keeps_changed_index_and_journal_after_lost_ref_ack(configured_temp_worktree, monkeypatch):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    index = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
    changed_index = b"unrecognized user index bytes"
    real_commit = scoped._PreparedRefUpdate.commit

    def commit_then_mutate(tx):
        real_commit(tx)
        index.write_bytes(changed_index)
        raise TimeoutError("fault injection after ref commit with external index corruption")

    monkeypatch.setattr(scoped._PreparedRefUpdate, "commit", commit_then_mutate)
    outcome = service.commit(preview["plan_id"], {
        "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "uncertain index", approve=scoped_approve)

    assert outcome["status"] == "unknown", outcome
    assert index.read_bytes() == changed_index
    assert service._recovery_paths()[0].exists()
    assert Path(str(index) + ".lock").exists(), "unresolved transaction lost its index guard"


def test_ref_change_between_publish_and_final_cas_is_unknown_and_keeps_journal(configured_temp_worktree, monkeypatch):
    _stable, sandbox = configured_temp_worktree
    service = prepare_selected_change(sandbox)
    preview = service.preview(["selected.txt"])
    assert preview["status"] == "previewed", preview
    original_class = scoped._PreparedRefUpdate
    original_init = original_class.__init__
    transactions = 0

    def move_ref_between_transactions(tx, root, ref, old, new, timeout=12.0):
        nonlocal transactions
        transactions += 1
        if transactions == 2:
            # This is exactly the vulnerable interval: first ref commit has
            # released its lock, while final expected=new CAS has not prepared.
            changed = scoped_git(sandbox, "rev-parse", "HEAD").decode().strip()
            competing = scoped_git(sandbox, "-c", "user.name=race", "-c", "user.email=race@localhost",
                            "commit-tree", scoped_git(sandbox, "rev-parse", "HEAD^{tree}").decode().strip(),
                            "-p", changed, "-m", "ref moved in confirmation gap").decode().strip()
            scoped_git(sandbox, "update-ref", ref, competing, changed)
        original_init(tx, root, ref, old, new, timeout)

    monkeypatch.setattr(original_class, "__init__", move_ref_between_transactions)
    outcome = service.commit(preview["plan_id"], {
        "selected.txt": [h["id"] for h in preview["files"][0]["hunks"]]
    }, "gap race", approve=scoped_approve)

    assert transactions >= 2
    assert outcome["status"] == "unknown", outcome
    assert service._recovery_paths()[0].exists(), "ref-gap conflict discarded its transaction journal"
    index = Path(scoped_git(sandbox, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
    assert Path(str(index) + ".lock").exists(), "ref-gap conflict released the protective index guard"
    assert scoped_git(sandbox, "rev-parse", "HEAD") != preview["head"]



def test_ref_prepare_timeout_recovers_as_aborted_without_nameerror(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    original_init = module._PreparedRefUpdate.__init__
    calls = 0

    def timeout_first_prepare(tx, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError("fault injection before primary ref prepare")
        return original_init(tx, *args, **kwargs)

    monkeypatch.setattr(module._PreparedRefUpdate, "__init__", timeout_first_prepare)
    result = service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                            "prepare timeout", approve=lambda _text: True)
    assert result["status"] == "aborted_recovered", result
    assert "cause=fault injection" in result["detail"]
    assert not service._recovery_paths()[0].exists()
    index_path, _, _ = module._index_info(sandbox)
    assert not Path(str(index_path) + ".lock").exists()
    assert git(sandbox, "rev-parse", "HEAD") == git(sandbox, "rev-parse", "experiment/sandbox")


def test_recovery_rechecks_index_after_guard_and_preserves_concurrent_git_add(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"selected changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    original_commit = module._PreparedRefUpdate.commit
    crashed = False

    def crash_after_index_install(tx):
        nonlocal crashed
        if not crashed:
            crashed = True
            raise SystemExit("simulate interruption after index install before ref commit")
        return original_commit(tx)

    monkeypatch.setattr(module._PreparedRefUpdate, "commit", crash_after_index_install)
    with pytest.raises(SystemExit, match="after index install"):
        service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                       "interrupted transaction", approve=lambda _text: True)

    journal = service._recovery_paths()[0]
    record = __import__("json").loads(journal.read_text(encoding="utf-8"))
    index_path, _, _ = module._index_info(sandbox)
    module._release_index_guard(Path(str(index_path) + ".lock"), record["index_lock_token"])
    protected = sandbox / "agent-core/other.txt"
    protected.write_bytes(b"precious staging\n")
    before_hash = module._sha(index_path.read_bytes())
    acquire = module._acquire_index_guard
    raced = False

    def add_before_guard(index_lock, marker_path, token):
        nonlocal raced
        if not raced:
            raced = True
            git(sandbox, "add", "agent-core/other.txt")
            assert git(sandbox, "show", ":agent-core/other.txt") == "precious staging"
        return acquire(index_lock, marker_path, token)

    monkeypatch.setattr(module, "_acquire_index_guard", add_before_guard)
    fresh = ScopedSandboxCommit(stable)
    blocked = fresh.preview(["agent-core/src.txt"])
    assert blocked["status"] == "rejected" and "recover_pending" in blocked["error"]
    assert not raced, "preview attempted transactional recovery"
    result = fresh.recover_pending()

    assert raced
    assert result["status"] == "unresolved", result
    assert git(sandbox, "show", ":agent-core/other.txt") == "precious staging"
    assert module._sha(index_path.read_bytes()) != before_hash
    assert journal.exists(), "uncertain recovery discarded its journal"
    assert not Path(str(index_path) + ".lock").exists(), "recovery leaked its own guard after rejecting an untouched index"


def test_recovery_releases_only_its_guard_when_postconfirmation_index_has_user_staging(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"selected committed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    original_release = module._release_index_guard
    interrupted = False

    def release_then_interrupt(index_lock, token):
        nonlocal interrupted
        original_release(index_lock, token)
        if not interrupted:
            interrupted = True
            raise SystemExit("simulate crash after confirmed guard release")

    monkeypatch.setattr(module, "_release_index_guard", release_then_interrupt)
    with pytest.raises(SystemExit, match="confirmed guard release"):
        service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                       "confirmed before crash", approve=lambda _text: True)

    journal = service._recovery_paths()[0]
    assert journal.exists()
    protected = sandbox / "agent-core/other.txt"
    protected.write_bytes(b"precious post-confirmation staging\n")
    git(sandbox, "add", "agent-core/other.txt")
    index_path, _, _ = module._index_info(sandbox)
    assert git(sandbox, "show", ":agent-core/other.txt") == "precious post-confirmation staging"

    monkeypatch.setattr(module, "_release_index_guard", original_release)
    fresh = ScopedSandboxCommit(stable)
    index_before_preview = index_path.read_bytes()
    blocked = fresh.preview(["agent-core/src.txt"])
    assert blocked["status"] == "rejected" and "recover_pending" in blocked["error"]
    assert index_path.read_bytes() == index_before_preview
    assert journal.exists() and not Path(str(index_path) + ".lock").exists()
    result = fresh.recover_pending()

    assert result["status"] == "unresolved", result
    assert git(sandbox, "show", ":agent-core/other.txt") == "precious post-confirmation staging"
    assert journal.exists(), "unrecognized user index was overwritten or journal discarded"
    assert not Path(str(index_path) + ".lock").exists(), "recovery left its newly acquired guard blocking Git"



def test_recovery_holds_ref_lock_until_journal_is_removed(repo, monkeypatch):
    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"selected committed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    module = __import__("self_evolution_scoped_commit")
    original_release = module._release_index_guard
    interrupted = False

    def interrupt_after_guard_release(index_lock, token):
        nonlocal interrupted
        original_release(index_lock, token)
        if not interrupted:
            interrupted = True
            raise SystemExit("crash after index guard release before journal removal")

    monkeypatch.setattr(module, "_release_index_guard", interrupt_after_guard_release)
    with pytest.raises(SystemExit, match="before journal removal"):
        service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                       "prepare recovery journal", approve=lambda _text: True)
    monkeypatch.setattr(module, "_release_index_guard", original_release)
    journal = service._recovery_paths()[0]
    assert journal.exists()
    index_path, _, _ = module._index_info(sandbox)
    original_unlink = Path.unlink
    competing_status = []
    def race_during_journal_unlink(path, *args, **kwargs):
        if path == journal:
            head = git(sandbox, "rev-parse", "HEAD")
            proc = subprocess.run(["git", "-C", str(sandbox), "update-ref",
                                   "refs/heads/experiment/sandbox", head, head],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            competing_status.append(proc.returncode)
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", race_during_journal_unlink)
    fresh = ScopedSandboxCommit(stable)
    recovered = fresh.recover_pending()
    assert recovered["status"] == "recovered", recovered
    result = fresh.preview(["agent-core/src.txt"])
    assert result["status"] == "rejected" and "no changes" in result["error"], result
    assert competing_status and competing_status[0] != 0, "ref lock was released before recovery journal deletion"
    assert not journal.exists()
    assert not Path(str(index_path) + ".lock").exists()
    (sandbox / "agent-core/other.txt").write_bytes(b"staged after recovery\n")
    git(sandbox, "add", "agent-core/other.txt")
    assert git(sandbox, "show", ":agent-core/other.txt") == "staged after recovery"


def test_untracked_preview_rejects_check_ignore_internal_error(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    candidate = sandbox / "agent-core/new-file.txt"
    candidate.write_text("new candidate\n", encoding="utf-8")
    service = ScopedSandboxCommit(stable)
    real_run = module.subprocess.run

    def fail_check_ignore(command, *args, **kwargs):
        if isinstance(command, list) and "check-ignore" in command:
            return subprocess.CompletedProcess(command, 128, stdout=b"", stderr=b"simulated git error")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fail_check_ignore)
    result = service.preview(["agent-core/new-file.txt"])
    assert result["status"] == "rejected", result
    assert "check-ignore failed" in result["error"]
    assert candidate.read_text(encoding="utf-8") == "new candidate\n"



def test_temp_cleanup_refuses_paths_outside_the_recorded_parent(tmp_path):
    known_parent = tmp_path / "known-temp-parent"
    outside_parent = tmp_path / "outside-parent"
    known_parent.mkdir()
    outside_parent.mkdir()
    victim = outside_parent / "scoped-cleanup-victim"
    victim.mkdir()
    (victim / "valuable.txt").write_text("preserve", encoding="utf-8")
    assert not scoped._safe_rmtree_created_temp(victim, known_parent, "scoped-cleanup-")
    assert (victim / "valuable.txt").read_text(encoding="utf-8") == "preserve"

    owned = known_parent / "scoped-cleanup-owned"
    owned.mkdir()
    (owned / "scratch.txt").write_text("temporary", encoding="utf-8")
    assert scoped._safe_rmtree_created_temp(owned, known_parent, "scoped-cleanup-")
    assert not owned.exists()


def test_scoped_test_temp_parent_falls_back_when_configured_path_missing(monkeypatch, tmp_path):
    missing = tmp_path / "does-not-exist"
    monkeypatch.setenv("SCOPED_SANDBOX_TEST_TEMP_PARENT", str(missing))
    assert _scoped_test_temp_parent() == Path(tempfile.gettempdir()).resolve()



def test_scoped_test_temp_parent_uses_configured_existing_path(monkeypatch, tmp_path):
    configured = tmp_path / "configured-temp-parent"
    configured.mkdir()
    monkeypatch.setenv("SCOPED_SANDBOX_TEST_TEMP_PARENT", str(configured))
    assert _scoped_test_temp_parent() == configured.resolve()



def test_preview_with_pending_journal_is_read_only_and_requires_explicit_recovery(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"selected changed\n")
    service = ScopedSandboxCommit(stable)
    preview = service.preview(["agent-core/src.txt"])
    real_commit = module._PreparedRefUpdate.commit
    interrupted = False

    def commit_then_interrupt(tx):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise SystemExit("leave a recoverable transaction journal")
        return real_commit(tx)

    monkeypatch.setattr(module._PreparedRefUpdate, "commit", commit_then_interrupt)
    with pytest.raises(SystemExit, match="recoverable transaction journal"):
        service.commit(preview["plan_id"], {"agent-core/src.txt": [preview["files"][0]["hunks"][0]["id"]]},
                       "leave journal", approve=lambda _text: True)
    monkeypatch.setattr(module._PreparedRefUpdate, "commit", real_commit)

    journal = service._recovery_paths()[0]
    index_path, index_before, _ = module._index_info(sandbox)
    head_before = git(sandbox, "rev-parse", "HEAD")
    lock_path = Path(str(index_path) + ".lock")
    lock_before = lock_path.read_bytes() if lock_path.exists() else None
    fresh = ScopedSandboxCommit(stable)
    blocked = fresh.preview(["agent-core/src.txt"])

    assert blocked["status"] == "rejected"
    assert "recover_pending" in blocked["error"]
    assert journal.exists()
    assert index_path.read_bytes() == index_before
    assert git(sandbox, "rev-parse", "HEAD") == head_before
    assert (lock_path.read_bytes() if lock_path.exists() else None) == lock_before


def test_ignored_untracked_file_is_still_rejected(repo):
    stable, sandbox = repo
    (sandbox / ".gitignore").write_text("ignored-new.txt\n", encoding="utf-8")
    (sandbox / "ignored-new.txt").write_text("must not commit\n", encoding="utf-8")
    result = ScopedSandboxCommit(stable).preview(["ignored-new.txt"])
    assert result["status"] == "rejected", result
    assert "ignored" in result["error"]
    assert (sandbox / "ignored-new.txt").read_text(encoding="utf-8") == "must not commit\n"



def test_commit_after_pending_journal_refuses_implicit_recovery(repo, monkeypatch):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    (sandbox / "agent-core/src.txt").write_bytes(b"selected changed\n")
    original_service = ScopedSandboxCommit(stable)
    original_preview = original_service.preview(["agent-core/src.txt"])
    transaction_service = ScopedSandboxCommit(stable)
    transaction_preview = transaction_service.preview(["agent-core/src.txt"])
    original_commit = module._PreparedRefUpdate.commit
    interrupted = False

    def crash_after_index_install(tx):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise SystemExit("leave pending transaction before user commit")
        return original_commit(tx)

    monkeypatch.setattr(module._PreparedRefUpdate, "commit", crash_after_index_install)
    with pytest.raises(SystemExit, match="before user commit"):
        transaction_service.commit(
            transaction_preview["plan_id"],
            {"agent-core/src.txt": [transaction_preview["files"][0]["hunks"][0]["id"]]},
            "interrupted writer", approve=lambda _text: True)
    monkeypatch.setattr(module._PreparedRefUpdate, "commit", original_commit)

    journal = transaction_service._recovery_paths()[0]
    index_path, index_before, _ = module._index_info(sandbox)
    head_before = git(sandbox, "rev-parse", "HEAD")
    journal_before = journal.read_bytes()
    index_lock = Path(str(index_path) + ".lock")
    lock_before = index_lock.read_bytes() if index_lock.exists() else None
    result = original_service.commit(
        original_preview["plan_id"],
        {"agent-core/src.txt": [original_preview["files"][0]["hunks"][0]["id"]]},
        "must require explicit recovery", approve=lambda _text: True)

    assert result["status"] == "rejected", result
    assert "recover_pending" in result["error"]
    assert journal.read_bytes() == journal_before
    assert index_path.read_bytes() == index_before
    assert git(sandbox, "rev-parse", "HEAD") == head_before
    assert (index_lock.read_bytes() if index_lock.exists() else None) == lock_before



def test_check_ignore_uses_isolated_global_and_repo_rules_without_git_env(repo, monkeypatch, tmp_path):
    import self_evolution_scoped_commit as module

    stable, sandbox = repo
    home = tmp_path / "isolated-home"
    home.mkdir()
    global_excludes = tmp_path / "isolated-global-excludes"
    global_excludes.write_text("global-ignored.txt\n", encoding="utf-8")
    subprocess.run(["git", "config", "--file", str(home / ".gitconfig"),
                    "core.excludesFile", str(global_excludes)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    # Hostile inherited Git overrides must be stripped; fake HOME config remains honored.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "untrusted-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "untrusted-git-dir"))
    (sandbox / ".gitignore").write_text("repo-ignored.txt\n", encoding="utf-8")
    (sandbox / "global-ignored.txt").write_text("global secret-like name\n", encoding="utf-8")
    (sandbox / "repo-ignored.txt").write_text("repository ignored\n", encoding="utf-8")
    (sandbox / "ordinary-new.txt").write_text("ordinary new source\n", encoding="utf-8")

    seen = []
    original_run = module.subprocess.run
    def observe_check_ignore(command, *args, **kwargs):
        if isinstance(command, list) and "check-ignore" in command:
            env = kwargs["env"]
            seen.append((command, env.copy()))
        return original_run(command, *args, **kwargs)
    monkeypatch.setattr(module.subprocess, "run", observe_check_ignore)

    service = ScopedSandboxCommit(stable)
    global_result = service.preview(["global-ignored.txt"])
    repo_result = service.preview(["repo-ignored.txt"])
    ordinary_result = service.preview(["ordinary-new.txt"])

    assert global_result["status"] == "rejected" and "ignored" in global_result["error"]
    assert repo_result["status"] == "rejected" and "ignored" in repo_result["error"]
    assert ordinary_result["status"] == "previewed", ordinary_result
    assert len(seen) == 3
    for command, env in seen:
        assert "HOME" in env and env["HOME"] == str(home)
        assert "GIT_CONFIG_GLOBAL" not in env
        assert "GIT_CONFIG_NOSYSTEM" not in env
        assert "GIT_LITERAL_PATHSPECS" not in env
        assert "GIT_DIR" not in env
        assert "core.fsmonitor=false" in command
        assert any(arg.startswith("core.hooksPath=") for arg in command)



def test_recover_pending_returns_clean_when_no_journal_exists(repo):
    stable, _sandbox = repo
    result = ScopedSandboxCommit(stable).recover_pending()
    assert result["status"] == "clean", result
