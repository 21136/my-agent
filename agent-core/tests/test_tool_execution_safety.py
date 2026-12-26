from __future__ import annotations

import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from tool_execution_safety import (  # noqa: E402
    FailureKind,
    classify_failure,
    run_read_with_recovery,
    verify_write_result,
)
from tools.schema import ToolErrorCode, tool_fail, tool_ok  # noqa: E402


class _Paths:
    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve_under_agent(self, raw: str, *, must_exist: bool = False) -> Path:
        path = (self.root / raw).resolve()
        path.relative_to(self.root.resolve())
        if must_exist and not path.exists():
            raise FileNotFoundError(raw)
        return path


def test_retries_only_local_pure_read_transient_result() -> None:
    calls = 0

    def operation():
        nonlocal calls
        calls += 1
        if calls < 3:
            return tool_fail("read_file", ToolErrorCode.TIMEOUT, "temporary lock")
        return tool_ok("read_file", {"path": "workspace/a.txt", "content": "ok"})

    result = run_read_with_recovery("read_file", operation, sleep=lambda _delay: None)

    assert result.ok
    assert calls == 3


def test_network_subagent_and_image_tools_are_never_replayed_here() -> None:
    for name in ("web_search", "show_images", "explore", "run_evolved"):
        calls = 0

        def operation(name=name):
            nonlocal calls
            calls += 1
            return tool_fail(name, ToolErrorCode.TIMEOUT, "temporary failure")

        result = run_read_with_recovery(name, operation, sleep=lambda _delay: None)
        assert not result.ok
        assert calls == 1


def test_rejection_and_cancellation_are_never_replayed() -> None:
    for result in (
        tool_fail("read_file", ToolErrorCode.CONFIRM_REJECTED, "no", details={"confirm_outcome": "n"}),
        tool_fail("read_file", "cancelled", "cancelled by user"),
    ):
        calls = 0

        def operation(result=result):
            nonlocal calls
            calls += 1
            return result

        assert run_read_with_recovery("read_file", operation, sleep=lambda _delay: None) is result
        assert calls == 1


def test_write_text_success_is_verified_from_real_file_and_flattened_arguments(tmp_path: Path) -> None:
    target = tmp_path / "workspace" / "a.txt"
    target.parent.mkdir()
    target.write_bytes(b"new\ncontent\n")
    result = tool_ok(
        "run_evolved",
        {"tool_name": "write_text", "written": "workspace/a.txt", "path": "workspace/a.txt"},
    )

    verified = verify_write_result(
        "run_evolved",
        {"tool_name": "write_text", "path": "workspace/a.txt", "content": "new\ncontent\n"},
        result,
        _Paths(tmp_path),
    )

    assert verified == result


def test_patch_result_hash_mismatch_is_verification_failed_with_unknown_side_effects(tmp_path: Path) -> None:
    target = tmp_path / "workspace" / "a.txt"
    target.parent.mkdir()
    target.write_text("actual", encoding="utf-8")
    result = tool_ok(
        "run_evolved",
        {"tool_name": "patch_file", "path": "workspace/a.txt", "result_hash": "0" * 64},
    )

    verified = verify_write_result(
        "run_evolved",
        {"tool_name": "patch_file", "arguments": {"path": "workspace/a.txt"}},
        result,
        _Paths(tmp_path),
    )

    assert not verified.ok
    assert verified.error is not None
    assert verified.error.code == "verification_failed"
    assert verified.error.details == {"side_effects": "unknown", "write_state": "unknown", "applied": None}
    assert classify_failure("run_evolved", verified).kind is FailureKind.VERIFICATION
    assert classify_failure("run_evolved", verified).retryable is False
