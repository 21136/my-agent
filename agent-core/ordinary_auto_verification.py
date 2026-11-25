"""Bounded follow-through for ordinary changes; dispatches via the existing executor."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from ordinary_test_selection import choose_python_test_files
from paths import AgentPaths, PathError
from tools.builtin.run_evolved import coalesce_tool_arguments
from tools.schema import ToolResult
from turn_intent import user_text_without_attachment_block


VERIFY_RELATED_CHANGES_TOOL = {
    "type": "function",
    "function": {
        "name": "verify_related_changes",
        "description": (
            "When working on a fix and the expected change is already present, verify it instead of rewriting it. "
            "Pass exact source or test paths read successfully in this turn. Runs only matching tests in the "
            "bound project through the usual test policy. Do not call for explanation-only or opted-out requests."
        ),
        "parameters": {
            "type": "object", "additionalProperties": False, "required": ["paths"],
            "properties": {"paths": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "string"}}},
        },
    },
}

_EXPLICIT_TEST_OPTOUT = re.compile(
    r"(?:不要|别|不用|无需|不必|禁止)\s*(?:自动\s*)?(?:运行|执行|跑|做)?\s*(?:任何|所有)?\s*(?:测试|回归)"
    r"|(?:先|暂时|这次)\s*不\s*(?:测|(?:做|跑|运行|执行)\s*(?:测试|回归))"
    r"|跳过(?:这次|此次)?(?:的)?(?:测试|回归)|\b(?:do not|don't|skip|no need to)\s+(?:run(?:ning)?\s+)?(?:the\s+)?(?:tests?|regression)\b",
    re.IGNORECASE,
)
_NON_CODE_SUFFIXES = {".md", ".mdx", ".rst", ".txt", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico"}


def requests_no_automatic_tests(user_text: str) -> bool:
    """Conservatively honor a user opt-out; never use text to grant authority."""
    return bool(_EXPLICIT_TEST_OPTOUT.search(user_text_without_attachment_block(user_text)))


@dataclass
class OrdinaryTurnVerification:
    paths: AgentPaths
    project_root: str
    user_text: str
    session_id: str
    changed: set[str] = field(default_factory=set)
    inspected: set[str] = field(default_factory=set)
    observations: dict[tuple[str, ...], ToolResult] = field(default_factory=dict)
    settled: bool = False
    inspected_summary: str = ""

    @property
    def opted_out(self) -> bool:
        return requests_no_automatic_tests(self.user_text)

    def _relative(self, raw: object) -> str | None:
        if not isinstance(raw, str) or not raw or len(raw) > 512:
            return None
        path = raw.replace("\\", "/")
        prefix = self.project_root + "/"
        if not path.startswith(prefix):
            return None
        rel = path[len(prefix):]
        if not rel or any(part in {"", ".", ".."} or ":" in part for part in rel.split("/")):
            return None
        return rel

    def observe(self, name: str, arguments: dict[str, Any], result: ToolResult) -> None:
        data = result.data if isinstance(result.data, dict) else {}
        if arguments.get("dry_run") is True or data.get("dry_run") is True or data.get("skipped") is True:
            return
        evolved = arguments.get("tool_name") if name == "run_evolved" else name
        inner = coalesce_tool_arguments(arguments) if name == "run_evolved" else arguments
        if inner.get("dry_run") is True:
            return
        if evolved == "read_file" and result.ok and data.get("exists") is not False:
            if (rel := self._relative(data.get("path"))) and len(self.inspected) < 256:
                self.inspected.add(rel)
        if evolved in {"write_text", "patch_file"} and result.ok:
            rel = self._relative(data.get("path") or data.get("written"))
            if rel and PurePosixPath(rel).suffix.lower() not in _NON_CODE_SUFFIXES:
                self.changed.add(rel)
                self.observations.clear()
                self.inspected_summary = ""
                self.settled = False
        if evolved == "structured_test" and inner.get("working_dir") == self.project_root and inner.get("suite") == "pytest":
            extra = inner.get("extra_args")
            # Reuse only actual, explicit test-file calls on this postimage. No
            # collection flags, xdist filtering, or model assertions count here.
            if isinstance(extra, list) and all(isinstance(item, str) for item in extra):
                files = tuple(sorted(set(x for x in extra if x != "--")))
                if files and all(re.fullmatch(r"[\w./ -]+\.py", x) and not x.startswith(("-", "/")) for x in files):
                    self.observations[files] = result

    def selection(self, targets: set[str]) -> tuple[str, ...]:
        if not targets:
            return ()
        try:
            root = self.paths.resolve_under_agent_for_write(self.project_root, must_exist=True)
            if root != self.paths.workspace.resolve(strict=True) / self.project_root.split("/")[-1]:
                return ()
        except (OSError, ValueError, PathError):
            return ()
        return choose_python_test_files(root, targets)

    def confirmed_read_targets(self, arguments: dict[str, Any]) -> set[str]:
        paths = arguments.get("paths")
        if set(arguments) != {"paths"} or not isinstance(paths, list) or not 1 <= len(paths) <= 8:
            return set()
        resolved = {self._relative(raw) for raw in paths}
        if None in resolved or not resolved <= self.inspected:
            return set()
        return {path for path in resolved if path is not None}

    def request(self, files: tuple[str, ...]) -> dict[str, Any]:
        return {"tool_name": "structured_test", "arguments": {
            "working_dir": self.project_root, "suite": "pytest", "extra_args": ["--", *files], "timeout_sec": 60,
        }}


def format_verification(result: ToolResult, files: tuple[str, ...]) -> str:
    data = result.data if isinstance(result.data, dict) else {}
    scope = "、".join(f"`{name}`" for name in files[:4])
    if len(files) > 4:
        scope += f" 等 {len(files)} 个文件"
    status = data.get("status")
    if result.ok and status == "passed" and type(data.get("exit_code")) is int and data["exit_code"] == 0:
        return f"定向回归通过：{scope}。"
    if result.ok and status == "failed":
        failures = data.get("failed")
        cases = [re.sub(r"[^\w:./\[\]-]", "", row["test"])[:120] for row in failures[:3]
                 if isinstance(row, dict) and isinstance(row.get("test"), str)] if isinstance(failures, list) else []
        detail = "；失败用例：" + "、".join(filter(None, cases)) if any(cases) else "；未通过，详见测试工具结果"
        return f"定向回归失败：{scope}{detail}。"
    if status == "timeout":
        return f"定向回归未完成：{scope}，测试超时。"
    if result.ok and data.get("reason") == "missing_dependency":
        return f"未运行定向回归：{scope}，缺少测试依赖或运行环境。"
    if result.error and result.error.code in {"permission_denied", "not_allowed", "user_denied", "rejected"}:
        return f"未运行定向回归：{scope}，当前权限或确认策略未放行。"
    return f"定向回归未获有效回执：{scope}；不能确认修复通过。"
