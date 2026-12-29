"""Conservative postcondition checks and bounded transient-read recovery.

The public failure summary intentionally contains no arguments, paths, provider
messages, or exception text so it can cross into experimental telemetry safely.
"""

from __future__ import annotations

import errno
import hashlib
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Callable

from tools.schema import ToolResult, tool_fail


class FailureKind(StrEnum):
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    PERMISSION = "permission"
    VALIDATION = "validation"
    TRANSIENT_READ = "transient_read"
    EXECUTION = "execution"
    VERIFICATION = "verification"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class SanitizedFailure:
    kind: FailureKind
    tool: str
    code: str
    retryable: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "tool": self.tool,
            "code": self.code,
            "retryable": self.retryable,
        }


# Only these builtins are local, pure reads. Network, UI, subagent and evolved
# tools have their own recovery or lifecycle semantics and are never replayed here.
_READ_ONLY_TOOLS = frozenset(
    {
        "read_file",
        "list_dir",
        "grep",
        "glob_file_search",
        "codebase_search",
    }
)
_TRANSIENT_ERRNOS = frozenset({errno.EAGAIN, errno.EBUSY, errno.EINTR, errno.ETIMEDOUT})
_TRANSIENT_CODES = frozenset(
    {"timeout", "timed_out", "network_error", "temporarily_unavailable"}
)
_MAX_READ_RETRIES = 2
_BACKOFF_SECONDS = (0.05, 0.1)


def classify_failure(
    tool: str, result: ToolResult | None = None, exc: BaseException | None = None
) -> SanitizedFailure:
    """Map a failure to stable, non-sensitive fields suitable for experiment logs."""
    code = str(result.error.code if result and result.error else "execution_error")
    message = str(result.error.message if result and result.error else "").casefold()
    details = (
        result.error.details
        if result and result.error and isinstance(result.error.details, dict)
        else {}
    )
    if code in {"confirm_rejected", "rejected", "user_denied"}:
        kind = FailureKind.REJECTED
    elif (
        "cancel" in code.casefold()
        or "cancel" in message
        or details.get("confirm_outcome") == "cancelled"
    ):
        kind = FailureKind.CANCELLED
    elif code in {
        "permission_denied",
        "path_denied",
        "path_out_of_bounds",
        "not_allowed",
    }:
        kind = FailureKind.PERMISSION
    elif code in {"validation_error", "tool_not_found"}:
        kind = FailureKind.VALIDATION
    elif is_transient_read_failure(tool, result=result, exc=exc):
        kind = FailureKind.TRANSIENT_READ
    elif code == "verification_failed":
        kind = FailureKind.VERIFICATION
    elif result is not None or exc is not None:
        kind = FailureKind.EXECUTION
    else:
        kind = FailureKind.UNKNOWN
    return SanitizedFailure(
        kind=kind,
        tool=tool[:80],
        code=code[:64],
        retryable=kind == FailureKind.TRANSIENT_READ,
    )


def is_transient_read_failure(
    tool: str,
    *,
    result: ToolResult | None = None,
    exc: BaseException | None = None,
) -> bool:
    if tool not in _READ_ONLY_TOOLS:
        return False
    if result is not None:
        if result.ok or result.error is None:
            return False
        details = result.error.details if isinstance(result.error.details, dict) else {}
        if (
            result.error.code
            in {"confirm_rejected", "permission_denied", "path_denied"}
            or details.get("applied") is True
            or details.get("write_state") in {"unknown", "applied_unledgered"}
            or details.get("side_effects") in {True, "possible", "unknown"}
        ):
            return False
        return result.error.code.casefold() in _TRANSIENT_CODES
    if exc is None:
        return False
    if isinstance(exc, InterruptedError):
        return False
    if isinstance(exc, OSError):
        return exc.errno in _TRANSIENT_ERRNOS or getattr(exc, "winerror", None) in {
            32,
            33,
            121,
            1237,
        }
    return False


def run_read_with_recovery(
    tool: str,
    operation: Callable[[], ToolResult],
    *,
    cancel_event: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> ToolResult:
    """Execute a known read-only operation with at most two transient retries."""
    retries = 0
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("tool call cancelled")
        try:
            result = operation()
        except BaseException as exc:
            if retries >= _MAX_READ_RETRIES or not is_transient_read_failure(
                tool, exc=exc
            ):
                raise
        else:
            if not is_transient_read_failure(tool, result=result):
                return result
            if retries >= _MAX_READ_RETRIES:
                return result
        delay = _BACKOFF_SECONDS[retries]
        retries += 1
        if cancel_event is not None:
            if cancel_event.wait(delay):
                raise InterruptedError("tool call cancelled")
        else:
            sleep(delay)


def verify_write_result(
    tool: str, arguments: dict[str, Any], result: ToolResult, paths: Any
) -> ToolResult:
    """Check agent-root write postconditions without replaying the operation.

    Host writes are left to their existing host-specific readback/binding checks.
    Dry-runs, skips, and tools without an explicit single-file postcondition pass
    through unchanged.
    """
    if not result.ok or tool != "run_evolved" or arguments.get("dry_run") is True:
        return result
    evolved = arguments.get("tool_name")
    if evolved not in {"write_text", "patch_file"}:
        return result
    try:
        from tools.builtin.run_evolved import coalesce_tool_arguments

        inner = coalesce_tool_arguments(arguments)
    except Exception:
        inner = (
            arguments.get("arguments")
            if isinstance(arguments.get("arguments"), dict)
            else {}
        )
    data = result.data if isinstance(result.data, dict) else {}
    if (
        data.get("dry_run") is True
        or data.get("skipped") is True
        or data.get("idempotent") is True
    ):
        return result
    raw_path = data.get("path") or data.get("written") or inner.get("path")
    if not isinstance(raw_path, str) or raw_path.casefold().startswith("host:"):
        return result
    try:
        target = paths.resolve_under_agent(raw_path, must_exist=True).resolve(
            strict=True
        )
        if not target.is_file():
            raise OSError("target is not a file")
        expected_hash = data.get("result_hash")
        if isinstance(expected_hash, str) and expected_hash:
            actual_hash = hashlib.sha256(target.read_bytes()).hexdigest()
            if actual_hash.casefold() != expected_hash.casefold():
                raise OSError("readback hash mismatch")
        elif evolved == "write_text":
            content = inner.get("content")
            workspace_content = inner.get("content_workspace_path")
            if isinstance(workspace_content, str) and workspace_content.strip():
                relative = workspace_content.strip().replace("\\", "/").lstrip("/")
                if not relative.startswith("workspace/"):
                    relative = f"workspace/{relative}"
                source = paths.resolve_under_agent(relative, must_exist=True).resolve(
                    strict=True
                )
                content = source.read_text(encoding="utf-8")
            if isinstance(content, str):
                expected = (
                    content.encode("utf-8") if inner.get("preserve_newlines") is True else
                    content.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
                )
                if target.read_bytes() != expected:
                    raise OSError("readback content mismatch")
    except Exception:
        return tool_fail(
            tool,
            "verification_failed",
            "write returned success but its postcondition could not be verified",
            details={
                "side_effects": "unknown",
                "write_state": "unknown",
                "applied": None,
            },
        )
    return result
