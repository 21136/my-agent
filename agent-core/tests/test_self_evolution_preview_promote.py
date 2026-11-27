from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from self_evolution_preview_promote import FixedDesktopVerifier, promote_preview
from self_evolution_stable_promote import StablePromoter

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test Committer",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], env=GIT_ENV, check=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout.decode("utf-8").strip()


@pytest.fixture
def stable(tmp_path: Path) -> Path:
    root = tmp_path / "stable"
    root.mkdir()
    git(root, "init", "--initial-branch=main")
    (root / "desktop/src").mkdir(parents=True)
    (root / "desktop/src/app.ts").write_bytes(b"const A = 1;\nconst B = 2;\n")
    (root / "desktop/src/other.ts").write_bytes(b"export const stable = true;\n")
    (root / "README.md").write_bytes(b"base\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    return root


def verifier_that(passed: bool = True, observe=None):
    def verify(candidate: Mapping[str, bytes | None]):
        if observe is not None:
            observe(candidate)
        return passed
    return verify


def test_projects_only_recorded_change_onto_latest_stable_and_preserves_dirt(stable: Path):
    path = "desktop/src/app.ts"
    (stable / path).write_bytes(b"const A = 1;\nconst B = 2;\nconst C = 3;\n")
    (stable / "README.md").write_bytes(b"staged unrelated\n")
    git(stable, "add", "README.md")
    (stable / "desktop/src/other.ts").write_bytes(b"unstaged unrelated\n")
    (stable / "untracked.txt").write_bytes(b"keep\n")
    observed = {}
    changes = {path: (b"const A = 1;\nconst B = 2;\n", b"const A = 9;\nconst B = 2;\n")}
    result = promote_preview(stable, changes, verify=verifier_that(observe=lambda value: observed.update(value)),
                             approve=lambda summary: True, cancelled=lambda: False)
    assert result["status"] == "promoted", result
    assert result["commit"] == git(stable, "rev-parse", "HEAD")
    assert observed[path] == b"const A = 9;\nconst B = 2;\n"
    assert (stable / path).read_bytes() == b"const A = 9;\nconst B = 2;\nconst C = 3;\n"
    assert git(stable, "show", ":README.md") == "staged unrelated"
    assert (stable / "desktop/src/other.ts").read_bytes() == b"unstaged unrelated\n"
    assert (stable / "untracked.txt").read_bytes() == b"keep\n"


def test_requires_bounded_exact_approval_before_stable_write(stable: Path):
    path = "desktop/src/app.ts"
    changes = {path: (b"const A = 1;\nconst B = 2;\n", b"const A = 9;\nconst B = 2;\n")}
    head_before = git(stable, "rev-parse", "HEAD")
    prompt = []
    result = promote_preview(stable, changes, verify=verifier_that(),
                             approve=lambda summary: prompt.append(summary) or False,
                             cancelled=lambda: False)
    assert result["status"] == "blocked"
    assert result["commit"] is None
    assert len(prompt) == 1 and len(prompt[0]) <= 32 * 1024
    assert "--- stable/desktop/src/app.ts" in prompt[0]
    assert "+++ candidate/desktop/src/app.ts" in prompt[0]
    assert "@@" in prompt[0]
    assert "-const A = 1;" in prompt[0] and "+const A = 9;" in prompt[0]
    assert "candidate_sha256" not in prompt[0]
    assert git(stable, "rev-parse", "HEAD") == head_before
    assert (stable / path).read_bytes() == b"const A = 1;\nconst B = 2;\n"


def test_verifier_failure_never_calls_approval_or_writes(stable: Path):
    path = "desktop/src/app.ts"
    head_before = git(stable, "rev-parse", "HEAD")
    approved = []
    result = promote_preview(stable, {path: (b"const A = 1;\nconst B = 2;\n", b"bad\n")},
                             verify=verifier_that(False), approve=lambda text: approved.append(text) or True,
                             cancelled=lambda: False)
    assert result["status"] == "failed"
    assert approved == []
    assert git(stable, "rev-parse", "HEAD") == head_before


@pytest.mark.parametrize("path, before, after", [
    ("agent-core/app.py", b"x", b"y"),
    ("desktop/src/app.ts", b"wrong before", b"new"),
    ("desktop/src/app.ts", b"const A = 1;\nconst B = 2;\n", None),
])
def test_rejects_unsupported_or_stale_recorded_changes(stable: Path, path, before, after):
    head_before = git(stable, "rev-parse", "HEAD")
    result = promote_preview(stable, {path: (before, after)}, verify=verifier_that(),
                             approve=lambda summary: True, cancelled=lambda: False)
    assert result["status"] in {"blocked", "no_change"}
    if after is None:
        assert result["status"] == "blocked"
        assert "deletions are not enabled" in result["detail"]
    assert result["commit"] is None
    assert git(stable, "rev-parse", "HEAD") == head_before


def test_rejects_unmerged_same_region_instead_of_silently_overwriting(stable: Path):
    path = "desktop/src/app.ts"
    (stable / path).write_bytes(b"const A = 7;\nconst B = 2;\n")
    git(stable, "add", path)
    git(stable, "commit", "-m", "stable edit")
    head_before = git(stable, "rev-parse", "HEAD")
    result = promote_preview(stable, {path: (b"const A = 1;\nconst B = 2;\n", b"const A = 9;\nconst B = 2;\n")},
                             verify=verifier_that(), approve=lambda summary: True,
                             cancelled=lambda: False)
    assert result["status"] == "blocked"
    assert result["commit"] is None
    assert git(stable, "rev-parse", "HEAD") == head_before
    assert (stable / path).read_bytes() == b"const A = 7;\nconst B = 2;\n"



def test_changed_affected_file_during_approval_is_preserved(stable: Path):
    path = "desktop/src/app.ts"
    concurrent = b"const A = 77;\nconst B = 2;\n"
    def approve(_summary: str) -> bool:
        (stable / path).write_bytes(concurrent)
        return True
    result = promote_preview(stable, {path: (b"const A = 1;\nconst B = 2;\n", b"const A = 9;\nconst B = 2;\n")},
                             verify=verifier_that(), approve=approve, cancelled=lambda: False)
    assert result["status"] == "blocked"
    assert result["commit"] is None
    assert (stable / path).read_bytes() == concurrent


def test_default_fixed_verifier_fails_closed_without_trusted_runtime(stable: Path):
    approved = []
    result = promote_preview(stable, {"desktop/src/app.ts": (b"const A = 1;\nconst B = 2;\n", b"const A = 9;\nconst B = 2;\n")},
                             approve=lambda summary: approved.append(summary) or True,
                             cancelled=lambda: False)
    assert result["status"] == "failed"
    assert result["commit"] is None
    assert approved == []


def test_fixed_verifier_uses_lock_pinned_tsc_without_symlink(stable: Path):
    import shutil
    sandbox = Path(__file__).resolve().parents[2]
    installed_typescript = sandbox / "desktop/node_modules/typescript"
    if not (installed_typescript / "lib/typescript.js").is_file():
        pytest.skip("the pinned TypeScript package is not installed")
    modules = stable / "desktop/node_modules"
    (modules / "typescript").parent.mkdir(parents=True)
    shutil.copytree(installed_typescript, modules / "typescript")
    snapshot = {
        "desktop/tsconfig.json": b'{"compilerOptions":{"strict":true,"noEmit":true,"skipLibCheck":true,"target":"ES2022","lib":["ES2022","DOM","DOM.Iterable"]},"include":["src"]}',
        "desktop/package-lock.json": b'{"lockfileVersion":3,"packages":{"node_modules/typescript":{"version":"5.9.3"}}}',
        "desktop/src/calculator.ts": b'import { isEvolutionConversationId } from "../electron/evolution/conversation-id";\nexport const add = (a: number, b: number): number => isEvolutionConversationId(a) ? a + b : b;\n',
        "desktop/electron/evolution/conversation-id.ts": b"export const isEvolutionConversationId = (v: unknown): v is number => typeof v === \"number\";\n",
    }
    assert FixedDesktopVerifier(stable, promoter=None)(snapshot) is True


def test_fixed_verifier_rejects_unpinned_or_invalid_candidate(stable: Path):
    from self_evolution_preview_promote import FixedDesktopVerifier
    snapshot = {
        "desktop/tsconfig.json": b'{"compilerOptions":{"noEmit":true},"include":["src"]}',
        "desktop/package-lock.json": b'{"lockfileVersion":3,"packages":{"node_modules/typescript":{"version":"5.9.3"}}}',
        "desktop/src/calculator.ts": b"export const add = (a: number, b: number): number => a +;\n",
    }
    assert FixedDesktopVerifier(stable, promoter=None)(snapshot) is False



def test_promotes_new_source_file_creates_directories_and_preserves_other_work(stable: Path):
    path = "desktop/src/calculator/add.ts"
    (stable / "README.md").write_bytes(b"staged unrelated\n")
    git(stable, "add", "README.md")
    (stable / "desktop/src/other.ts").write_bytes(b"unstaged unrelated\n")
    (stable / "untracked.txt").write_bytes(b"untracked unrelated\n")
    seen = {}
    prompts = []
    result = promote_preview(
        stable, {path: (None, b"export const add = (a: number, b: number) => a + b;\n")},
        verify=verifier_that(observe=lambda candidate: seen.update(candidate)),
        approve=lambda patch: prompts.append(patch) or True, cancelled=lambda: False)
    assert result["status"] == "promoted", result
    assert (stable / path).read_bytes() == b"export const add = (a: number, b: number) => a + b;\n"
    assert git(stable, "show", f"HEAD:{path}") == "export const add = (a: number, b: number) => a + b;"
    assert "--- /dev/null" in prompts[0]
    assert "+++ candidate/desktop/src/calculator/add.ts" in prompts[0]
    assert "export const add" in prompts[0]
    assert seen[path] == b"export const add = (a: number, b: number) => a + b;\n"
    assert git(stable, "show", ":README.md") == "staged unrelated"
    assert (stable / "desktop/src/other.ts").read_bytes() == b"unstaged unrelated\n"
    assert (stable / "untracked.txt").read_bytes() == b"untracked unrelated\n"


def test_missing_target_created_during_approval_is_never_overwritten(stable: Path):
    path = "desktop/src/calculator/add.ts"
    concurrent = b"operator-created file\n"
    head_before = git(stable, "rev-parse", "HEAD")
    def approve(_patch: str) -> bool:
        (stable / path).parent.mkdir(parents=True)
        (stable / path).write_bytes(concurrent)
        return True
    result = promote_preview(stable, {path: (None, b"export const add = 1;\n")},
                             verify=verifier_that(), approve=approve, cancelled=lambda: False)
    assert result["status"] == "blocked"
    assert result["commit"] is None
    assert git(stable, "rev-parse", "HEAD") == head_before
    assert (stable / path).read_bytes() == concurrent


def test_failed_index_exchange_rolls_back_new_file_and_created_directories(stable: Path, monkeypatch):
    path = "desktop/src/calculator/nested/add.ts"
    (stable / "README.md").write_bytes(b"staged unrelated\n")
    git(stable, "add", "README.md")
    original_head = git(stable, "rev-parse", "HEAD")
    original_index = (stable / ".git/index").read_bytes()
    original_persist = StablePromoter._persist_journal
    injected = {"done": False}
    def fail_once(self, journal_dir, manifest):
        original_persist(self, journal_dir, manifest)
        if manifest.get("phase") == "index_installed" and not injected["done"]:
            injected["done"] = True
            raise OSError("injected post-index failure")
    monkeypatch.setattr(StablePromoter, "_persist_journal", fail_once)
    result = promote_preview(stable, {path: (None, b"export const add = 1;\n")},
                             verify=verifier_that(), approve=lambda _patch: True,
                             cancelled=lambda: False)
    assert result["status"] == "failed", result
    assert injected["done"]
    assert git(stable, "rev-parse", "HEAD") == original_head
    assert (stable / ".git/index").read_bytes() == original_index
    assert not (stable / path).exists()
    assert not (stable / "desktop/src/calculator").exists()
    assert not list((stable / ".git").glob("stable-promote-recovery-*/journal.json"))


def test_new_target_race_at_create_uses_exclusive_file_creation(stable: Path, monkeypatch):
    import self_evolution_stable_promote as transaction
    path = "desktop/src/calculator/add.ts"
    concurrent = b"raced creator\n"
    original_open = transaction.os.open
    armed = {"value": False}
    def racing_open(file, flags, mode=0o777, *, dir_fd=None):
        if armed["value"] and Path(file) == stable / path:
            armed["value"] = False
            Path(file).write_bytes(concurrent)
        if dir_fd is None:
            return original_open(file, flags, mode)
        return original_open(file, flags, mode, dir_fd=dir_fd)
    monkeypatch.setattr(transaction.os, "open", racing_open)
    # Arm after transaction snapshots and approval, immediately before the exclusive target create.
    from self_evolution_preview_promote import _PreviewPromoter
    original_create_dirs = StablePromoter._create_missing_directories
    def arm_after_directories(self, root, snapshot, manifest, journal_dir):
        original_create_dirs(self, root, snapshot, manifest, journal_dir)
        armed["value"] = True
    monkeypatch.setattr(StablePromoter, "_create_missing_directories", arm_after_directories)
    head_before = git(stable, "rev-parse", "HEAD")
    result = promote_preview(stable, {path: (None, b"export const add = 1;\n")},
                             verify=verifier_that(), approve=lambda _patch: True,
                             cancelled=lambda: False)
    assert result["status"] == "blocked"
    assert git(stable, "rev-parse", "HEAD") == head_before
    assert (stable / path).read_bytes() == concurrent


def test_git_uses_trusted_absolute_executable_and_detached_safe_stdin(tmp_path: Path, monkeypatch):
    import self_evolution_stable_promote as git_module
    executable = (tmp_path / "trusted-git.exe").resolve()
    monkeypatch.setattr(git_module, "_git_executable", lambda: executable, raising=False)
    observed = {}
    def fake_run(command, **kwargs):
        observed["command"] = command
        observed.update(kwargs)
        if hasattr(kwargs.get("stdout"), "write"):
            kwargs["stdout"].write(b"ok")
        return subprocess.CompletedProcess(command, 0, b"", b"")
    monkeypatch.setattr(git_module.subprocess, "run", fake_run)
    assert StablePromoter(tmp_path, policy=None)._git(tmp_path, "rev-parse", "HEAD") == b"ok"
    assert observed["command"][0] == "git"
    assert observed["executable"] == str(executable)
    assert Path(observed["executable"]).is_absolute()
    assert observed["stdin"] is subprocess.DEVNULL


def test_git_timeout_exposes_sanitized_operation_and_failure_type(tmp_path: Path, monkeypatch):
    import self_evolution_stable_promote as git_module
    executable = (tmp_path / "trusted-git.exe").resolve()
    monkeypatch.setattr(git_module, "_git_executable", lambda: executable, raising=False)
    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=30)
    monkeypatch.setattr(git_module.subprocess, "run", timeout)
    with pytest.raises(RuntimeError) as caught:
        StablePromoter(tmp_path, policy=None)._git(tmp_path, "rev-parse", "--verify", "HEAD")
    assert getattr(caught.value, "operation", None) == "rev-parse"
    assert getattr(caught.value, "failure_type", None) == "timeout"
    assert "rev-parse" in str(caught.value) and "timeout" in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


def test_git_nonzero_failure_does_not_expose_stderr_paths(tmp_path: Path, monkeypatch):
    import self_evolution_stable_promote as git_module
    executable = (tmp_path / "trusted-git.exe").resolve()
    monkeypatch.setattr(git_module, "_git_executable", lambda: executable, raising=False)
    def failed(command, **kwargs):
        return subprocess.CompletedProcess(command, 128, b"", f"fatal: {tmp_path} private detail".encode())
    monkeypatch.setattr(git_module.subprocess, "run", failed)
    with pytest.raises(RuntimeError) as caught:
        StablePromoter(tmp_path, policy=None)._git(tmp_path, "rev-parse", "HEAD")
    assert getattr(caught.value, "operation", None) == "rev-parse"
    assert getattr(caught.value, "failure_type", None) == "exit"
    assert str(tmp_path) not in str(caught.value)
    assert "private detail" not in str(caught.value)



def test_merge_file_uses_the_shared_bounded_git_operation(tmp_path: Path, monkeypatch):
    observed = {}
    def bounded(self, root, args, *, env, timeout, input_bytes=None, operation=None):
        observed.update({"root": root, "args": args, "env": env, "timeout": timeout,
                         "input_bytes": input_bytes, "operation": operation})
        return subprocess.CompletedProcess(["trusted-git.exe", *args], 0, b"merged\n", b"")
    monkeypatch.setattr(StablePromoter, "_run_git_operation", bounded, raising=False)
    result = StablePromoter(tmp_path, policy=None)._merge(
        tmp_path, "desktop/src/a.ts", b"base\n", b"stable\n", b"preview\n")
    assert result == b"merged\n"
    assert observed["args"][0] == "merge-file"
    assert observed["operation"] == "merge-file"
    assert observed["timeout"] == 15
    assert observed["input_bytes"] is None


def test_desktop_snapshot_reads_many_blobs_with_one_bounded_batch(stable: Path, monkeypatch):
    from self_evolution_preview_promote import _PreviewPromoter
    for index in range(80):
        path = stable / "desktop/src/generated" / f"module_{index:03}.ts"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"export const value_{index} = {index};\n".encode())
    git(stable, "add", "desktop/src/generated")
    git(stable, "commit", "-m", "add renderer fixture sources")
    promoter = _PreviewPromoter(stable, policy=None)
    head = git(stable, "rev-parse", "HEAD")
    calls = []
    original_git = StablePromoter._git
    def count_git(self, root, *args, **kwargs):
        calls.append(args[0])
        return original_git(self, root, *args, **kwargs)
    monkeypatch.setattr(StablePromoter, "_git", count_git)
    snapshot = promoter._desktop_snapshot(stable, head, {})
    assert len(snapshot) == 82
    assert calls == ["ls-tree", "cat-file"]
