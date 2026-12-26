from __future__ import annotations

import ast

import pytest

from experiment_functions import MODULES, compile_functions, guide


def case(name="simple", call="display_tool_name", args=None, expected="读取文件"):
    return {"name": name, "call": call, "args": {"tool": "read_file"} if args is None else args, "expected": expected}


def test_module_allowlist_and_guides_are_module_specific():
    assert MODULES == {"tool_display", "worker_outcome_user_copy", "project_worker_feedback"}
    assert "format_tool_action_label" in guide("tool_display")
    assert "format_worker_batch_failure_notice" in guide("worker_outcome_user_copy")
    assert "resolve_feedback_target" in guide("project_worker_feedback")
    for value in ("../tool_display", "tool_display.py", "os"):
        with pytest.raises(ValueError):
            guide(value)


def test_compiles_valid_tool_display_case_to_parseable_pytest():
    source = compile_functions("tool_display", [case()])
    ast.parse(source)
    assert "_sut.display_tool_name(**json.loads(" in source
    assert "def test_generated_000_simple()" in source
    assert "\\\\u8bfb\\\\u53d6\\\\u6587\\\\u4ef6" in source


def test_compiles_worker_feedback_tuple_contract():
    source = compile_functions("project_worker_feedback", [case(
        call="resolve_feedback_target",
        args={"decision": {"route": "project_worker_feedback", "project_id": "p1", "confidence": "high"},
              "mapped_project_ids": ["p1"], "active_project_ids": ["p1"]},
        expected=["p1", None],
    )])
    assert "assert actual == tuple(expected)" in source
    ast.parse(source)


@pytest.mark.parametrize("module, item", [
    ("tool_display", case(call="display_tool_name", args={"tool": "read_file", "unexpected": 1})),
    ("tool_display", {"name": "simple", "call": "__import__", "args": {}, "expected": None}),
    ("tool_display", {"name": "simple", "call": "display_tool_name", "args": {}, "expected": None}),
    ("tool_display", {"name": "simple", "call": "display_tool_name", "args": {"tool": "x"}, "expected": float("nan")}),
    ("tool_display", {"name": "simple", "call": "display_tool_name", "args": {"tool": "x", "summary": object()}, "expected": None}),
])
def test_rejects_non_allowlisted_or_non_json_cases(module, item):
    with pytest.raises(ValueError):
        compile_functions(module, [item])


def test_rejects_extra_case_fields_and_duplicate_names():
    item = case()
    with pytest.raises(ValueError):
        compile_functions("tool_display", [{**item, "source": "print('bad')"}])
    with pytest.raises(ValueError):
        compile_functions("tool_display", [item, item])


def test_model_strings_remain_json_data_not_generated_statements():
    marker = "not_a_generated_statement"
    source = compile_functions("tool_display", [case(args={"tool": marker + "\\n__import__('os')"}, expected="literal")])
    ast.parse(source)
    assert f"def {marker}" not in source
    assert "actual = _sut.display_tool_name(**json.loads(" in source
    assert marker in source


def test_batch_notice_compiles_nested_json_arguments():
    row = {"project_id": "p1", "status": "failed", "error_code": "provider_request_failed"}
    source = compile_functions("worker_outcome_user_copy", [case(
        call="format_worker_batch_failure_notice", args={"rows": [row]},
        expected="各项目 worker 结果摘要：\n· 项目 p1：模型外发请求未完成；请检查网络、模型配置与 API 密钥后重试。",
    )])
    ast.parse(source)
    assert "format_worker_batch_failure_notice" in source
