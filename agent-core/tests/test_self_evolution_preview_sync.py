from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from self_evolution_preview_sync import sync_promoted_preview


def git(cwd: Path, *args: str, input: bytes | None = None) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], input=input,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return result.stdout.decode().strip()


@pytest.fixture
def repos(tmp_path: Path):
    stable = tmp_path / "stable"
    stable.mkdir()
    git(stable, "init", "-b", "main")
    git(stable, "config", "user.name", "Test")
    git(stable, "config", "user.email", "test@example.invalid")
    git(stable, "config", "core.autocrlf", "false")
    source = stable / "agent-core" / "sample.py"
    source.parent.mkdir()
    source.write_bytes(b"left = 1\n\nright = 1\n")
    (source.parent / "other.py").write_bytes(b"keep = True\n")
    git(stable, "add", "agent-core/sample.py", "agent-core/other.py")
    git(stable, "commit", "-m", "base")
    parent = git(stable, "rev-parse", "HEAD")
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.parent.mkdir()
    git(stable, "worktree", "add", "-b", "experiment/sandbox", str(sandbox), parent)
    git(sandbox, "config", "user.name", "Test")
    git(sandbox, "config", "user.email", "test@example.invalid")
    git(sandbox, "config", "core.autocrlf", "false")
    return stable, sandbox, source, sandbox / "agent-core" / "sample.py", parent


def promote(stable: Path, source: Path, old: bytes, new: bytes) -> str:
    source.write_bytes(new)
    git(stable, "add", "agent-core/sample.py", "agent-core/other.py")
    git(stable, "commit", "-m", "verified preview")
    return git(stable, "rev-parse", "HEAD")


def call(stable, sandbox, commit, old, new, *, cancelled=lambda: False):
    return sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/sample.py": (old, new)}, cancelled=cancelled)


def test_applies_only_promoted_commit_to_registered_sandbox(repos):
    stable, sandbox, source, target, parent = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    result = call(stable, sandbox, commit, old, new)
    assert result["status"] == "applied"
    assert target.read_bytes() == new
    assert git(sandbox, "diff", "--cached", "--name-only") == ""
    assert git(sandbox, "rev-parse", "HEAD") == parent


def test_preserves_independent_sandbox_hunk(repos):
    stable, sandbox, source, target, _ = repos
    old = b"left = 1\n\nright = 1\n"
    new = b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    target.write_bytes(b"left = 1\n\nright = 9\n")
    result = call(stable, sandbox, commit, old, new)
    assert result["status"] == "applied"
    assert target.read_bytes() == b"left = 2\n\nright = 9\n"


def test_already_present_returns_no_change(repos):
    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    target.write_bytes(new)
    result = call(stable, sandbox, commit, old, new)
    assert result["status"] == "no_change"
    assert target.read_bytes() == new


def test_overlapping_hunk_refuses_without_overwrite(repos):
    stable, sandbox, source, target, _ = repos
    old = b"left = 1\n\nright = 1\n"
    new = b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    target.write_bytes(b"left = 3\n\nright = 1\n")
    before = target.read_bytes()
    result = call(stable, sandbox, commit, old, new)
    assert result["status"] == "conflict"
    assert target.read_bytes() == before


def test_refuses_receipt_not_matching_commit_parent_and_tree(repos):
    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    result = call(stable, sandbox, commit, b"wrong base\n", new)
    assert result["status"] == "refused"
    assert target.read_bytes() == old


def test_cancellation_is_checked_before_any_write(repos):
    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    result = call(stable, sandbox, commit, old, new, cancelled=lambda: True)
    assert result["status"] == "cancelled"
    assert target.read_bytes() == old





def test_refuses_promoted_commit_not_reachable_from_stable_head(repos):
    stable, sandbox, source, target, parent = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    git(stable, "reset", "--hard", parent)
    result = call(stable, sandbox, commit, old, new)
    assert result["status"] == "refused"
    assert target.read_bytes() == old


def test_receipt_allowlist_syncs_only_owned_subset_of_commit(repos):
    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    other = source.parent / "other.py"
    other_old, other_new = other.read_bytes(), b"keep = False\n"
    source.write_bytes(new)
    other.write_bytes(other_new)
    git(stable, "add", "agent-core/sample.py", "agent-core/other.py")
    git(stable, "commit", "-m", "verified scoped preview")
    commit = git(stable, "rev-parse", "HEAD")
    result = sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/sample.py": (old, new)}, cancelled=lambda: False)
    assert result["status"] == "applied"
    assert target.read_bytes() == new
    assert (sandbox / "agent-core" / "other.py").read_bytes() == other_old


def test_refuses_receipt_path_not_changed_by_promoted_commit(repos):
    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, old, new)
    result = sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/other.py": (b"keep = True\n", b"keep = False\n")},
        cancelled=lambda: False)
    assert result["status"] == "refused"
    assert target.read_bytes() == old


def test_deletion_and_modification_are_applied_from_exact_receipt(repos):
    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    other = source.parent / "other.py"
    removed = other.read_bytes()
    source.write_bytes(new)
    other.unlink()
    git(stable, "add", "agent-core/sample.py", "agent-core/other.py")
    git(stable, "commit", "-m", "verified delete")
    commit = git(stable, "rev-parse", "HEAD")
    result = sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/sample.py": (old, new), "agent-core/other.py": (removed, None)},
        cancelled=lambda: False)
    assert result["status"] == "applied"
    assert target.read_bytes() == new
    assert not (sandbox / "agent-core" / "other.py").exists()


def test_failed_multi_file_install_rolls_back_owned_writes(repos, monkeypatch):
    import self_evolution_preview_sync as module

    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    other = source.parent / "other.py"
    other_old, other_new = other.read_bytes(), b"keep = False\n"
    source.write_bytes(new)
    other.write_bytes(other_new)
    git(stable, "add", "agent-core/sample.py", "agent-core/other.py")
    git(stable, "commit", "-m", "verified two-file preview")
    commit = git(stable, "rev-parse", "HEAD")
    original_replace = module.os.replace
    calls = 0

    def fail_second_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected replace failure")
        return original_replace(src, dst)

    monkeypatch.setattr(module.os, "replace", fail_second_replace)
    result = sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/sample.py": (old, new), "agent-core/other.py": (other_old, other_new)},
        cancelled=lambda: False)
    assert result["status"] == "refused"
    assert target.read_bytes() == old
    assert (sandbox / "agent-core" / "other.py").read_bytes() == other_old



def test_replace_that_writes_then_raises_is_rolled_back(repos, monkeypatch):
    import self_evolution_preview_sync as module

    stable, sandbox, source, target, _ = repos
    old, new = b"left = 1\n\nright = 1\n", b"left = 2\n\nright = 1\n"
    other = source.parent / "other.py"
    other_old, other_new = other.read_bytes(), b"keep = False\n"
    source.write_bytes(new)
    other.write_bytes(other_new)
    git(stable, "add", "agent-core/sample.py", "agent-core/other.py")
    git(stable, "commit", "-m", "verified two-file preview")
    commit = git(stable, "rev-parse", "HEAD")
    original_replace = module.os.replace
    calls = 0

    def replace_then_fail_second(src, dst):
        nonlocal calls
        calls += 1
        result = original_replace(src, dst)
        if calls == 2:
            raise OSError("injected post-replace failure")
        return result

    monkeypatch.setattr(module.os, "replace", replace_then_fail_second)
    result = sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/sample.py": (old, new), "agent-core/other.py": (other_old, other_new)},
        cancelled=lambda: False)
    assert result["status"] == "refused"
    assert target.read_bytes() == old
    assert (sandbox / "agent-core" / "other.py").read_bytes() == other_old
    assert git(sandbox, "diff", "--cached", "--name-only") == ""
    assert git(sandbox, "rev-parse", "HEAD") == git(stable, "rev-parse", f"{commit}^")



def test_new_file_is_applied_from_promoted_commit(repos):
    stable, sandbox, source, target, _ = repos
    added = source.parent / "added.py"
    content = b"created = True\n"
    added.write_bytes(content)
    git(stable, "add", "agent-core/added.py")
    git(stable, "commit", "-m", "verified added file")
    commit = git(stable, "rev-parse", "HEAD")
    result = sync_promoted_preview(stable, sandbox, commit,
        {"agent-core/added.py": (None, content)}, cancelled=lambda: False)
    assert result["status"] == "applied"
    assert (sandbox / "agent-core" / "added.py").read_bytes() == content


def test_return_sync_rebinds_a_preview_with_sandbox_only_content(repos):
    stable, sandbox, source, target, _ = repos
    base = b'left = 1\n\nright = 1\n'
    owned_before = base + b'\n# sandbox-only\n'
    owned_after = b'left = 2\n\nright = 1\n\n# sandbox-only\n'
    commit = promote(stable, source, base, b'left = 2\n\nright = 1\n')
    target.write_bytes(owned_after)
    result = sync_promoted_preview(stable, sandbox, commit,
        {'agent-core/sample.py': (owned_before, owned_after)}, cancelled=lambda: False)
    assert result['status'] == 'no_change', result
    assert target.read_bytes() == owned_after


def test_mixed_ending_preview_receipt_is_no_change_without_rewriting(repos):
    stable, sandbox, source, target, _ = repos
    stable_old = b"left = 1\n\nright = 1\n"
    preview_before = b"left = 1\r\n\r\nright = 1\n"
    preview_after = b"left = 2\r\n\r\nright = 1\n"
    promoted = b"left = 2\n\nright = 1\n"
    commit = promote(stable, source, stable_old, promoted)
    target.write_bytes(preview_after)

    result = call(stable, sandbox, commit, preview_before, preview_after)

    assert result["status"] == "no_change"
    assert target.read_bytes() == preview_after
