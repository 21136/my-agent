from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import self_evolution_preview_test as preview_test


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sandbox(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    stable = tmp_path / "stable"
    sandbox = stable / ".worktrees" / "sandbox"
    sandbox.mkdir(parents=True)
    monkeypatch.setattr(preview_test, "_registered_sandbox", lambda _stable: sandbox)
    monkeypatch.setattr(preview_test, "_canonical_no_links", lambda path, *_args: Path(path))
    def git_blob(root, _revision, rel):
        path = Path(root) / rel
        return (path.read_bytes(), None) if path.is_file() else (None, None)

    monkeypatch.setattr(preview_test._sync_git, "_tree_blob", git_blob)
    return stable, sandbox


def test_runs_only_related_python_tests_from_hash_bound_snapshot(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    source = b"def value(): return 2\n"
    edited_test = b"from sample_feature import value\ndef test_value(): assert value() == 2\n"
    related_test = b"from sample_feature import value\ndef test_other_reference(): assert value() > 0\n"
    unrelated_test = b"def test_unrelated(): assert True\n"
    _write(sandbox, "agent-core/sample_feature.py", source)
    _write(sandbox, "agent-core/tests/test_sample_feature.py", edited_test)
    _write(sandbox, "agent-core/tests/test_referencing_module.py", related_test)
    _write(sandbox, "agent-core/tests/test_unrelated.py", unrelated_test)

    class FakeVerifier:
        def __init__(self, *_args, **_kwargs):
            self.snapshot = None
            self.checks = None

        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            self.snapshot, self.checks = snapshot, checks
            return preview_test.Verification(True, "2 passed", 0)

    instance = None

    def create_verifier(*args, **kwargs):
        nonlocal instance
        instance = FakeVerifier(*args, **kwargs)
        return instance

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", create_verifier)
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "a" * 64)
    result = preview_test.run_preview_tests(
        stable,
        {"agent-core/sample_feature.py": _digest(source),
         "agent-core/tests/test_sample_feature.py": _digest(edited_test)},
        cancelled=lambda: False,
    )

    assert result["status"] == "passed", result
    assert result["tests"] == ("agent-core/tests/test_sample_feature.py",)
    assert "agent-core/tests/test_unrelated.py" not in instance.snapshot
    assert instance.snapshot["agent-core/sample_feature.py"] == source
    assert result["passed_count"] == 2


def test_no_related_tests_is_blocked_with_actionable_detail(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    source = b"VALUE = 1\n"
    _write(sandbox, "agent-core/lonely_module.py", source)
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: pytest.fail("must not prepare Docker"))

    result = preview_test.run_preview_tests(
        stable, {"agent-core/lonely_module.py": _digest(source)}, cancelled=lambda: False
    )

    assert result["status"] == "blocked"
    assert result["tests"] == ()
    assert "回归测试" in result["detail"]


def test_stale_scope_is_blocked_before_docker(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    actual = b"new bytes\n"
    _write(sandbox, "agent-core/tests/test_feature.py", actual)
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: pytest.fail("must not prepare Docker"))

    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(b"old bytes\n")}, cancelled=lambda: False
    )

    assert result["status"] == "blocked"
    assert "过期" in result["detail"] or "变更" in result["detail"]


def test_file_moving_during_run_is_reported_stale(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    data = b"def test_feature(): assert True\n"
    path = _write(sandbox, "agent-core/tests/test_feature.py", data)

    class FakeVerifier:
        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            path.write_bytes(data + b"# changed while running\n")
            return preview_test.Verification(True, "1 passed", 0)

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", lambda *_args, **_kwargs: FakeVerifier())
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "b" * 64)

    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(data)}, cancelled=lambda: False
    )

    assert result["status"] == "blocked"
    assert "过期" in result["detail"] or "变更" in result["detail"]


def test_cancellation_before_snapshot_returns_cancelled(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    data = b"def test_feature(): assert True\n"
    _write(sandbox, "agent-core/tests/test_feature.py", data)
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: pytest.fail("must not prepare Docker"))

    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(data)}, cancelled=lambda: True
    )

    assert result["status"] == "cancelled"




def test_mixed_source_coverage_is_blocked_and_names_unmatched_paths(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    matched = b"VALUE = 1\n"
    unmatched = b"VALUE = 2\n"
    test = b"from matched_module import VALUE\ndef test_value(): assert VALUE == 1\n"
    _write(sandbox, "agent-core/matched_module.py", matched)
    _write(sandbox, "agent-core/unmatched_module.py", unmatched)
    _write(sandbox, "agent-core/tests/test_matched_module.py", test)
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: pytest.fail("must not prepare Docker"))

    result = preview_test.run_preview_tests(
        stable,
        {"agent-core/matched_module.py": _digest(matched),
         "agent-core/unmatched_module.py": _digest(unmatched)},
        cancelled=lambda: False,
    )

    assert result["status"] == "blocked"
    assert result["unmatched_paths"] == ("agent-core/unmatched_module.py",)
    assert "agent-core/tests/test_matched_module.py" in result["tests"]


def test_discovery_bounds_count_test_files_not_directories(monkeypatch, tmp_path):
    source = tmp_path / "agent-core" / "feature.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"VALUE = 1\n")
    tests = tmp_path / "agent-core" / "tests"
    tests.mkdir()
    (tests / "test_namespace").mkdir()
    (tests / "test_feature.py").write_bytes(b"def test_feature(): assert True\n")
    monkeypatch.setattr(preview_test, "_MAX_DISCOVERY_FILES", 1)

    selected, unmatched = preview_test._related_tests(
        tmp_path, {"agent-core/feature.py": b"VALUE = 1\n"}
    )

    assert selected == ("agent-core/tests/test_feature.py",)
    assert unmatched == ()


def test_dirty_unrelated_dependency_is_not_silently_snapshotted(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    dependency = b"VALUE = 2\n"
    test = b"from imported_module import VALUE\ndef test_value(): assert VALUE == 2\n"
    _write(sandbox, "agent-core/imported_module.py", dependency)
    _write(sandbox, "agent-core/tests/test_imported_module.py", test)
    def git_blob(root, _revision, rel):
        path = Path(root) / rel
        if rel == "agent-core/imported_module.py":
            return b"VALUE = 1\n", None
        return (path.read_bytes(), None) if path.is_file() else (None, None)

    monkeypatch.setattr(preview_test._sync_git, "_tree_blob", git_blob)
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: pytest.fail("must not prepare Docker"))

    result = preview_test.run_preview_tests(
        stable,
        {"agent-core/tests/test_imported_module.py": _digest(test)},
        cancelled=lambda: False,
    )

    assert result["status"] == "blocked"
    assert "agent-core/imported_module.py" in result["detail"]
    assert "未纳入" in result["detail"] or "改动" in result["detail"]


def test_desktop_test_lane_matches_test_suffix_and_new_url_reference(tmp_path):
    source = b"export const value = 1;\n"
    test = b"import { readFileSync } from 'node:fs';\nconst fixture = new URL('../src/widgets/card.ts', import.meta.url);\ntest('loads card source', () => readFileSync(fixture, 'utf8'));\n"
    _write(tmp_path, "desktop/src/widgets/card.ts", source)
    _write(tmp_path, "desktop/tests/card.test.mjs", test)

    selected, unmatched = preview_test._related_tests(
        tmp_path, {"desktop/src/widgets/card.ts": source}
    )

    assert selected == ("desktop/tests/card.test.mjs",)
    assert unmatched == ()


def test_related_tests_scans_a_lane_once_for_multiple_sources(monkeypatch, tmp_path):
    first = b"VALUE = 1\n"
    second = b"VALUE = 2\n"
    test = b"from first_module import VALUE\nfrom second_module import VALUE\ndef test_values(): assert VALUE > 0\n"
    _write(tmp_path, "agent-core/first_module.py", first)
    _write(tmp_path, "agent-core/second_module.py", second)
    _write(tmp_path, "agent-core/tests/test_both_modules.py", test)
    test_root = tmp_path / "agent-core" / "tests"
    original = Path.rglob
    scans = []

    def counting_rglob(path, pattern):
        if path == test_root:
            scans.append(pattern)
        return original(path, pattern)

    monkeypatch.setattr(Path, "rglob", counting_rglob)
    selected, unmatched = preview_test._related_tests(
        tmp_path, {"agent-core/first_module.py": first, "agent-core/second_module.py": second}
    )

    assert selected == ("agent-core/tests/test_both_modules.py",)
    assert unmatched == ()
    assert scans == ["test_*.py"]


def test_direct_conventional_test_suppresses_broad_route_reference(monkeypatch, tmp_path):
    source = b"def value(): return 1\n"
    direct = b"from feature import value\ndef test_value(): assert value() == 1\n"
    route = b"# test harness references feature\nmock_name = 'feature'\n"
    _write(tmp_path, "agent-core/feature.py", source)
    _write(tmp_path, "agent-core/tests/test_feature.py", direct)
    _write(tmp_path, "agent-core/tests/test_route.py", route)
    monkeypatch.setattr(Path, "rglob", lambda *_args, **_kwargs: pytest.fail("discovery should be skipped"))

    selected, unmatched = preview_test._related_tests(
        tmp_path, {"agent-core/feature.py": source}
    )

    assert selected == ("agent-core/tests/test_feature.py",)
    assert unmatched == ()


def test_crlf_worktree_dependency_matches_lf_head_without_rewriting_snapshot(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    dependency = b"VALUE = 2\r\n"
    test = b"from helper import VALUE\ndef test_value(): assert VALUE == 2\n"
    _write(sandbox, "agent-core/helper.py", dependency)
    _write(sandbox, "agent-core/tests/test_helper.py", test)

    def git_blob(root, _revision, rel):
        if rel == "agent-core/helper.py":
            return b"VALUE = 2\n", None
        path = Path(root) / rel
        return (path.read_bytes(), None) if path.is_file() else (None, None)

    monkeypatch.setattr(preview_test._sync_git, "_tree_blob", git_blob)

    class FakeVerifier:
        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            assert snapshot["agent-core/helper.py"] == dependency
            return preview_test.Verification(True, "1 passed", 0)

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", lambda *_args, **_kwargs: FakeVerifier())
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "c" * 64)
    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_helper.py": _digest(test)}, cancelled=lambda: False
    )

    assert result["status"] == "passed"


def test_desktop_css_source_is_matched_without_becoming_a_test(tmp_path):
    css = b".toolbar { color: red; }\n"
    test = b"import { readFileSync } from 'node:fs';\nconst css = readFileSync(new URL('../src/shells/settings.css', import.meta.url), 'utf8');\ntest('settings style', () => assert(css.includes('toolbar')));\n"
    _write(tmp_path, "desktop/src/shells/settings.css", css)
    _write(tmp_path, "desktop/tests/settings-panel.test.mjs", test)

    selected, unmatched = preview_test._related_tests(
        tmp_path, {"desktop/src/shells/settings.css": css}
    )

    assert selected == ("desktop/tests/settings-panel.test.mjs",)
    assert unmatched == ()


def test_counts_parse_pytest_summary_counts_on_one_line():
    assert preview_test._counts("7 passed, 6 failed in 1.2s") == (7, 6)


def test_css_is_allowed_only_as_desktop_source():
    assert preview_test._normalize_scope_path("desktop/src/settings/panel.css") == "desktop/src/settings/panel.css"
    with pytest.raises(preview_test._Blocked):
        preview_test._normalize_scope_path("desktop/tests/panel.css")


def test_failed_isolated_suite_reports_evidence_counts_in_chinese(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    test = b"def test_feature(): assert True\n"
    _write(sandbox, "agent-core/tests/test_feature.py", test)

    class FakeVerifier:
        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            return preview_test.Verification(False, "13 passed, 6 failed in 0.2s", 1)

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", lambda *_args, **_kwargs: FakeVerifier())
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "d" * 64)
    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(test)}, cancelled=lambda: False
    )

    assert result["status"] == "failed"
    assert result["tests"] == ("agent-core/tests/test_feature.py",)
    assert result["passed_count"] == 13
    assert result["failed_count"] == 6
    assert "失败" in result["detail"] and "6" in result["detail"]


def test_sensitive_path_tokens_are_rejected_from_scope():
    with pytest.raises(preview_test._Blocked):
        preview_test._normalize_scope_path("agent-core/private_token_cache.py")


def test_collected_failure_count_precedes_pytest_exit_code_five(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    test = b"def test_feature(): assert True\n"
    _write(sandbox, "agent-core/tests/test_feature.py", test)

    class FakeVerifier:
        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            return preview_test.Verification(False, "1 failed in 0.1s", 5)

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", lambda *_args, **_kwargs: FakeVerifier())
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "e" * 64)
    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(test)}, cancelled=lambda: False
    )

    assert result["status"] == "failed"
    assert result["failed_count"] == 1
    assert "没有收集到测试" not in result["detail"]


def test_counts_sum_python_and_tap_results_when_both_are_present():
    summary = "3 passed, 1 failed in 0.4s\nTAP results\n# pass 4\n# fail 2\n"
    assert preview_test._counts(summary) == (7, 3)


def test_counts_keep_single_python_or_tap_lane_unchanged():
    assert preview_test._counts("2 passed, 1 failed in 0.2s") == (2, 1)
    assert preview_test._counts("# pass 5\n# fail 0\n") == (5, 0)


def test_desktop_js_import_falls_back_to_typescript_source(tmp_path):
    _write(tmp_path, "desktop/src/settings/panel.ts", b"export const value = 1;\n")

    resolved = preview_test._module_file(
        tmp_path, "desktop/tests/panel.test.mjs", "../src/settings/panel.js"
    )

    assert resolved == "desktop/src/settings/panel.ts"


def test_desktop_relative_css_import_is_a_read_only_dependency(tmp_path):
    _write(tmp_path, "desktop/src/settings/panel.css", b".panel {}\n")

    resolved = preview_test._module_file(
        tmp_path, "desktop/tests/panel.test.mjs", "../src/settings/panel.css"
    )

    assert resolved == "desktop/src/settings/panel.css"


def test_desktop_import_traversal_is_rejected_before_path_probe(monkeypatch, tmp_path):
    probes = []
    monkeypatch.setattr(
        preview_test._sync_git, "_safe_path",
        lambda *_args, **_kwargs: probes.append(_args) or pytest.fail("unsafe import must not probe filesystem"),
    )

    with pytest.raises(preview_test._Blocked):
        preview_test._module_file(tmp_path, "desktop/tests/panel.test.mjs", "../../escape.py")

    assert probes == []


def test_read_input_rejects_traversal_before_safe_path(monkeypatch, tmp_path):
    probes = []
    monkeypatch.setattr(
        preview_test._sync_git, "_safe_path",
        lambda *_args, **_kwargs: probes.append(_args) or pytest.fail("unsafe input must not probe filesystem"),
    )

    with pytest.raises(preview_test._Blocked):
        preview_test._read_input(tmp_path, "desktop/../../escape.py")

    assert probes == []


def test_failed_case_extraction_keeps_only_safe_pytest_identifiers():
    summary = """FAILED ../../dev::McpClientTests::test_stdio_initialize_list_and_call - assertion with secret-value
FAILED tests/test_mod.py::test_with_params[password=secret] - /private/path
FAILED tests/test_mod.py::test-name - arbitrary text
"""

    assert preview_test._failed_cases(summary) == (
        "McpClientTests::test_stdio_initialize_list_and_call",
    )


def test_failed_case_extraction_accepts_only_identifier_shaped_tap_cases():
    summary = """not ok 1 - StoreTests::test_rejects_invalid_stdio
not ok 2 - a readable arbitrary test description with /tmp/path
not ok 3 - test_with_params[secret]
"""

    assert preview_test._failed_cases(summary) == ("StoreTests::test_rejects_invalid_stdio",)


def test_failed_cases_are_bounded_and_never_copy_failure_details(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    test = b"def test_feature(): assert True\n"
    _write(sandbox, "agent-core/tests/test_feature.py", test)
    identifiers = "\n".join(
        f"FAILED tests/test_feature.py::Suite::test_case_{index} - token=secret-{index}"
        for index in range(12)
    )
    summary = identifiers + "\nTraceback: /home/private/project; API_KEY=raw-secret\n"

    class FakeVerifier:
        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            return preview_test.Verification(False, summary, 1)

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", lambda *_args, **_kwargs: FakeVerifier())
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "f" * 64)
    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(test)}, cancelled=lambda: False
    )

    assert result["failed_cases"] == tuple(f"Suite::test_case_{index}" for index in range(8))
    assert result["failed_count"] is None
    rendered = repr(result)
    assert "secret" not in rendered
    assert "/home/private/project" not in rendered
    assert "FAILED" not in rendered


def test_blocked_runner_does_not_publish_failed_cases(monkeypatch, tmp_path):
    stable, sandbox = _sandbox(monkeypatch, tmp_path)
    test = b"def test_feature(): assert True\n"
    _write(sandbox, "agent-core/tests/test_feature.py", test)

    class FakeVerifier:
        def preflight(self):
            pass

        def _run_snapshot(self, snapshot, checks, cancelled):
            return preview_test.Verification(False, "FAILED test_feature.py::test_case - runner unavailable", None)

    monkeypatch.setattr(preview_test, "SelectedSyncVerifier", lambda *_args, **_kwargs: FakeVerifier())
    monkeypatch.setattr(preview_test, "_operator_image_id", lambda *_args, **_kwargs: "sha256:" + "a" * 64)
    result = preview_test.run_preview_tests(
        stable, {"agent-core/tests/test_feature.py": _digest(test)}, cancelled=lambda: False
    )

    assert result["status"] == "blocked"
    assert result["failed_cases"] == ()
