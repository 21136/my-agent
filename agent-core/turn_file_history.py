"""Per-turn history for paths actually changed by an authorized file tool."""
from __future__ import annotations

import base64
import contextvars
import difflib
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

_TURN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MAX_TRACKED_FILE_BYTES = 8 * 1024 * 1024


class TurnFileHistoryError(ValueError):
    pass


def _sha(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _validate_turn_id(turn_id: Any) -> str:
    if type(turn_id) is not str or _TURN_ID.fullmatch(turn_id) is None:
        raise TurnFileHistoryError("turn_id must be a canonical UUID")
    return turn_id


def _safe_root(root: Path) -> Path:
    resolved = root.resolve(strict=True)
    if not resolved.is_dir() or root.is_symlink():
        raise TurnFileHistoryError("project root is not a safe directory")
    return resolved


def _resolve_file(root: Path, rel: str) -> Path:
    if type(rel) is not str or not rel or "\\" in rel:
        raise TurnFileHistoryError("invalid relative path")
    pure = PurePosixPath(rel)
    if pure.is_absolute() or any(p in {"", ".", ".."} for p in pure.parts):
        raise TurnFileHistoryError("path escapes project root")
    root = _safe_root(root)
    target = root.joinpath(*pure.parts)
    cur = root
    for part in pure.parts:
        cur = cur / part
        if cur.is_symlink():
            raise TurnFileHistoryError("symlink paths are not eligible for history")
    if not target.resolve(strict=False).is_relative_to(root):
        raise TurnFileHistoryError("path escapes project root")
    return target


def _bytes(path: Path) -> bytes | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise TurnFileHistoryError("tracked target is not a regular file")
    if path.stat().st_size > _MAX_TRACKED_FILE_BYTES:
        raise TurnFileHistoryError("tracked file exceeds safe history size")
    return path.read_bytes()


@dataclass
class TurnCapture:
    session_dir: Path
    turn_id: str
    root: Path
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    conflicts: dict[str, str] = field(default_factory=dict)
    tests: list[dict[str, Any]] = field(default_factory=list)
    _token: Any = None


_ACTIVE: contextvars.ContextVar[TurnCapture | None] = contextvars.ContextVar("turn_file_capture", default=None)


def bound_internal_project_root(paths: Any, session: Any) -> Path:
    """Resolve only the canonical in-agent workspace/<project_id> binding."""
    from project_mode import project_dir, normalize_project_id

    pid = getattr(getattr(session, "meta", None), "project_id", "")
    raw_root = getattr(getattr(session, "meta", None), "project_root", "")
    if (getattr(getattr(session, "meta", None), "active_shell", "") != "project"
            or type(pid) is not str or not pid or type(raw_root) is not str):
        raise TurnFileHistoryError("session is not bound to an active project")
    pid = normalize_project_id(pid)
    canonical = f"workspace/{pid}"
    if raw_root.replace("\\", "/").strip("/") != canonical:
        raise TurnFileHistoryError("external or noncanonical project root is not eligible for turn undo")
    expected = paths.workspace / pid
    root = project_dir(paths, pid)
    if expected.is_symlink() or root.is_symlink():
        raise TurnFileHistoryError("project root cannot be a link")
    expected = expected.resolve(strict=True)
    root = root.resolve(strict=True)
    if root != expected or not root.is_relative_to(paths.workspace.resolve(strict=True)):
        raise TurnFileHistoryError("project root mapping changed or escapes workspace")
    return root

def begin_turn(session_dir: Path, turn_id: str, root: Path) -> TurnCapture:
    _validate_turn_id(turn_id)
    capture = TurnCapture(session_dir=session_dir, turn_id=turn_id, root=_safe_root(root))
    capture._token = _ACTIVE.set(capture)
    return capture


def detach_turn(capture: TurnCapture) -> None:
    """Reset ContextVar in the task that installed it (never in to_thread)."""
    if capture._token is not None:
        _ACTIVE.reset(capture._token)
        capture._token = None


def persist_turn(capture: TurnCapture) -> list[dict[str, Any]]:
    files: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for rel, item in sorted(capture.files.items()):
        before, after = item["before"], item["after"]
        if before == after or rel in capture.conflicts:
            continue
        status = "added" if before is None else "deleted" if after is None else "modified"
        diff = ""
        try:
            old = (before or b"").decode("utf-8").splitlines()
            new = (after or b"").decode("utf-8").splitlines()
            lines = difflib.unified_diff(old, new, lineterm="",
                fromfile=f"a/{rel}" if before is not None else "/dev/null",
                tofile=f"b/{rel}" if after is not None else "/dev/null")
            diff = "\n".join(lines)
            if len(diff) > 200000:
                diff = diff[:200000] + "\n… 差异过长，已截断"
            elif not diff:
                diff = "仅换行符或空文件状态发生变化"
        except UnicodeDecodeError:
            pass
        files[rel] = {"before": base64.b64encode(before).decode("ascii") if before is not None else None,
                      "after_hash": _sha(after), "status": status, "diff": diff,
                      "trash_path": item.get("trash_path")}
        rows.append({"path": rel, "status": status, "before_hash": _sha(before), "after_hash": _sha(after), "diff": diff})
    _atomic_json(_manifest_path(capture.session_dir, capture.turn_id),
                 {"version": 1, "root": str(capture.root), "files": files, "conflicts": capture.conflicts, "tests": capture.tests})
    return rows


def end_turn(capture: TurnCapture) -> list[dict[str, Any]]:
    detach_turn(capture)
    return persist_turn(capture)


def record_authorized_write(paths: Any, raw_path: str, operation: Any) -> Any:
    """Capture only an authorized text edit/trash operation's exact target."""
    capture = _ACTIVE.get()
    if capture is None:
        return operation()
    try:
        target = Path(paths.resolve_under_agent_for_write(raw_path, must_exist=False)).resolve(strict=False)
        if not target.is_relative_to(capture.root):
            raise TurnFileHistoryError("outside project")
        rel = target.relative_to(capture.root).as_posix()
        before = _bytes(target)
    except Exception:
        return operation()
    if rel in capture.conflicts:
        return operation()
    prior = capture.files.get(rel)
    if prior is not None and _sha(before) != prior["after_hash"]:
        capture.conflicts[rel] = "changed_outside_authorized_tool_between_writes"
        capture.files.pop(rel, None)
        return operation()
    result = operation()
    if not getattr(result, "ok", False):
        return result
    data = result.data if isinstance(getattr(result, "data", None), dict) else {}
    if data.get("skipped") is True or data.get("dry_run") is True:
        return result
    # Tools report their canonical path; do not track a renamed or redirected destination.
    result_path = data.get("path")
    if type(result_path) is str:
        try:
            actual = Path(paths.resolve_under_agent_for_write(result_path, must_exist=False)).resolve(strict=False)
            if actual != target:
                return result
        except Exception:
            return result
    try:
        after = _bytes(target)
    except Exception:
        capture.conflicts[rel] = "could_not_verify_post_write"
        capture.files.pop(rel, None)
        return result
    if before == after:
        return result
    for test in capture.tests:
        if test['status'] == 'passed' and not test['detail'].endswith('之后文件已改变'):
            test['detail'] += ' · 之后文件已改变'
    if prior is None:
        capture.files[rel] = {"before": before, "after": after, "after_hash": _sha(after),
                              "trash_path": data.get("trash_path")}
    else:
        prior["after"] = after
        prior["after_hash"] = _sha(after)
        if data.get("trash_path"):
            prior["trash_path"] = data["trash_path"]
    return result


def _history_dir(session_dir: Path) -> Path:
    return session_dir / "turn-file-history"


def _manifest_path(session_dir: Path, turn_id: str) -> Path:
    return _history_dir(session_dir) / f"{_validate_turn_id(turn_id)}.json"


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".turn-history-", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_manifest(session_dir: Path, turn_id: str, root: Path | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(_manifest_path(session_dir, turn_id).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise TurnFileHistoryError("turn history not found") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise TurnFileHistoryError("turn history is unavailable or corrupt") from exc
    if type(payload) is not dict or payload.get("version") != 1 or type(payload.get("files")) is not dict:
        raise TurnFileHistoryError("turn history is invalid")
    if root is not None and payload.get("root") != str(_safe_root(root)):
        raise TurnFileHistoryError("项目目录已变化，不能使用此前的改动记录")
    return payload


def read_turn(session_dir: Path, turn_id: str, root: Path | None = None) -> dict[str, Any]:
    return _read_manifest(session_dir, turn_id, root)['files']


def list_diff(session_dir: Path, turn_id: str, root: Path | None = None) -> list[dict[str, Any]]:
    return _diff_rows(read_turn(session_dir, turn_id, root))


def _diff_rows(files):
    return [{"path": rel, "status": item["status"],
             "before_hash": _sha(base64.b64decode(item["before"])) if item.get("before") is not None else None,
             "after_hash": item.get("after_hash"), "diff": item.get("diff", "")}
            for rel, item in sorted(files.items())]


def check_undo_target(root: Path, rel: str, item: dict[str, Any]) -> tuple[Path, bytes | None]:
    target = _resolve_file(root, rel)
    current = _bytes(target)
    if _sha(current) != item.get("after_hash"):
        raise TurnFileHistoryError("changed_since_turn")
    before = base64.b64decode(item["before"], validate=True) if item.get("before") is not None else None
    return target, before


def turn_report(session_dir: Path, turn_id: str, root: Path) -> dict[str, Any]:
    """One consistent snapshot. Only expose public rows, never the saved file bodies."""
    manifest = _read_manifest(session_dir, turn_id, root)
    conflicts = dict(manifest.get('conflicts', {}))
    for rel, item in manifest['files'].items():
        try:
            check_undo_target(root, rel, item)
        except (OSError, ValueError):
            conflicts[rel] = 'changed_since_turn'
    return {'files': _diff_rows(manifest['files']), 'tests': manifest.get('tests', []),
            'conflicts': [{'path': path, 'reason': reason} for path, reason in sorted(conflicts.items())]}


_TEST_RUNNER = re.compile(
    r'^(?:pytest|python(?:3|\.exe)?\s+(?:-m\s+(?:pytest|unittest)|(?:[\w./\\-]+[/\\])?test_[\w-]+\.py)'
    r'|node\s+--test|(?:npm|pnpm|yarn)\s+(?:run\s+)?test|cargo\s+test|go\s+test)(?=\s|$)', re.I)


def record_test_result(name: str, args: dict[str, Any], result: Any) -> None:
    """Keep ordered test receipts. Never store command lines, environment or raw output."""
    capture = _ACTIVE.get()
    if capture is None:
        return
    outer = args
    if name == 'run_evolved':
        from tools.builtin.run_evolved import coalesce_tool_arguments
        name = args.get('tool_name')
        args = coalesce_tool_arguments(args)
    if name not in ('structured_test', 'run_project_tests', 'verify_local_web', 'run_command'):
        return
    data = result.data if isinstance(result.data, dict) else {}
    if result.error and isinstance(result.error.details, dict):
        data = result.error.details
    if any(d.get('dry_run') or d.get('skipped') for d in (outer, args, data)):
        return
    code = data.get('exit_code')
    if type(code) is not int:
        code = None
    status = 'unknown'
    detail = '未取得可判定的测试结果'
    if name == 'verify_local_web':
        label = '浏览器检查'
        errors = data.get('page_errors')
        if errors or not result.ok:
            status, detail = 'failed', '页面出现错误或浏览器检查未完成'
        elif isinstance(errors, list):
            status, detail = 'passed', '未报告页面错误，视觉结论请查看回复'
    else:
        label = '项目测试'
        if name == 'run_command':
            command = str(args.get('command') or data.get('command') or '').strip()
            runner = _TEST_RUNNER.match(command)
            if not runner or re.search(r'[\r\n|;&<>`]|\$\(|(?:^|\s)(?:--collect-only|--help|--version|--dry-run|--co)(?:\s|$)', command):
                return
            label = runner[0].replace('\\', '/').split('/')[-1][:80]
        outcome = data.get('status')
        if outcome in ('timeout', 'blocked') or data.get('background') or args.get('background'):
            detail = '未完成或仍在后台运行'
        elif code not in (0, None) or outcome == 'failed' or data.get('failed') or data.get('failures'):
            status, detail = 'failed', '测试进程或用例报告失败'
        elif result.ok and (code == 0 or outcome == 'passed'):
            status, detail = 'passed', '测试进程正常退出' if code == 0 else '测试工具报告通过'
        # Only present numeric runner summaries. Do not copy arbitrary logs to the client.
        tail = str(data.get('stdout_tail') or data.get('stdout') or '')[-4096:]
        counts = re.findall(r'\b(\d{1,8}) (passed|failed|skipped|errors?)\b', tail)
        if counts:
            labels = {'passed': '通过', 'failed': '失败', 'skipped': '跳过', 'error': '错误', 'errors': '错误'}
            totals = {labels[k]: int(n) for n,k in counts}
            detail = ' · '.join(f'{k} {n}' for k,n in totals.items())
            if totals.get('失败') or totals.get('错误'):
                status = 'failed'
            elif status == 'passed' and not totals.get('通过'):
                status = 'unknown'
    duration = data.get('duration_ms') or getattr(result, 'duration_ms', 0)
    capture.tests.append({'name': label, 'status': status, 'exit_code': code, 'detail': detail,
                          'duration_ms': duration if type(duration) is int and duration >= 0 else 0})


def record_visual_review(analyzed: bool) -> None:
    """Model feedback is evidence of inspection, not a blanket UI pass."""
    capture = _ACTIVE.get()
    if capture is not None:
        capture.tests.append({'name': '截图视觉复核', 'status': 'unknown', 'exit_code': None,
                              'duration_ms': 0, 'detail': '已收到模型反馈，请在回复中核对发现的问题' if analyzed
                              else '未完成截图分析，不能确认画面效果'})
