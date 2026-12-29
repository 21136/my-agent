from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from self_evolution_source_tools import dispatch_source_tool, source_tool_definitions


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    stable = tmp_path / "repo"
    stable.mkdir()
    git(stable, "init", "-b", "main")
    git(stable, "config", "user.email", "test@example.invalid")
    git(stable, "config", "user.name", "Test")
    (stable / "agent-core").mkdir()
    (stable / "agent-core" / "existing.py").write_text("stable source\n", encoding="utf-8")
    (stable / "data").mkdir()
    (stable / "data" / "state.json").write_text("stable private\n", encoding="utf-8")
    git(stable, "add", "agent-core/existing.py", "data/state.json")
    git(stable, "commit", "-m", "base")
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.parent.mkdir()
    git(stable, "worktree", "add", "-b", "experiment/sandbox", str(sandbox), "HEAD")
    return stable, sandbox


def invoke(stable: Path, name: str, args: dict, cancelled=lambda: False) -> dict:
    return dispatch_source_tool(stable, name, args, cancelled=cancelled)


def test_definitions_expose_only_bounded_source_tools():
    definitions = source_tool_definitions()
    names = {item["function"]["name"] for item in definitions}
    assert names == {"inspect_experiment_source", "edit_experiment_source"}
    assert all(item["function"]["parameters"]["additionalProperties"] is False for item in definitions)


def test_list_is_repo_relative_scoped_and_paginatable(repos):
    stable, sandbox = repos
    (sandbox / "agent-core" / "new.py").write_text("new\n", encoding="utf-8")
    (sandbox / "agent-core" / "notes.txt").write_text("private\n", encoding="utf-8")
    (sandbox / "data" / "hidden.py").write_text("private\n", encoding="utf-8")

    result = invoke(stable, "inspect_experiment_source", {"action": "list", "limit": 1, "offset": 0})

    assert result["status"] == "ok"
    assert result["paths"] == ["agent-core/existing.py"]
    assert result["has_more"] is True


def test_state_and_read_are_bounded_and_report_sha256(repos):
    stable, sandbox = repos
    content = "print('hello')\n"
    (sandbox / "agent-core" / "existing.py").write_bytes(content.encode("utf-8"))

    state = invoke(stable, "inspect_experiment_source", {"action": "state", "path": "agent-core/existing.py"})
    read = invoke(stable, "inspect_experiment_source", {"action": "read", "path": "agent-core/existing.py", "max_bytes": 32})

    assert state["size_bytes"] == len(content.encode())
    assert state["sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert read["content"] == content
    assert read["sha256"] == state["sha256"]


def test_create_replace_and_delete_require_safe_compare_and_swap(repos):
    stable, sandbox = repos
    created = invoke(stable, "edit_experiment_source", {"action": "create", "path": "agent-core/new.py", "content": "one\n"})
    assert created["status"] == "ok"
    target = sandbox / "agent-core" / "new.py"
    assert target.read_text(encoding="utf-8") == "one\n"

    digest = hashlib.sha256(b"one\n").hexdigest()
    replaced = invoke(stable, "edit_experiment_source", {"action": "replace", "path": "agent-core/new.py", "content": "two\n", "expected_sha256": digest})
    assert replaced["status"] == "ok"
    assert target.read_text(encoding="utf-8") == "two\n"

    deleted = invoke(stable, "edit_experiment_source", {"action": "delete", "path": "agent-core/new.py", "expected_sha256": hashlib.sha256(b"two\n").hexdigest()})
    assert deleted["status"] == "ok"
    assert not target.exists()


def test_expected_hash_mismatch_never_mutates_file(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "existing.py"
    before = target.read_bytes()

    replace = invoke(stable, "edit_experiment_source", {"action": "replace", "path": "agent-core/existing.py", "content": "overwrite", "expected_sha256": "0" * 64})
    delete = invoke(stable, "edit_experiment_source", {"action": "delete", "path": "agent-core/existing.py", "expected_sha256": "0" * 64})

    assert replace["status"] == delete["status"] == "rejected"
    assert target.read_bytes() == before


def test_mutations_touch_only_sandbox_and_never_stage(repos):
    stable, sandbox = repos
    stable_file = stable / "agent-core" / "existing.py"
    stable_before = stable_file.read_bytes()
    sandbox_file = sandbox / "agent-core" / "existing.py"
    sandbox_file.write_bytes(b"experiment version\n")
    index_path = Path(git(sandbox, "rev-parse", "--git-path", "index"))
    if not index_path.is_absolute():
        index_path = sandbox / index_path
    index_before = index_path.read_bytes()

    result = invoke(stable, "edit_experiment_source", {
        "action": "replace", "path": "agent-core/existing.py", "content": "changed\n",
        "expected_sha256": hashlib.sha256(b"experiment version\n").hexdigest(),
    })

    assert result["status"] == "ok"
    assert stable_file.read_bytes() == stable_before
    assert sandbox_file.read_bytes() == b"changed\n"
    assert index_path.read_bytes() == index_before


def test_stable_private_config_and_out_of_scope_paths_are_never_written(repos):
    stable, sandbox = repos
    original = (stable / "agent-core" / "existing.py").read_bytes()
    for path in ("agent-core/existing.py", "data/state.py", "agent-core/config/app.py", "../agent-core/new.py", ".git/config.py"):
        result = invoke(stable, "edit_experiment_source", {"action": "create", "path": path, "content": "bad"})
        assert result["status"] == "rejected", path
    assert (stable / "agent-core" / "existing.py").read_bytes() == original
    assert not (sandbox / "agent-core" / "existing.py").read_text(encoding="utf-8") == "bad"


def test_source_link_is_rejected_without_reading_or_writing_through_it(repos, tmp_path):
    stable, sandbox = repos
    outside = tmp_path / "outside.py"
    outside.write_text("do not touch\n", encoding="utf-8")
    link = sandbox / "agent-core" / "linked.py"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")

    result = invoke(stable, "edit_experiment_source", {"action": "replace", "path": "agent-core/linked.py", "content": "bad", "expected_sha256": hashlib.sha256(b"do not touch\n").hexdigest()})

    assert result["status"] == "rejected"
    assert outside.read_text(encoding="utf-8") == "do not touch\n"


def test_read_limit_and_required_compare_and_swap_hash_fail_closed(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "large.py"
    target.write_bytes(b"x" * 100)
    bounded_read = invoke(stable, "inspect_experiment_source", {"action": "read", "path": "agent-core/large.py", "max_bytes": 20})
    missing_hash = invoke(stable, "edit_experiment_source", {"action": "delete", "path": "agent-core/large.py"})

    assert bounded_read["status"] == "ok"
    assert len(bounded_read["content"].encode("utf-8")) <= 20
    assert missing_hash["status"] == "rejected"
    assert target.exists()


def test_cancellation_and_limits_fail_closed(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "new.py"
    result = invoke(stable, "edit_experiment_source", {"action": "create", "path": "agent-core/new.py", "content": "no",}, cancelled=lambda: True)
    assert result["status"] == "rejected"
    assert not target.exists()

    too_large = "x" * (2 * 1024 * 1024 + 1)
    result = invoke(stable, "edit_experiment_source", {"action": "create", "path": "agent-core/new.py", "content": too_large})
    assert result["status"] == "rejected"
    assert not target.exists()


def test_large_source_can_be_read_in_bounded_byte_pages_preserving_bom_and_crlf(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "large.py"
    prefix = b"\xef\xbb\xbf# header\r\n"
    body = ("value = '汉字'\r\n" * 60_000).encode("utf-8")
    raw = prefix + body
    target.write_bytes(raw)
    expected_digest = hashlib.sha256(raw).hexdigest()

    first = invoke(stable, "inspect_experiment_source", {
        "action": "read", "path": "agent-core/large.py", "offset_bytes": 0, "page_bytes": 4096,
    })
    second = invoke(stable, "inspect_experiment_source", {
        "action": "read", "path": "agent-core/large.py",
        "offset_bytes": first["next_offset_bytes"], "page_bytes": 4096,
    })

    assert first["status"] == second["status"] == "ok"
    assert first["content"].startswith("\ufeff# header\r\n")
    assert "\r\n" in first["content"]
    assert first["sha256"] == second["sha256"] == expected_digest
    assert first["size_bytes"] == len(raw) > 600_000
    assert len(first["content"].encode("utf-8")) <= 4096
    assert second["offset_bytes"] == first["next_offset_bytes"]
    assert first["next_offset_bytes"] > 0
    assert first["eof"] is False

    patched = invoke(stable, "edit_experiment_source", {
        "action": "replace_fragment", "path": "agent-core/large.py",
        "old_fragment": "# header\r\n", "replacement": "# edited\r\n",
        "expected_sha256": expected_digest,
    })
    updated = target.read_bytes()
    assert patched["status"] == "ok"
    assert len(updated) > 1024 * 1024
    assert updated.startswith(b"\xef\xbb\xbf# edited\r\n")
    assert updated.endswith(b"\r\n")


def test_paged_read_rejects_offset_inside_utf8_code_point(repos):
    stable, sandbox = repos
    (sandbox / "agent-core" / "utf8.py").write_bytes("a汉b".encode("utf-8"))

    result = invoke(stable, "inspect_experiment_source", {
        "action": "read", "path": "agent-core/utf8.py", "offset_bytes": 2, "page_bytes": 4,
    })

    assert result["status"] == "rejected"


def test_replace_fragment_requires_one_exact_match_and_preserves_file_bytes(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "fragment.py"
    original = b"\xef\xbb\xbffirst\r\nneedle = 1\r\nlast\r\n"
    target.write_bytes(original)
    digest = hashlib.sha256(original).hexdigest()

    result = invoke(stable, "edit_experiment_source", {
        "action": "replace_fragment", "path": "agent-core/fragment.py",
        "old_fragment": "needle = 1\r\n", "replacement": "needle = 2\r\n",
        "expected_sha256": digest,
    })

    assert result["status"] == "ok"
    assert target.read_bytes() == b"\xef\xbb\xbffirst\r\nneedle = 2\r\nlast\r\n"
    assert result["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()


def test_replace_fragment_rejects_ambiguous_match_without_mutation(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "ambiguous.py"
    original = b"same\r\nsame\r\n"
    target.write_bytes(original)

    result = invoke(stable, "edit_experiment_source", {
        "action": "replace_fragment", "path": "agent-core/ambiguous.py",
        "old_fragment": "same\r\n", "replacement": "other\r\n",
        "expected_sha256": hashlib.sha256(original).hexdigest(),
    })

    assert result["status"] == "rejected"
    assert target.read_bytes() == original


def test_create_can_make_missing_source_subdirectories(repos):
    stable, sandbox = repos
    result = invoke(stable, "edit_experiment_source", {
        "action": "create", "path": "agent-core/newpkg/deeper/module.py", "content": "# created\n",
    })

    assert result["status"] == "ok"
    assert (sandbox / "agent-core/newpkg/deeper/module.py").read_bytes() == b"# created\n"


def test_create_refuses_to_traverse_linked_missing_parent(repos, tmp_path):
    stable, sandbox = repos
    outside = tmp_path / "outside"
    outside.mkdir()
    link = sandbox / "agent-core" / "linked-parent"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")

    result = invoke(stable, "edit_experiment_source", {
        "action": "create", "path": "agent-core/linked-parent/new.py", "content": "no\n",
    })

    assert result["status"] == "rejected"
    assert not (outside / "new.py").exists()


def test_replace_fragment_rejects_overlapping_ambiguous_matches(repos):
    stable, sandbox = repos
    target = sandbox / "agent-core" / "overlap.py"
    original = b"aaa"
    target.write_bytes(original)

    result = invoke(stable, "edit_experiment_source", {
        "action": "replace_fragment", "path": "agent-core/overlap.py",
        "old_fragment": "aa", "replacement": "b",
        "expected_sha256": hashlib.sha256(original).hexdigest(),
    })

    assert result["status"] == "rejected"
    assert target.read_bytes() == original


def test_protected_control_source_remains_readable_but_not_editable(repos):
    stable, sandbox = repos
    protected = ("agent-core/goal_checkpoint.py", "agent-core/goal_acceptance.py", "agent-core/stop_control.py")
    for rel in protected:
        target = sandbox / rel
        target.write_text("VALUE = 1\n", encoding="utf-8")
        read = invoke(stable, "inspect_experiment_source", {"action": "read", "path": rel})
        edit = invoke(stable, "edit_experiment_source", {
            "action": "replace", "path": rel, "content": "VALUE = 2\n",
            "expected_sha256": hashlib.sha256(b"VALUE = 1\n").hexdigest(),
        })
        assert read["status"] == "ok" and read["content"].replace("\r\n", "\n") == "VALUE = 1\n"
        assert edit["status"] == "rejected"
        assert target.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_fragment_reports_crlf_mismatch_without_writing(repos):
    stable, sandbox = repos
    path = 'agent-core/existing.py'
    data = b'first\r\nsecond\r\n'
    (sandbox / path).write_bytes(data)
    result = invoke(stable, 'edit_experiment_source', {
        'action': 'replace_fragment', 'path': path, 'expected_sha256': hashlib.sha256(data).hexdigest(),
        'old_fragment': 'first\nsecond', 'replacement': 'new',
    })
    assert result['status'] == 'rejected' and 'CRLF' in result['error']
    assert (sandbox / path).read_bytes() == data
