"""Builtin run_evolved — execute registry evolved tools (TOOLS.md §7.6, TASKS T-107)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_AGENT_CORE = Path(__file__).resolve().parents[2]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from runtime_guards import SCAFFOLD_DEMO_PREVIEW_CHARS, SUBPROCESS_KILL_WAIT_SEC

from paths import AgentPaths
from tools.registry import EvolvedTool, ToolRegistry, parse_tool_manifest
from tools.schema import ToolErrorCode, ToolResult, tool_fail, tool_ok, to_json

TOOL_NAME = "run_evolved"

# Top-level run_evolved fields merged into write_evolve inner arguments (LLM-visible shortcut).
WRITE_EVOLVE_TOP_KEYS: tuple[str, ...] = (
    "path",
    "content",
    "content_base64",
    "content_workspace_path",
    "on_conflict",
)


# Models sometimes copy the write_evolve shape and put path/content next to tool_name.
_FILE_TOOL_TOP_KEYS: dict[str, tuple[str, ...]] = {
    "create_file": ("path", "content", "dry_run"),
    "append_file": ("path", "content", "dry_run"),
    "rename_entry": ("path", "new_name", "dry_run"),
    "file_info": ("path", "dry_run"),
    "create_directory": ("path", "parents", "dry_run"),
    "write_text": ("path", "file", "content", "on_conflict"),
    "patch_file": ("path", "file", "replacement", "find", "start_line", "end_line", "base_hash", "hunks", "replacements", "encoding", "dry_run", "patch_id"),
    "append_text": ("path", "file", "content"),
}


def coalesce_tool_arguments(outer: dict[str, Any]) -> dict[str, Any]:
    """Merge top-level shortcut fields into the inner arguments object."""
    tool_name = outer.get("tool_name")
    inner = outer.get("arguments")
    if isinstance(inner, str):
        try:
            parsed = json.loads(inner)
        except json.JSONDecodeError:
            parsed = None
        inner = parsed if isinstance(parsed, dict) else {}
    elif not isinstance(inner, dict):
        inner = {}
    name = tool_name.strip() if isinstance(tool_name, str) else ""
    if name == "write_evolve":
        merged = dict(inner)
        for key in WRITE_EVOLVE_TOP_KEYS:
            if key in outer and outer[key] is not None and key not in merged:
                merged[key] = outer[key]
        return merged
    keys = _FILE_TOOL_TOP_KEYS.get(name)
    if not keys:
        return inner
    merged = dict(inner)
    for key in keys:
        if key in outer and outer[key] is not None and key not in merged:
            merged[key] = outer[key]
    if not isinstance(merged.get("path"), str) or not str(merged.get("path") or "").strip():
        file_path = merged.get("file")
        if isinstance(file_path, str) and file_path.strip():
            merged["path"] = file_path.strip()
    return merged


def _annotate_file_change(data: dict[str, Any], tool_name: str, tool_args: dict[str, Any]) -> None:
    """Attach path + a short change line so UI cards are not a bare ok."""
    if tool_name not in {"write_text", "patch_file", "append_text"}:
        return
    path = data.get("path") or data.get("written") or data.get("would_write")
    if not isinstance(path, str) or not path.strip():
        raw = tool_args.get("path") or tool_args.get("file")
        path = raw.strip() if isinstance(raw, str) else ""
    if isinstance(path, str) and path.strip():
        data.setdefault("path", path.strip())
    if isinstance(data.get("change_summary"), str) and data["change_summary"].strip():
        return
    if data.get("dry_run"):
        data["change_summary"] = "预览，未写入"
        return
    if data.get("skipped"):
        data["change_summary"] = "未改（目标已存在，已跳过）"
        return
    if tool_name == "patch_file":
        lines = data.get("lines_changed")
        if isinstance(lines, int):
            data["change_summary"] = f"修改 {lines} 行"
            return
    content = tool_args.get("content") if isinstance(tool_args.get("content"), str) else ""
    replacement = tool_args.get("replacement") if isinstance(tool_args.get("replacement"), str) else ""
    body = content or replacement
    if body.strip():
        first = body.strip().splitlines()[0][:60]
        nlines = body.count("\n") + 1
        verb = "写入" if tool_name == "write_text" else "替换为"
        data["change_summary"] = f"{verb} {nlines} 行：{first}"
    elif path:
        data["change_summary"] = "已写入"


def run(
    arguments: dict[str, Any],
    *,
    registry: ToolRegistry | None = None,
    paths: AgentPaths | None = None,
    allowed_tools: set[str] | None = None,
    cancel_event: threading.Event | None = None,
    current_project_id: str = "",
    confirmation_binding: dict[str, Any] | None = None,
    unrestricted_host_access: bool = False,
) -> ToolResult:
    """Invoke an evolved tool script with JSON stdin; wrap stdout in ToolResult."""
    _ = paths
    started = time.perf_counter()
    registry = registry or ToolRegistry.load()

    tool_name = arguments.get("tool_name")
    if not isinstance(tool_name, str) or not tool_name.strip():
        return _fail("tool_name is required", ToolErrorCode.VALIDATION_ERROR, started)

    tool_args = coalesce_tool_arguments(arguments)

    if tool_name.strip() in {"create_directory", "create_file", "append_file", "rename_entry", "file_info"}:
        flags = [obj["dry_run"] for obj in (arguments, tool_args) if "dry_run" in obj]
        if any(not isinstance(flag, bool) for flag in flags) or len(set(flags)) > 1:
            return _fail("dry_run 必须是布尔值且内外一致", ToolErrorCode.VALIDATION_ERROR, started)
    dry_run_explicit = "dry_run" in arguments or "dry_run" in tool_args
    dry_run = bool(arguments.get("dry_run", False))
    if not dry_run and isinstance(tool_args.get("dry_run"), bool):
        dry_run = tool_args["dry_run"]

    tool = registry.get_evolved(tool_name.strip())
    if tool is None:
        allowed = sorted(allowed_tools or ())
        return _fail(
            f"未知 evolved 工具：{tool_name}",
            ToolErrorCode.TOOL_NOT_FOUND,
            started,
            tool_name=tool_name,
            details={
                "requested_tool": tool_name.strip(),
                "available_tools": allowed,
                "hint": "tool_name 须在本会话 evolved 清单内",
            },
        )

    if tool.status != "active":
        return _fail(
            f"工具「{tool.name}」status={tool.status}，不可执行（须 active）",
            ToolErrorCode.TOOL_NOT_FOUND,
            started,
            tool_name=tool.name,
            details={
                "requested_tool": tool.name,
                "status": tool.status,
                "hint": "已归档/非 active 工具请改用 run_command 或 run_service",
            },
        )

    if allowed_tools is not None and tool.name not in allowed_tools:
        allowed = sorted(allowed_tools)
        scope = tool.scope
        topics = list(tool.topics) if tool.topics else []
        if scope == "common" or "common" in topics:
            hint = "此工具 scope=common 但未出现在 allowed 清单，可能 status 非 active 或 registry 未刷新"
        else:
            hint = (
                f"工具 scope={scope}，当前会话缺少主题「{scope}」。"
                f"可执行「加主题 {scope}」激活，或修改 tool.toml 的 topics 添加「common」后重试。"
            )
        return _fail(
            f"工具「{tool.name}」不在本会话清单",
            ToolErrorCode.TOOL_NOT_FOUND,
            started,
            tool_name=tool.name,
            details={
                "requested_tool": tool.name,
                "available_tools": allowed,
                "hint": hint,
            },
        )

    if dry_run and not tool.policy.dry_run_supported:
        return _fail(
            f"tool {tool.name} does not support dry_run",
            ToolErrorCode.VALIDATION_ERROR,
            started,
            tool_name=tool.name,
        )

    try:
        inner = None
        if (tool.name in {"copy_move", "host_copy_move"} and unrestricted_host_access
                and any(str(tool_args.get(key, "")).strip().lower().startswith("host:unrestricted/")
                        for key in ("source", "dest", "destination"))):
            from host_tools import run_host_copy_move
            direct_payload = dict(tool_args)
            if dry_run_explicit:
                # Match execute_evolved_tool: the wrapper's effective dry_run value
                # is authoritative over any conflicting nested tool argument.
                direct_payload["dry_run"] = dry_run
            inner = run_host_copy_move(direct_payload, paths=paths or registry.agent_paths)
        if inner is None:
            inner = execute_evolved_tool(
                tool,
                tool_args,
                dry_run=dry_run,
                dry_run_explicit=dry_run_explicit,
                cancel_event=cancel_event,
                bound_project_id=current_project_id,
                trusted_binding=(confirmation_binding if tool.name == "download_image" else None),
            )
    except _EvolvedCancelledError:
        return _fail(
            f"tool {tool.name} cancelled",
            ToolErrorCode.VALIDATION_ERROR,
            started,
            tool_name=tool.name,
        )
    except subprocess.TimeoutExpired:
        return _fail(
            f"tool {tool.name} timed out after {tool.policy.timeout_sec}s",
            ToolErrorCode.TIMEOUT,
            started,
            tool_name=tool.name,
        )
    except _EvolvedExecutionError as exc:
        return _fail(str(exc), exc.code, started, tool_name=tool.name, details=exc.details)

    if inner.get("ok") is False:
        message = str(inner.get("error") or inner.get("message") or "evolved tool failed")
        details = dict(inner)
        if tool.name == "run_project_tests":
            from project_verify import enrich_test_failure_payload

            details = enrich_test_failure_payload(details)
            summary = details.get("failure_summary")
            if isinstance(summary, str) and summary.strip():
                message = summary.strip().splitlines()[0][:500]
        code = inner.get("code")
        error_code = code if isinstance(code, str) and code else ToolErrorCode.VALIDATION_ERROR
        return _fail(message, error_code, started, tool_name=tool.name, details=details)

    data = {"tool_name": tool.name}
    for key, value in inner.items():
        if key == "ok":
            continue
        data[key] = value

    _annotate_file_change(data, tool.name, tool_args if isinstance(tool_args, dict) else {})
    return tool_ok(TOOL_NAME, data, duration_ms=_elapsed_ms(started))


def execute_evolved_tool(
    tool: EvolvedTool,
    arguments: dict[str, Any],
    *,
    dry_run: bool = False,
    dry_run_explicit: bool = True,
    cancel_event: threading.Event | None = None,
    bound_project_id: str = "",
    trusted_binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run ``tool`` entry script; return parsed JSON from stdout."""
    payload = dict(arguments)
    if tool.name == "download_image":
        # A JSON/model argument can never grant the private executor confirmation token.
        payload.pop("_executor_confirmation_binding", None)
    if dry_run_explicit:
        payload["dry_run"] = dry_run
    if tool.name == "project_catalog":
        # This private binding is overwritten by the executor and cannot be chosen by the model.
        payload["_bound_project_id"] = bound_project_id.strip()
    if tool.name == "download_image" and trusted_binding is not None:
        # Internal transport field, overwritten after model arguments are copied.
        payload["_executor_confirmation_binding"] = trusted_binding

    # A persistent interactive terminal cannot be owned by this short-lived
    # evolved-tool subprocess on Windows: the host may reap its descendants
    # when the JSON request completes.  Run the terminal adapter in the
    # long-lived agent process so its PTY worker has the correct lifetime.
    if tool.name in _IN_PROCESS_TOOL_RUNNERS:
        return _execute_in_process_tool(tool, payload)

    stdin = json.dumps(payload, ensure_ascii=False)

    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8:replace")

    owns_test_tree = tool.name in {"structured_test", "run_project_tests"}
    proc = subprocess.Popen(
        [sys.executable, str(tool.entry.script_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(tool.directory),
        env=env,
        start_new_session=owns_test_tree and os.name != "nt",
    )
    assert proc.stdin is not None
    proc.stdin.write(stdin)
    proc.stdin.close()
    proc.stdin = None

    # Read stdout / stderr in background threads to prevent Windows pipe deadlock.
    # When evolved tool output exceeds ~4 KB, the OS pipe buffer fills, the child
    # blocks on write, and a bare poll() loop never sees it exit (BUG-014).
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []

    def _read(stream, chunks):
        while True:
            chunk = stream.read(8192)
            if not chunk:
                return
            chunks.append(chunk)

    stdout_thread = threading.Thread(target=_read, args=(proc.stdout, stdout_chunks), daemon=True)
    stderr_thread = threading.Thread(target=_read, args=(proc.stderr, stderr_chunks), daemon=True)
    stdout_thread.start()
    stderr_thread.start()

    deadline = time.monotonic() + tool.policy.timeout_sec
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_subprocess(proc, tree=owns_test_tree)
            stdout_thread.join(timeout=2)
            stderr_thread.join(timeout=2)
            _close_process_pipes(proc)
            raise _EvolvedCancelledError()
        if time.monotonic() >= deadline:
            _terminate_subprocess(proc, tree=owns_test_tree)
            stdout_thread.join(timeout=2)
            stderr_thread.join(timeout=2)
            _close_process_pipes(proc)
            raise subprocess.TimeoutExpired(cmd=proc.args, timeout=tool.policy.timeout_sec)
        time.sleep(0.05)

    stdout_thread.join(timeout=5)
    stderr_thread.join(timeout=5)
    _close_process_pipes(proc)
    stdout = "".join(stdout_chunks)
    stderr = "".join(stderr_chunks)

    try:
        inner = _parse_stdout_json(stdout)
    except json.JSONDecodeError as exc:
        if proc.returncode != 0:
            message = stderr.strip() or f"process exited with code {proc.returncode}"
            raise _EvolvedExecutionError(
                message,
                code=ToolErrorCode.VALIDATION_ERROR,
                details={
                    "exit_code": proc.returncode,
                    "stderr": stderr.strip(),
                    "stdout": stdout.strip(),
                },
            ) from exc
        raise _EvolvedExecutionError(
            f"invalid JSON on stdout: {exc}",
            code=ToolErrorCode.VALIDATION_ERROR,
            details={"stdout": stdout.strip()},
        ) from exc

    if not isinstance(inner, dict):
        raise _EvolvedExecutionError(
            "stdout JSON must be an object",
            code=ToolErrorCode.VALIDATION_ERROR,
            details={"stdout": stdout.strip()},
        )

    if proc.returncode != 0:
        message = str(inner.get("error") or inner.get("message") or stderr.strip() or "")
        if not message:
            message = f"process exited with code {proc.returncode}"
        inner_code = inner.get("code")
        raise _EvolvedExecutionError(
            message,
            code=inner_code if isinstance(inner_code, str) and inner_code else ToolErrorCode.VALIDATION_ERROR,
            details={
                "exit_code": proc.returncode,
                "stderr": stderr.strip(),
                **inner,
            },
        )

    return inner


_IN_PROCESS_TOOL_RUNNERS: dict[str, str] = {
    "interactive_terminal": "interactive_terminal",
    "patch_file": "run_patch",
    "write_text": "run_write",
    "git_diff": "run_git_diff",
    "git_snapshot": "run_snapshot",
}
_IN_PROCESS_MODULE_CACHE: dict[tuple[str, str, int], Any] = {}


def _execute_in_process_tool(tool: EvolvedTool, payload: dict[str, Any]) -> dict[str, Any]:
    """Execute a lifecycle-sensitive or high-frequency evolved tool without a child wrapper."""
    runner_name = _IN_PROCESS_TOOL_RUNNERS.get(tool.name)
    if not runner_name:
        raise _EvolvedExecutionError(
            f"unsupported in-process evolved tool: {tool.name}",
            code=ToolErrorCode.VALIDATION_ERROR,
        )
    script_resolved = str(tool.entry.script_path.resolve())
    try:
        mtime_ns = tool.entry.script_path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    cache_key = (tool.name, script_resolved, mtime_ns)
    module = _IN_PROCESS_MODULE_CACHE.get(cache_key)
    if module is None:
        module_name = f"_evolved_in_process_{tool.name}_{abs(hash(script_resolved))}"
        spec = importlib.util.spec_from_file_location(module_name, tool.entry.script_path)
        if spec is None or spec.loader is None:
            raise _EvolvedExecutionError(
                f"cannot load in-process evolved tool: {tool.name}",
                code=ToolErrorCode.VALIDATION_ERROR,
            )
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        _IN_PROCESS_MODULE_CACHE[cache_key] = module

    runner = getattr(module, runner_name, None)
    if not callable(runner):
        raise _EvolvedExecutionError(
            f"in-process evolved tool {tool.name} has no {runner_name} runner",
            code=ToolErrorCode.VALIDATION_ERROR,
        )
    try:
        result = runner(payload)
    except _EvolvedExecutionError:
        raise
    except Exception as exc:
        raise _EvolvedExecutionError(
            f"in-process evolved tool failed: {exc}",
            code=ToolErrorCode.VALIDATION_ERROR,
        ) from exc
    if not isinstance(result, dict):
        raise _EvolvedExecutionError(
            "in-process evolved tool must return an object",
            code=ToolErrorCode.VALIDATION_ERROR,
        )
    return result


def run_scaffold_demo(
    tool: EvolvedTool,
    *,
    cancel_event: threading.Event | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    """Run ``python main.py demo`` for scaffold acceptance (T-1514; no confirm)."""
    main_py = tool.entry.script_path
    rel_dir = tool.relative_dir
    base: dict[str, Any] = {
        "tool_name": tool.name,
        "tool_dir": rel_dir,
        "attempted": False,
    }
    if not main_py.is_file():
        return {
            **base,
            "ok": False,
            "skipped_reason": "main.py missing",
        }

    limit = timeout_sec if timeout_sec is not None else float(tool.policy.timeout_sec)
    proc = subprocess.Popen(
        [sys.executable, str(main_py), "demo"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(tool.directory),
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8:replace"},
    )

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []

    def _drain(stream, chunks):
        while True:
            chunk = stream.read(8192)
            if not chunk:
                return
            chunks.append(chunk)

    st_reader = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    se_reader = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    st_reader.start()
    se_reader.start()

    deadline = time.monotonic() + limit
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_subprocess(proc)
            st_reader.join(timeout=2)
            se_reader.join(timeout=2)
            _close_process_pipes(proc)
            return {
                **base,
                "ok": False,
                "attempted": True,
                "cancelled": True,
                "exit_code": None,
                "skipped_reason": "cancelled",
            }
        if time.monotonic() >= deadline:
            _terminate_subprocess(proc)
            st_reader.join(timeout=2)
            se_reader.join(timeout=2)
            _close_process_pipes(proc)
            return {
                **base,
                "ok": False,
                "attempted": True,
                "exit_code": None,
                "skipped_reason": f"timed out after {int(limit)}s",
            }
        time.sleep(0.05)

    st_reader.join(timeout=5)
    se_reader.join(timeout=5)
    _close_process_pipes(proc)
    stdout = "".join(stdout_chunks)
    stderr = "".join(stderr_chunks)
    exit_code = proc.returncode if proc.returncode is not None else -1
    stdout_text = stdout or ""
    stderr_text = stderr or ""
    preview_limit = SCAFFOLD_DEMO_PREVIEW_CHARS
    return {
        **base,
        "ok": exit_code == 0,
        "attempted": True,
        "exit_code": exit_code,
        "stdout": stdout_text[:preview_limit],
        "stderr": stderr_text[:preview_limit],
        "stdout_truncated": len(stdout_text) > preview_limit,
        "stderr_truncated": len(stderr_text) > preview_limit,
    }


def _terminate_subprocess(proc: subprocess.Popen[str], *, tree: bool = False) -> None:
    if tree:
        try:
            if os.name == "nt" and proc.poll() is None:
                subprocess.run(
                    ["taskkill", "/pid", str(proc.pid), "/t", "/f"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=3, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            elif os.name != "nt":
                import signal

                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=SUBPROCESS_KILL_WAIT_SEC)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=SUBPROCESS_KILL_WAIT_SEC)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _close_process_pipes(proc: subprocess.Popen[str]) -> None:
    """Close inherited pipe wrappers after reader threads have drained them."""
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is None:
            continue
        try:
            stream.close()
        except (OSError, ValueError):
            pass


class _EvolvedCancelledError(RuntimeError):
    """Raised when evolved subprocess is stopped via cancel_event."""


class _EvolvedExecutionError(RuntimeError):
    def __init__(self, message: str, *, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


def _parse_stdout_json(stdout: str) -> dict[str, Any]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise json.JSONDecodeError("empty stdout", stdout, 0)
    parsed = json.loads(lines[-1])
    if not isinstance(parsed, dict):
        raise json.JSONDecodeError("expected JSON object", lines[-1], 0)
    return parsed


def _fail(
    message: str,
    code: str,
    started: float,
    *,
    tool_name: str | None = None,
    details: dict[str, Any] | None = None,
) -> ToolResult:
    merged = dict(details or {})
    if tool_name is not None:
        merged.setdefault("tool_name", tool_name)
    return tool_fail(
        TOOL_NAME,
        code,
        message,
        duration_ms=_elapsed_ms(started),
        details=merged or None,
    )


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _demo() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        evolve = Path(tmp)
        tool_dir = evolve / "tools" / "common" / "echo_json"
        tool_dir.mkdir(parents=True)
        (tool_dir / "main.py").write_text(
            """import json
import sys

payload = json.load(sys.stdin)
if payload.get("dry_run"):
    print(json.dumps({"ok": True, "dry_run": True, "received": payload}))
else:
    print(json.dumps({"ok": True, "echo": payload.get("message", "")}))
""",
            encoding="utf-8",
        )
        manifest = tool_dir / "tool.toml"
        manifest.write_text(
            """[tool]
name = "echo_json"
description = "Echo stdin payload"
version = "1.0.0"
status = "active"
topics = ["common"]

[entry]
type = "python"
path = "main.py"

[schema.input]
type = "object"
required = ["message"]
[schema.input.properties.message]
type = "string"

[schema.output]
type = "object"

[policy]
confirm = true
dry_run_supported = true
workspace_only = true
timeout_sec = 30
""",
            encoding="utf-8",
        )

        paths = AgentPaths.discover()
        tool = parse_tool_manifest(manifest, evolve_dir=evolve)
        registry = ToolRegistry(agent_paths=paths, evolved=[tool])

        live = run(
            {"tool_name": "echo_json", "arguments": {"message": "hello"}, "dry_run": False},
            registry=registry,
        )
        assert live.ok and live.data["echo"] == "hello"
        print(f"[PASS] execute: {live.data}")

        dry = run(
            {"tool_name": "echo_json", "arguments": {"message": "hello"}, "dry_run": True},
            registry=registry,
        )
        assert dry.ok and dry.data.get("dry_run") is True
        print("[PASS] dry_run")

        missing = run({"tool_name": "missing", "arguments": {}}, registry=registry)
        assert not missing.ok and missing.error.code == ToolErrorCode.TOOL_NOT_FOUND
        print("[PASS] tool_not_found")

        blocked = run(
            {"tool_name": "echo_json", "arguments": {"message": "x"}},
            registry=registry,
            allowed_tools=set(),
        )
        assert not blocked.ok and blocked.error.code == ToolErrorCode.TOOL_NOT_FOUND
        print("[PASS] session allowlist")

        sleepy_dir = evolve / "tools" / "common" / "sleepy"
        sleepy_dir.mkdir(parents=True)
        (sleepy_dir / "main.py").write_text(
            """import json, sys, time
json.load(sys.stdin)
time.sleep(30)
print(json.dumps({"ok": True}))
""",
            encoding="utf-8",
        )
        sleepy_manifest = sleepy_dir / "tool.toml"
        sleepy_manifest.write_text(
            """[tool]
name = "sleepy"
description = "sleep for cancel demo"
version = "1.0.0"
status = "active"
topics = ["common"]

[entry]
type = "python"
path = "main.py"

[schema.input]
type = "object"

[schema.output]
type = "object"

[policy]
confirm = false
dry_run_supported = false
workspace_only = true
timeout_sec = 60
""",
            encoding="utf-8",
        )
        sleepy_tool = parse_tool_manifest(sleepy_manifest, evolve_dir=evolve)
        sleepy_registry = ToolRegistry(agent_paths=paths, evolved=[sleepy_tool])
        cancel = threading.Event()

        def _cancel_soon() -> None:
            time.sleep(0.15)
            cancel.set()

        threading.Thread(target=_cancel_soon, daemon=True).start()
        cancelled = run(
            {"tool_name": "sleepy", "arguments": {}},
            registry=sleepy_registry,
            cancel_event=cancel,
        )
        assert not cancelled.ok
        print("[PASS] T-1512: cancel_event terminates evolved subprocess")

        demo_dir = evolve / "tools" / "common" / "demo_pass"
        demo_dir.mkdir(parents=True)
        (demo_dir / "main.py").write_text(
            'if __name__ == "__main__":\n    print("[PASS] scaffold demo")\n',
            encoding="utf-8",
        )
        demo_manifest = demo_dir / "tool.toml"
        demo_manifest.write_text(
            """[tool]
name = "demo_pass"
description = "scaffold demo pass"
version = "1.0.0"
status = "active"
topics = ["common"]

[entry]
type = "python"
path = "main.py"

[schema.input]
type = "object"

[schema.output]
type = "object"

[policy]
confirm = false
dry_run_supported = false
workspace_only = true
timeout_sec = 30
""",
            encoding="utf-8",
        )
        demo_tool = parse_tool_manifest(demo_manifest, evolve_dir=evolve)
        demo_out = run_scaffold_demo(demo_tool)
        assert demo_out.get("attempted") and demo_out.get("exit_code") == 0
        print("[PASS] T-1514: run_scaffold_demo executes main.py demo")

        import base64

        we = registry.get_evolved("write_evolve")
        if we is not None:
            flat_body = coalesce_tool_arguments(
                {
                    "tool_name": "write_evolve",
                    "path": "evolve/tools/common/flat_demo/main.py",
                    "content_base64": base64.b64encode(b"print('flat')\n").decode("ascii"),
                    "on_conflict": "overwrite",
                }
            )
            assert flat_body.get("path", "").endswith("main.py")
            assert "content_base64" in flat_body
            print("[PASS] coalesce_tool_arguments merges top-level write_evolve fields")

            bad_we = run(
                {
                    "tool_name": "write_evolve",
                    "path": "not/a/valid/path",
                    "content_base64": base64.b64encode(b"x").decode("ascii"),
                    "on_conflict": "overwrite",
                },
                registry=registry,
            )
            assert not bad_we.ok
            assert bad_we.error.message != "process exited with code 1"
            assert "path must match" in bad_we.error.message
            print("[PASS] evolved stdout JSON error surfaced (not empty stderr)")

        print(to_json(live, indent=2))


if __name__ == "__main__":
    _demo()
