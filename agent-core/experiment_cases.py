from __future__ import annotations

"""Compile model-authored lifecycle scenarios into deterministic pytest source.

The input is data only. No Python expression, import, or code fragment from the
model is copied into the generated test module.
"""

import io
import re
import tarfile
from typing import Any

_GENERATED_PATH = "agent-core/tests/test_generated_experiment.py"
_MAX_CASES = 32
_MAX_STEPS = 32
_MAX_SOURCE_BYTES = 1024 * 1024
_MAX_ARCHIVE_BYTES = 8 * 1024 * 1024

_METHOD_ARGS: dict[str, frozenset[str]] = {
    "start_or_activate": frozenset({"mode"}),
    "enqueue": frozenset({"mode"}),
    "request_stop": frozenset({"reason", "expected_run_id"}),
    "finish": frozenset({"finish_reason", "ok", "final_state", "run_id"}),
    "snapshot": frozenset(),
}
_SNAPSHOT_FIELDS = frozenset({
    "run_id", "mode", "state", "sequence", "cancel_requested", "cancel_reason",
    "finish_reason", "ok", "started_at", "ended_at",
})

CASE_GUIDE = '''\n\n可选的 execution_lifecycle 声明式回归场景格式（只输出 JSON 数据，不写 Python）：\n[
  {"name":"stop_running_execution","steps":[
    {"call":"start_or_activate","args":{"mode":"agent"},"assert":{"state":"running","sequence":1}},
    {"call":"request_stop","args":{"reason":"user"},"assert":{"state":"stopping","sequence":2,"cancel_requested":true,"changed":true}},
    {"call":"finish","args":{"finish_reason":"stopped","ok":true},"assert":{"state":"settled","sequence":3,"ok":true,"changed":true}}
  ]
]。\n每个场景严格只有 name、steps；每步严格只有 call、args、assert。允许 call: start_or_activate、enqueue、request_stop、finish、snapshot。assert 是返回快照字段的精确值；request_stop/finish 额外可断言 changed（返回二元组的第二项）。快照字段白名单：run_id、mode、state、sequence、cancel_requested、cancel_reason、finish_reason、ok、started_at、ended_at。args 只可用该方法真实参数和 JSON 标量（字符串、整数、布尔、null）。场景相互隔离，run_id 与时钟由测试固定。不要写表达式、代码、导入、路径、回调或额外键。没有源码证据支持的预期行为不要编造。'''


def _fail(message: str) -> None:
    raise ValueError(message)


def _json_scalar(value: Any, label: str) -> None:
    if value is None or type(value) in (str, bool, int):
        if type(value) is str and (len(value) > 500 or "\x00" in value):
            _fail(f"{label} string is invalid or too long")
        if type(value) is int and not -1_000_000_000 <= value <= 1_000_000_000:
            _fail(f"{label} integer is out of range")
        return
    _fail(f"{label} must be a JSON scalar")


def _validate_cases(cases: Any) -> list[dict[str, Any]]:
    if type(cases) is not list or not cases or len(cases) > _MAX_CASES:
        _fail(f"cases must be a non-empty list of at most {_MAX_CASES} items")
    normalized: list[dict[str, Any]] = []
    names: set[str] = set()
    total_steps = 0
    for index, case in enumerate(cases):
        if type(case) is not dict or set(case) != {"name", "steps"}:
            _fail(f"case {index} must contain exactly name and steps")
        name, steps = case["name"], case["steps"]
        if type(name) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            _fail(f"case {index} has an invalid name")
        if name in names:
            _fail("case names must be unique")
        names.add(name)
        if type(steps) is not list or not steps or len(steps) > _MAX_STEPS:
            _fail(f"case {name} must contain 1..{_MAX_STEPS} steps")
        total_steps += len(steps)
        normalized_steps = []
        for step_index, step in enumerate(steps):
            label = f"case {name} step {step_index}"
            if type(step) is not dict or set(step) != {"call", "args", "assert"}:
                _fail(f"{label} must contain exactly call, args, and assert")
            method, args, assertions = step["call"], step["args"], step["assert"]
            if type(method) is not str or method not in _METHOD_ARGS:
                _fail(f"{label} uses a disallowed lifecycle method")
            if type(args) is not dict or not set(args).issubset(_METHOD_ARGS[method]):
                _fail(f"{label} has unknown arguments")
            required_args = {
                "start_or_activate": {"mode"},
                "enqueue": {"mode"},
                "finish": {"finish_reason", "ok"},
            }.get(method, set())
            if not required_args.issubset(args):
                _fail(f"{label} is missing required arguments")
            if method in {'start_or_activate','enqueue'} and (type(args.get('mode')) is not str or not args['mode'].strip()):
                _fail(f'{label} requires a nonempty mode')
            if method == 'finish' and (type(args.get('ok')) is not bool or type(args.get('finish_reason')) is not str):
                _fail(f'{label} requires finish_reason and boolean ok')
            if 'reason' in args and type(args['reason']) is not str:
                _fail(f'{label} requires string reason')
            if args.get('final_state') not in (None, 'settled', 'failed', 'paused'):
                _fail(f'{label} invalid final_state')
            for key, value in args.items():
                _json_scalar(value, f"{label} argument {key}")
            if type(assertions) is not dict or not assertions:
                _fail(f"{label} assertions must be a non-empty object")
            allowed_assertions = _SNAPSHOT_FIELDS | ({"changed"} if method in {"request_stop", "finish"} else set())
            if not set(assertions).issubset(allowed_assertions):
                _fail(f"{label} has unknown assertion fields")
            for key, value in assertions.items():
                _json_scalar(value, f"{label} assertion {key}")
            if method in {"request_stop", "finish"} and "changed" in assertions and type(assertions["changed"]) is not bool:
                _fail(f"{label} changed assertion must be boolean")
            normalized_steps.append({"call": method, "args": args, "assert": assertions})
        normalized.append({"name": name, "steps": normalized_steps})
    if total_steps > 256:
        _fail("total scenario steps exceed 256")
    return normalized


def compile_cases(cases: Any) -> str:
    """Return deterministic pytest source for strict declarative lifecycle cases."""
    normalized = _validate_cases(cases)
    lines = [
        '"""Generated deterministic tests; input was validated declarative data."""',
        '# experiment-cases-generated:v1',
        "from execution_lifecycle import ExecutionLifecycle",
        "",
    ]
    for case_index, case in enumerate(normalized):
        lines += [f"def test_generated_case_{case_index:03d}_{case['name']}():",
                  "    clock_values = iter(range(1000, 2000))",
                  "    run_ids = iter(" + repr([f"generated-{case_index}-{n}" for n in range(len(case["steps"]) + 1)]) + ")",
                  "    lifecycle = ExecutionLifecycle(run_id_factory=lambda: next(run_ids), clock=lambda: float(next(clock_values)))"]
        for step_index, step in enumerate(case["steps"]):
            method = step["call"]
            lines.append(f"    result_{step_index} = lifecycle.{method}(**{step['args']!r})")
            if method in {"request_stop", "finish"}:
                lines.append(f"    snapshot_{step_index}, changed_{step_index} = result_{step_index}")
                snapshot_name = f"snapshot_{step_index}"
                for key, value in step["assert"].items():
                    if key == "changed":
                        lines.append(f"    assert changed_{step_index} is {value!r}")
                    else:
                        lines.append(f"    assert {snapshot_name} is not None")
                        lines.append(f"    assert {snapshot_name}.{key} == {value!r}")
            else:
                snapshot_name = f"result_{step_index}"
                for key, value in step["assert"].items():
                    lines.append(f"    assert {snapshot_name} is not None")
                    lines.append(f"    assert {snapshot_name}.{key} == {value!r}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def augment(archive: bytes, source: str) -> bytes:
    """Add the generated pytest module to a broker-format tar archive safely."""
    if type(source) is not str:
        _fail('source must be text')
    # Only compiler-emitted source is eligible for the runner archive. The marker
    # is deliberately not sufficient by itself; require the compiler module/import
    # and generated test naming convention as an additional shape check.
    if ("# experiment-cases-generated:v1\n" not in source or
            "from execution_lifecycle import ExecutionLifecycle\n" not in source or
            not re.search(r"(?m)^def test_generated_case_[0-9]{3}_[a-z][a-z0-9_]{0,63}\(\):$", source)):
        _fail("source is not in the generated experiment test format")
    return _pack(archive, source)


def augment_functions(archive: bytes, module: str, cases: list) -> bytes:
    from experiment_functions import compile_functions
    source = compile_functions(module, cases)
    return _pack(archive, source)


_ROUTING_CONTRACT = """

def test_fixed_feedback_contract():
    from project_worker_feedback import resolve_feedback_target
    for confidence in ('low', 'high'):
        for mapped in ([], ['alpha']):
            for active in ([], ['alpha']):
                decision = {'route':'project_worker_feedback','confidence':confidence,'project_id':'alpha'}
                target, reason = resolve_feedback_target(decision, mapped_project_ids=mapped, active_project_ids=active)
                expected = 'alpha' if confidence == 'high' and mapped and active else None
                assert target == expected
    for project in ('ambiguous', 'none', '', None, 'ALPHA'):
        target, _ = resolve_feedback_target({'route':'project_worker_feedback','confidence':'high','project_id':project}, mapped_project_ids=['alpha'], active_project_ids=['alpha'])
        assert target is None
"""


ROUTING_TEST = 'agent-core/tests/test_fixed_feedback_contract.py'


def add_routing_contract(archive):
    return _pack(archive, _ROUTING_CONTRACT, ROUTING_TEST)


def _pack(archive: bytes, source: str, target=_GENERATED_PATH) -> bytes:
    if type(archive) is not bytes or not archive or len(archive) > _MAX_ARCHIVE_BYTES:
        _fail("archive must be non-empty bytes within the archive size limit")
    if type(source) is not str:
        _fail("source must be text")
    try:
        encoded = source.encode("utf-8", "strict")
    except UnicodeError as exc:
        raise ValueError("source must be valid UTF-8") from exc
    if not encoded or len(encoded) > _MAX_SOURCE_BYTES:
        _fail("source is empty or exceeds the source size limit")
    # Verify it parses, but never execute or import model-provided source here.
    try:
        compile(source, target, "exec")
    except (SyntaxError, ValueError, TypeError) as exc:
        raise ValueError("generated source must be syntactically valid Python") from exc

    entries: list[tuple[str, bytes, tarfile.TarInfo]] = []
    seen: set[str] = set()
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tar:
            members = tar.getmembers()
            if len(members) >= 4096:
                _fail("archive contains too many members")
            for member in members:
                name = member.name
                parts = name.split("/")
                if (not name.startswith("agent-core/") or not name.endswith(".py") or
                        name.startswith("/") or "\\" in name or any(p in ("", ".", "..") for p in parts) or
                        not member.isfile()):
                    _fail("archive contains a disallowed path or non-regular member")
                if name in seen:
                    _fail("archive contains duplicate paths")
                if name.casefold() == target.casefold():
                    _fail("archive already contains the generated test path")
                seen.add(name)
                total += member.size
                if member.size < 0 or total + len(encoded) > _MAX_ARCHIVE_BYTES:
                    _fail("archive expanded size exceeds the configured bound")
                stream = tar.extractfile(member)
                if stream is None:
                    _fail("archive member content is unavailable")
                content = stream.read(member.size + 1)
                if len(content) != member.size:
                    _fail("archive member size does not match its header")
                entries.append((name, content, member))
    except (tarfile.TarError, OSError) as exc:
        raise ValueError("archive is not a valid tar archive") from exc

    output = io.BytesIO()
    try:
        with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name, content, old_info in entries:
                info = tarfile.TarInfo(name)
                info.size = len(content)
                info.mode = old_info.mode & 0o777
                info.mtime = old_info.mtime
                info.uid = old_info.uid
                info.gid = old_info.gid
                info.uname = old_info.uname
                info.gname = old_info.gname
                tar.addfile(info, io.BytesIO(content))
            info = tarfile.TarInfo(target)
            info.size = len(encoded)
            info.mode = 0o644
            info.mtime = info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(encoded))
    except (tarfile.TarError, OSError) as exc:
        raise ValueError("could not construct generated test archive") from exc
    result = output.getvalue()
    if len(result) > _MAX_ARCHIVE_BYTES:
        _fail("augmented archive exceeds the archive size limit")
    return result
