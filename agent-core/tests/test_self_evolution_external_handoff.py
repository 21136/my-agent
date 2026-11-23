from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from self_evolution_external_handoff import (
    SafeCandidate,
    _valid_path,
    list_external_candidates,
    pin_external_candidate,
    promote_external_candidate,
)

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test Committer",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], env=GIT_ENV, check=check,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return result.stdout.decode("utf-8", "strict").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "stable"
    root.mkdir()
    git(root, "init", "--initial-branch=main")
    git(root, "config", "core.autocrlf", "false")
    (root / "agent-core").mkdir()
    (root / "agent-core" / "existing.py").write_bytes(b"VALUE = 1\n")
    (root / "agent-core" / "independent.py").write_bytes(b"KEEP = 0\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "stable base")
    return root


def make_candidate(root: Path, *, path="agent-core/existing.py", content=b"VALUE = 2\n",
                   title="Improve existing module") -> str:
    parent = git(root, "rev-parse", "HEAD")
    target = root / Path(*path.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    git(root, "add", "--", path)
    git(root, "commit", "-m", title)
    commit = git(root, "rev-parse", "HEAD")
    git(root, "reset", "--hard", parent)
    return commit


def pin(root: Path, commit: str) -> SafeCandidate:
    return pin_external_candidate(root, commit)


def test_pin_is_idempotent_and_listing_exposes_only_valid_named_refs(repo: Path):
    commit = make_candidate(repo)
    first = pin(repo, commit)
    second = pin(repo, commit)

    assert first == second == SafeCandidate(commit=commit, title="Improve existing module")
    assert list_external_candidates(repo) == (first,)
    assert git(repo, "rev-parse", f"refs/my-agent/handoff/{commit}") == commit


def test_pin_rejects_changes_outside_scope_and_leaves_refs_unchanged(repo: Path):
    commit = make_candidate(repo, path="agent-core/tools/helper.py", content=b"# unrelated\n")

    with pytest.raises((ValueError, RuntimeError)):
        pin_external_candidate(repo, commit)

    assert list_external_candidates(repo) == ()
    assert git(repo, "show-ref", "--verify", f"refs/my-agent/handoff/{commit}", check=False) == ""


def test_promote_verifies_then_requires_exact_approval_and_preserves_unrelated_dirt(repo: Path):
    commit = make_candidate(repo)
    pin(repo, commit)
    (repo / "agent-core" / "independent.py").write_bytes(b"UNSTAGED = True\n")
    (repo / "agent-core" / "other.py").write_bytes(b"STAGED = True\n")
    git(repo, "add", "agent-core/other.py")
    (repo / "untracked.txt").write_text("keep\n", encoding="utf-8")
    head_before = git(repo, "rev-parse", "HEAD")
    verifier_calls = []
    prompts = []

    class Verification:
        passed = True
        summary = "syntax only; no execution"

    def verify(image, baseline, projected, *, cancelled):
        verifier_calls.append((image, baseline, projected, cancelled()))
        return Verification()

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda text: prompts.append(text) or True,
        cancelled=lambda: False, _verifier=verify,
    )

    assert result.status == "promoted", result
    assert result.commit == git(repo, "rev-parse", "HEAD") != head_before
    assert len(verifier_calls) == 1
    assert verifier_calls[0][0] == "python:verified"
    assert verifier_calls[0][1] == {"agent-core/existing.py": b"VALUE = 1\n"}
    assert verifier_calls[0][2] == {"agent-core/existing.py": b"VALUE = 2\n"}
    from self_evolution_external_handoff import EXTERNAL_HANDOFF_REVIEW_PREFIX
    import json
    assert prompts[0].startswith(EXTERNAL_HANDOFF_REVIEW_PREFIX)
    review = json.loads(prompts[0][len(EXTERNAL_HANDOFF_REVIEW_PREFIX):])
    assert review["check"] == "isolated_syntax_only"
    assert review["files"][0]["path"] == "agent-core/existing.py"
    assert "-VALUE = 1" in review["files"][0]["diff"]
    assert "+VALUE = 2" in review["files"][0]["diff"]
    assert git(repo, "show", ":agent-core/other.py") == "STAGED = True"
    assert (repo / "agent-core" / "existing.py").read_bytes() == b"VALUE = 2\n"
    assert (repo / "untracked.txt").read_text(encoding="utf-8") == "keep\n"
    assert (repo / "agent-core" / "independent.py").read_bytes() == b"UNSTAGED = True\n"


def test_rejected_approval_performs_no_stable_mutation(repo: Path):
    commit = make_candidate(repo)
    pin(repo, commit)
    before_head = git(repo, "rev-parse", "HEAD")
    before_index = (repo / ".git" / "index").read_bytes()
    prompts = []

    class Verification:
        passed = True
        summary = "syntax only; no execution"

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda text: prompts.append(text) or False,
        cancelled=lambda: False,
        _verifier=lambda *_args, **_kwargs: Verification(),
    )

    assert result.status == "blocked"
    assert result.commit is None
    assert prompts
    assert git(repo, "rev-parse", "HEAD") == before_head
    assert (repo / ".git" / "index").read_bytes() == before_index
    assert (repo / "agent-core" / "existing.py").read_bytes() == b"VALUE = 1\n"


def test_verifier_failure_never_prompts_or_writes(repo: Path):
    commit = make_candidate(repo)
    pin(repo, commit)
    head = git(repo, "rev-parse", "HEAD")
    approved = []

    class Verification:
        passed = False
        summary = "syntax diagnostics failed"

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda text: approved.append(text) or True,
        cancelled=lambda: False,
        _verifier=lambda *_args, **_kwargs: Verification(),
    )

    assert result.status == "failed"
    assert approved == []
    assert git(repo, "rev-parse", "HEAD") == head


def test_cancellation_and_wrong_commit_authority_are_noops(repo: Path):
    commit = make_candidate(repo)
    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda _text: True, cancelled=lambda: True,
        _verifier=lambda *_args, **_kwargs: pytest.fail("cancelled before verification"),
    )
    assert result.status == "blocked" and result.commit is None
    rejected = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda _text: True,
        cancelled=lambda: False,
        _verifier=lambda *_args, **_kwargs: pytest.fail("un-pinned commit was trusted"),
    )
    assert rejected.status == "blocked" and rejected.commit is None


def test_rejects_deletes_merges_bootstrap_and_invisible_approval_text(repo: Path):
    parent = git(repo, "rev-parse", "HEAD")
    git(repo, "rm", "agent-core/existing.py")
    git(repo, "commit", "-m", "Delete module")
    delete_commit = git(repo, "rev-parse", "HEAD")
    git(repo, "reset", "--hard", parent)
    with pytest.raises((ValueError, RuntimeError)):
        pin_external_candidate(repo, delete_commit)

    for bad_path in ("agent-core/tests/conftest.py", "agent-core/__init__.py", "agent-core/sitecustomize.py"):
        candidate = make_candidate(repo, path=bad_path, content=b"# ok\n", title="Add test")
        with pytest.raises((ValueError, RuntimeError)):
            pin_external_candidate(repo, candidate)

    allowed_test = make_candidate(repo, path="agent-core/tests/test_external_case.py", content=b"assert True\n", title="Add focused test")
    assert pin_external_candidate(repo, allowed_test).commit == allowed_test

    invisible = make_candidate(repo, title="Review \u202E this")
    with pytest.raises((ValueError, RuntimeError)):
        pin_external_candidate(repo, invisible)


def test_approval_mutation_of_head_is_detected_before_any_commit(repo: Path):
    commit = make_candidate(repo)
    pin(repo, commit)
    before = git(repo, "rev-parse", "HEAD")

    class Verification:
        passed = True
        summary = "syntax only; no execution"

    def approve(_text):
        (repo / "README.md").write_text("concurrent\n", encoding="utf-8")
        git(repo, "add", "README.md")
        git(repo, "commit", "-m", "concurrent stable update")
        return True

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=approve, cancelled=lambda: False,
        _verifier=lambda *_args, **_kwargs: Verification(),
    )

    assert result.status == "blocked"
    assert result.commit is None
    assert git(repo, "rev-parse", "HEAD") != before
    assert git(repo, "log", "-1", "--format=%s") == "concurrent stable update"
    assert (repo / "agent-core" / "existing.py").read_bytes() == b"VALUE = 1\n"



def test_identical_new_file_already_in_stable_tree_is_no_change(repo: Path):
    commit = make_candidate(repo, path="agent-core/new_module.py", content=b"VALUE = 7\n")
    (repo / "agent-core" / "new_module.py").write_bytes(b"VALUE = 7\n")
    git(repo, "add", "agent-core/new_module.py")
    git(repo, "commit", "-m", "Independently add same module")
    pin(repo, commit)

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda _text: pytest.fail("no-op prompted"),
        cancelled=lambda: False, _verifier=lambda *_args, **_kwargs: pytest.fail("no-op verified"),
    )

    assert result.status == "no_change"
    assert result.commit is None


def test_exact_approval_marks_missing_final_newline(repo: Path):
    commit = make_candidate(repo, content=b"VALUE = 2")
    pin(repo, commit)
    prompts = []

    class Verification:
        passed = True
        summary = "syntax only; no execution"

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda text: prompts.append(text) or False,
        cancelled=lambda: False, _verifier=lambda *_args, **_kwargs: Verification(),
    )

    assert result.status == "blocked"
    from self_evolution_external_handoff import EXTERNAL_HANDOFF_REVIEW_PREFIX
    import json
    assert prompts[0].startswith(EXTERNAL_HANDOFF_REVIEW_PREFIX)
    review = json.loads(prompts[0][len(EXTERNAL_HANDOFF_REVIEW_PREFIX):])
    diff = review["files"][0]["diff"]
    assert "-VALUE = 1\n" in diff
    assert "+VALUE = 2\n" in diff
    assert r"\ No newline at end of file" in diff


def test_five_path_projection_includes_added_test_file(repo: Path):
    parent = git(repo, "rev-parse", "HEAD")
    files = {
        "agent-core/existing.py": b"VALUE = 2\n",
        "agent-core/independent.py": b"KEEP = 1\n",
        "agent-core/new_one.py": b"ONE = 1\n",
        "agent-core/new_two.py": b"TWO = 2\n",
        "agent-core/tests/test_external_added.py": b"def test_added():\n    assert True\n",
    }
    for path, content in files.items():
        target = repo / Path(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    git(repo, "add", "--", *files)
    git(repo, "commit", "-m", "Five scoped handoff paths")
    commit = git(repo, "rev-parse", "HEAD")
    git(repo, "reset", "--hard", parent)
    pin(repo, commit)
    seen = {}

    class Verification:
        passed = True
        summary = "syntax only; no execution"

    def verify(_image, baseline, projected, *, cancelled):
        seen.update(projected)
        assert baseline == {
            "agent-core/existing.py": b"VALUE = 1\n",
            "agent-core/independent.py": b"KEEP = 0\n",
        }
        return Verification()

    result = promote_external_candidate(
        repo, commit, image="python:verified", approve=lambda _text: True,
        cancelled=lambda: False, _verifier=verify,
    )

    assert result.status == "promoted", result
    assert set(seen) == set(files)
    assert (repo / "agent-core" / "tests" / "test_external_added.py").read_bytes() == files[
        "agent-core/tests/test_external_added.py"
    ]


def test_rejects_windows_reserved_path_stems():
    assert not _valid_path("agent-core/CON.py")
    assert not _valid_path("agent-core/prn.py")
    assert not _valid_path("agent-core/AUX.py")
    assert not _valid_path("agent-core/NUL.py")
    assert not _valid_path("agent-core/COM1.py")
    assert not _valid_path("agent-core/LPT9.py")


@pytest.mark.parametrize("content", [b"VALUE = 1\r", b"VALUE = 1\f\n"])
def test_rejects_ambiguous_line_controls(repo: Path, content: bytes):
    commit = make_candidate(repo, path="agent-core/odd.py", content=content)
    with pytest.raises(ValueError):
        pin_external_candidate(repo, commit)
