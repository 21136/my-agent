"""Durable execution receipts. Never store command text, argument values or file contents."""

import hashlib
import json
from pathlib import Path
from file_guard import atomic_write_text
from paths import PathError
from tools.schema import tool_fail, tool_ok
from tools.builtin.run_evolved import coalesce_tool_arguments

FILES = {"write_text", "append_text", "patch_file"}
EFFECTS = FILES | {
    "run_command",
    "run_project_workers",
    "generate_image",
    "generate_video",
    "write_evolve",
    "delete_file",
    "move_file",
    "copy_file",
    "send_message",
}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def probe(paths, name, scope):
    if (
        not isinstance(name, str)
        or not name.startswith("workspace/")
        or len(name) > 512
    ):
        return None
    if scope.startswith("workspace/") and not name.startswith(scope + "/"):
        return None
    if any(p in ("", ".", "..") or ":" in p or "\\" in p for p in name.split("/")):
        return None
    try:
        path = paths.resolve_under_agent(name, must_exist=True)
        if (
            path != paths.agent_root / name
            or not path.is_file()
            or path.stat().st_size > 16 * 1024 * 1024
        ):
            return None
        with path.open("rb") as f:
            data = f.read(16 * 1024 * 1024 + 1)
        if len(data) <= 16 * 1024 * 1024:
            return digest(data)
    except (OSError, PathError, ValueError):
        pass
    return None


class Checkpoint:
    def __init__(self, runtime, paths, *, recover=False):
        state = runtime.state
        self.paths = paths
        self.scope = state.workspace_scope
        self.path = Path(runtime.session_dir) / (
            "steps-" + digest(state.goal_id.encode()) + ".json"
        )
        self.run = state.last_run_id
        self.recover = recover
        self.rows = []
        if self.path.is_symlink():
            raise ValueError("无效的进度文件")
        if self.path.exists():
            if self.path.stat().st_size > 4_000_000:
                raise ValueError("进度文件过大")
            obj = json.loads(self.path.read_text(encoding="utf-8"))
            if (
                not isinstance(obj, dict)
                or obj.get("scope") != self.scope
                or not isinstance(obj.get("steps"), list)
            ):
                raise ValueError("工作区或进度记录不匹配")
            self.rows = obj["steps"]
            if any(
                not isinstance(row, dict)
                or row.get("status") not in {"pending", "done", "failed", "uncertain"}
                or not all(type(row.get(k)) is str for k in ("key", "tool", "run"))
                for row in self.rows
            ):
                raise ValueError("无效的步骤记录")
        self.initial = len(self.rows)
        self.retry_start = None
        self.repairing = False
        self.request = state.goal_text
        self.excerpts = {}
        self.review = None
        self.verification = ""

    def save(self):
        data = json.dumps({"scope": self.scope, "steps": self.rows}, ensure_ascii=False)
        if len(data.encode()) > 3_900_000:
            raise ValueError("进度文件达到上限")
        atomic_write_text(self.path, data)

    def summary(self):
        return [
            {
                "step": i,
                "tool": row["tool"],
                "status": row["status"],
                "file": row.get("file"),
            }
            for i, row in list(enumerate(self.rows, 1))[-8:]
        ]

    def issues(self):
        latest = {}
        issues = []
        for i, row in enumerate(self.rows, 1):
            if row["status"] in {"pending", "uncertain"}:
                issues.append(f"步骤 {i} {row['tool']} 的执行结果不明，禁止自动重放")
            if row["status"] == "done" and row.get("file"):
                latest[row["file"]] = row
        for name, row in latest.items():
            if (
                not row.get("hash")
                or probe(self.paths, name, self.scope) != row["hash"]
            ):
                issues.append(f"{name} 已改变或无法核实")
        return issues

    def execute(self, tool, args, dispatch):
        evolved = tool == "run_evolved"
        name = args.get("tool_name") if evolved else tool
        inner = coalesce_tool_arguments(args) if evolved else args
        if (
            not isinstance(name, str)
            or (name not in EFFECTS and not evolved)
            or inner.get("dry_run") is True
            or name in {"read_file", "list_dir", "grep", "structured_test"}
        ):
            return dispatch()
        key = digest(
            json.dumps([name, inner], sort_keys=True, ensure_ascii=False).encode()
        )
        if any(row["status"] in {"pending", "uncertain"} for row in self.rows):
            return tool_fail(
                tool,
                "checkpoint_conflict",
                "有未核实的历史副作用，未执行新的写入或外部操作。",
            )
        if self.recover or self.repairing:
            for row in reversed(self.rows):
                if row["key"] != key or row["status"] == "failed":
                    continue
                if (
                    row["status"] == "done"
                    and row.get("file")
                    and row.get("hash")
                    and probe(self.paths, row["file"], self.scope) == row["hash"]
                ):
                    return tool_ok(
                        tool,
                        {
                            "skipped": True,
                            "path": row["file"],
                            "reason": "checkpoint_verified",
                        },
                    )
                return tool_fail(
                    tool,
                    "checkpoint_conflict",
                    "历史步骤已执行或结果不明，禁止自动重复。请先核对现状。",
                )
        row = {"run": self.run, "tool": name[:80], "key": key, "status": "pending"}
        self.rows.append(row)
        self.save()
        result = dispatch()
        data = result.data if type(result.data) is dict else {}
        row["status"] = (
            "done" if result.ok and data.get("ok") is not False else "failed"
        )
        details = getattr(result.error, "details", None)
        if (
            (
                isinstance(details, dict)
                and (
                    details.get("write_state") == "unknown"
                    or details.get("side_effects") == "unknown"
                )
            )
            or getattr(result.error, "code", None)
            in {
                "verification_failed",
                "timeout",
                "cancelled",
                "outcome_unknown",
            }
            or data.get("status") in {"outcome_unknown", "timeout"}
        ):
            row["status"] = "uncertain"
        if data.get("skipped") or data.get("dry_run"):
            row["status"] = "failed"
        if name in FILES and row["status"] == "done":
            path = data.get("written") or data.get("path") or inner.get("path")
            if (
                isinstance(path, str)
                and path.startswith("workspace/")
                and len(path) <= 512
            ):
                self.excerpts.pop(path, None)
                row["file"] = path
                row["hash"] = probe(self.paths, path, self.scope)
                if name == "write_text" and isinstance(inner.get("content"), str):
                    expected = (
                        inner["content"]
                        .replace("\r\n", "\n")
                        .replace("\r", "\n")
                        .encode()
                    )
                    self.excerpts.pop(path, None)
                    if row["hash"] == digest(expected) and len(self.excerpts) < 12:
                        self.excerpts[path] = inner["content"][:1200]
                    if row["hash"] != digest(expected):
                        row["hash"] = None
        self.save()
        return result


def recovery_request(runtime, session, resume):
    from goal_runtime import resolve_workspace_scope, resolve_acceptance_from_session

    state = runtime.state if runtime else None
    if not state:
        return None, "当前没有可恢复的动手目标。"
    if state.reply_only:
        return None, '上一轮仅回复了消息，没有待恢复的任务。'
    if state.pause_reason == "abandoned":
        return None, "目标已放弃，不可恢复；历史与未验收回执仍保留。"
    if state.workspace_scope and state.workspace_scope != resolve_workspace_scope(
        session
    ):
        return None, "当前工作区与断点不一致，请切回原工作区。"
    try:
        journal = Checkpoint(runtime, session.paths, recover=True)
        issues = journal.issues()
    except (ValueError, OSError, TypeError):
        return None, "无法核实进度记录，未执行任何步骤。"
    labels = {
        "done": "已执行",
        "pending": "结果待核对",
        "uncertain": "结果不明",
        "failed": "失败或跳过",
    }
    summary = "\n".join(
        f"{row['step']}. {row['tool']} · {labels[row['status']]} {row.get('file') or ''}"
        for row in journal.summary()
    )
    if not resume:
        status = {"active": "待验收或继续", "paused": "已暂停", "stopped": "已停止",
                  "idle": "未启动", "done": "已完成", "failed": "执行失败"}.get(state.status, "状态待核对")
        hint = state.next_step
        if state.status == 'active' and hint in {'开始执行', '执行中'}:
            hint = '多工作区结果仍待逐项验收。' if state.multi_project_unverified else '当前没有正在运行的步骤。'
        return (
            None,
            f"目标：{state.goal_text}\n当前状态：{status}\n{summary}\n"
            + ("\n".join(issues[:5]) or hint),
        )
    if state.multi_project_unverified:
        return None, "存在未验收的工作区任务，需逐项核实后再继续。"
    if state.status not in ("active", "paused", "stopped", "idle") or (
        state.status == "paused"
        and state.pause_reason
        not in {"budget_exhausted", "budget_extended", "process_restart", "user_pause"}
    ):
        return None, "目标已经结束或处于保护性暂停，未恢复。"
    if (
        state.acceptance_command,
        state.expected_exit_code,
    ) != resolve_acceptance_from_session(session):
        return None, "验收配置已改变，不能沿用旧目标。"
    if issues:
        return None, "断点核对未通过，未重复执行。\n" + "\n".join(issues[:5])
    return state, ""
