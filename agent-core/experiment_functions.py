from __future__ import annotations

"""Strict compiler for model-proposed tests of selected pure helper functions.

Inputs are validated JSON data. The generated pytest module contains only
compiler-selected imports/calls and JSON literals; no model-authored Python is
copied, evaluated, or executed by this module.
"""

import json
import math
import re
from typing import Any

MODULES = frozenset({
    "tool_display",
    "worker_outcome_user_copy",
    "project_worker_feedback",
})

# Allowed keyword arguments are derived from the inspected, stable helper APIs.
# None denotes a required argument; a string documents the default for guide().
_METHOD_ARGS: dict[str, dict[str, str | None]] = {
    "tool_display": {
        "parse_evolved_tool_from_summary": {"summary": None},
        "resolve_effective_tool_name": {"tool": None, "summary": "''"},
        "display_tool_name": {"tool": None, "summary": "''", "end_summary": "''"},
        "format_tool_action_label": {"tool": None, "summary": "''", "end_summary": "''"},
    },
    "worker_outcome_user_copy": {
        "format_worker_tool_row_failure_notice": {"row": None},
        "format_worker_batch_failure_notice": {"rows": None},
    },
    "project_worker_feedback": {
        "resolve_feedback_target": {
            "decision": None, "mapped_project_ids": None, "active_project_ids": None,
        },
    },
}

_MAX_CASES = 32
_MAX_DEPTH = 12
_MAX_NODES = 2048
_MAX_STRING = 4000
_MAX_SOURCE_BYTES = 256_000
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")

_GUIDES = {
    "tool_display": '''模块 tool_display 的白名单函数：
- parse_evolved_tool_from_summary(summary: str) -> str|null
- resolve_effective_tool_name(tool: str, summary: str="") -> str
- display_tool_name(tool: str, summary: str="", end_summary: str="") -> str
- format_tool_action_label(tool: str, summary: str="", end_summary: str="") -> str
args 仅包含上述函数的命名参数；必需参数不得省略。''',
    "worker_outcome_user_copy": '''模块 worker_outcome_user_copy 的白名单函数：
- format_worker_tool_row_failure_notice(row: JSON object) -> str|null
- format_worker_batch_failure_notice(rows: JSON array) -> str|null
row/rows 是纯 JSON 数据；可以测试缺字段、非失败及失败/范围诊断分支。''',
    "project_worker_feedback": '''模块 project_worker_feedback 的白名单函数：
- resolve_feedback_target(decision: JSON value, mapped_project_ids: JSON array, active_project_ids: JSON array) -> [project_id|null, reason|null]
返回值是二元组；expected 用两元素 JSON array 表示。该函数仅在明确高置信且项目同时映射、活动时路由。''',
}


def _fail(message: str) -> None:
    raise ValueError(message)


def _validate_json(value: Any, label: str, *, depth: int = 0, budget: list[int] | None = None) -> None:
    if budget is None:
        budget = [_MAX_NODES]
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_DEPTH:
        _fail(f"{label} exceeds JSON complexity limits")
    if value is None or type(value) in (bool, int):
        if type(value) is int and not -(2**53) < value < 2**53:
            _fail(f"{label} integer is outside the safe JSON range")
        return
    if type(value) is float:
        if not math.isfinite(value):
            _fail(f"{label} number must be finite JSON")
        return
    if type(value) is str:
        if len(value) > _MAX_STRING or "\x00" in value:
            _fail(f"{label} string is invalid or too long")
        return
    if type(value) is list:
        for item in value:
            _validate_json(item, label, depth=depth + 1, budget=budget)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or len(key) > 200 or "\x00" in key:
                _fail(f"{label} object keys must be short strings")
            _validate_json(item, label, depth=depth + 1, budget=budget)
        return
    _fail(f"{label} must contain strict JSON values only")


def guide(module: str) -> str:
    """Return model-facing instructions for one supported module."""
    if type(module) is not str or module not in MODULES:
        raise ValueError("unsupported experiment module")
    return (
        _GUIDES[module]
        + '\n\n仅输出 cases JSON 数组，每项严格为 {"name":"simple","call":"函数名","args":{},"expected":null}。'
        + "对象必须且只能有 name、call、args、expected；name 唯一且为小写 snake_case。"
        + "args 只能含白名单函数参数，值仅可为严格 JSON（null/布尔/有限数/字符串/数组/对象）。"
        + "不得输出 Python、表达式、导入、fixture、pytest 装饰器或额外字段。编译器只生成测试源码，不运行模型代码。"
    )


def _normalize(module: str, cases: Any) -> list[dict[str, Any]]:
    if type(module) is not str or module not in MODULES:
        _fail("unsupported experiment module")
    if type(cases) is not list or not cases or len(cases) > _MAX_CASES:
        _fail(f"cases must be a non-empty list of at most {_MAX_CASES} items")
    result: list[dict[str, Any]] = []
    names: set[str] = set()
    methods = _METHOD_ARGS[module]
    for index, case in enumerate(cases):
        if type(case) is not dict or set(case) != {"name", "call", "args", "expected"}:
            _fail(f"case {index} must contain exactly name, call, args, and expected")
        name, method, args = case["name"], case["call"], case["args"]
        if type(name) is not str or not _NAME_RE.fullmatch(name) or name in names:
            _fail(f"case {index} has an invalid or duplicate name")
        names.add(name)
        if type(method) is not str or method not in methods:
            _fail(f"case {name} uses a disallowed function")
        if type(args) is not dict or not set(args).issubset(methods[method]):
            _fail(f"case {name} has unknown arguments")
        required = {key for key, default in methods[method].items() if default is None}
        if not required.issubset(args):
            _fail(f"case {name} is missing required arguments")
        _validate_json(args, f"case {name} args")
        _validate_json(case["expected"], f"case {name} expected")
        if module == "project_worker_feedback" and (
            type(case["expected"]) is not list or len(case["expected"]) != 2
        ):
            _fail(f"case {name} expected must be a two-item JSON array")
        result.append({"name": name, "call": method, "args": args, "expected": case["expected"]})
    return result


def compile_functions(module: str, cases: list) -> str:
    """Compile declarative cases into deterministic pytest source, never executing them."""
    normalized = _normalize(module, cases)
    lines = [
        '"""Generated from validated JSON cases; no model code is evaluated."""',
        "import json",
        f"import {module} as _sut",
        "",
    ]
    for index, case in enumerate(normalized):
        args_json = json.dumps(case["args"], ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        expected_json = json.dumps(case["expected"], ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        lines.extend([
            f"def test_generated_{index:03d}_{case['name']}():",
            f"    actual = _sut.{case['call']}(**json.loads({args_json!r}))",
            f"    expected = json.loads({expected_json!r})",
        ])
        if module == "project_worker_feedback":
            lines.append("    assert actual == tuple(expected)")
        else:
            lines.append("    assert actual == expected")
        lines.append("")
    source = "\n".join(lines).rstrip() + "\n"
    if len(source.encode("utf-8")) > _MAX_SOURCE_BYTES:
        _fail("generated pytest source exceeds size limit")
    return source
