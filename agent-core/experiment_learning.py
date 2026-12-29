"""Collect bounded, content-free learning signals and run isolated experiments."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import re
import threading
import time
from file_guard import atomic_write_text

_TASKS = set()
_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)
_ID = re.compile(r"prop-\d{8}-\d{3,}")
_CORRECTION = re.compile(
    r"^(?:你又|你还是|你理解错了|我说过|我已经说过|我说的不是|刚才说错了|不是让你|又搞错了|你搞错了|你又弄错了|怎么又)"
)
_MANUAL = re.compile(r"^(?:又要我手动|还得我自己|每次都要我|怎么还要我|我又得手动)")


@dataclass
class TurnObservation:
    calls: Counter = field(default_factory=Counter)
    failed: int = 0
    signals: set = field(default_factory=set)
    proposals: set = field(default_factory=set)

    trace: list = field(default_factory=list)
    experience: list = field(default_factory=list, repr=False)
    started: float = field(default_factory=time.monotonic)
    tokens: int = 0
    state: str = ""

    def tool(self, name, arguments, result):
        if name.startswith("self_evolution"):
            return
        code = str(getattr(getattr(result, "error", None), "code", ""))
        if code in {
            "permission_denied",
            "confirm_rejected",
            "cancelled",
            "path_denied",
            "user_denied", "canceled", "rejected", "path_out_of_bounds", "blocked_host",
        }:
            return
        # Separate from the experiment journal: include the final outcome even on long runs.
        if len(self.experience) >= 256:
            self.experience.pop(0)
        self.experience.append((name, bool(result.ok), 1, code))
        # Hash lives only in this turn; neither arguments nor hashes are saved.
        key = hashlib.sha256(
            json.dumps([name, arguments], sort_keys=True, default=str).encode()
        ).digest()
        self.calls[key] += 1
        if len(self.trace) < 20:
            label = name if re.fullmatch(r"[a-z_]{1,32}", name) else "other"
            self.trace.append([label, bool(result.ok), self.calls[key]])
        if not result.ok:
            self.failed += 1
            if code == "tool_not_found":
                self.signals.add(("tool_loop", "missing_capability"))
        if self.calls[key] >= 3 and not result.ok:
            self.signals.add(("tool_loop", "repeated_operation"))

    def finish(self, text, prior_assistant):
        if prior_assistant and _CORRECTION.match(text.strip()):
            self.signals.add(("dialogue", "user_correction"))
        if prior_assistant and _MANUAL.match(text.strip()):
            self.signals.add(("tool_loop", "manual_intervention"))
        if sum(self.calls.values()) >= 12 and self.failed >= 4:
            self.signals.add(("tool_loop", "inefficient_run"))
        return self.signals


@contextmanager
def _journal_lock(paths):
    # A separate stable chat process can register a proposal during an experiment.
    with _LOCK:
        lock_path = paths.data / "experiment-observations.lock.sqlite"
        if lock_path.is_symlink():
            raise ValueError("unexpected journal lock")
        db = sqlite3.connect(lock_path, timeout=2)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield
        finally:
            db.close()


def _store(paths):
    return paths.data / "experiment-observations.json"


def _read(paths):
    path = _store(paths)
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > 2000000:
        raise ValueError("invalid experiment journal")
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, dict):
        raise ValueError("invalid experiment journal")
    return rows


def _save(paths, rows):
    while len(rows) > 256:
        victim = next(
            (
                k
                for k, v in rows.items()
                if v.get("status") not in ("pending", "running")
            ),
            None,
        )
        if victim is None:
            victim = next(
                k for k, v in reversed(rows.items()) if v.get("status") != "running"
            )
        del rows[victim]
    atomic_write_text(
        _store(paths),
        json.dumps(rows, ensure_ascii=False),
        agent_root=paths.agent_root,
    )


def collect(paths, session_id, observation, text, prior_assistant):
    from self_evolution_support.self_evolution_incident_proposals import record_failure

    proposals = set(observation.proposals)
    for tool, code in sorted(observation.finish(text, prior_assistant)):
        for result in record_failure(paths, tool, code, session_id):
            if result.status in {"created", "duplicate"} and result.proposal_id:
                proposals.add(result.proposal_id)
    evidence = {
        "tools": observation.trace,
        "state": observation.state,
        "elapsed_ms": int((time.monotonic() - observation.started) * 1000),
        "tokens": observation.tokens,
        "failures": observation.failed,
    }
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    fingerprint = hashlib.sha256(
        json.dumps([observation.trace, observation.state]).encode()
    ).hexdigest()[:20]
    trace_id = f"trace-{today}-{fingerprint}"
    if not proposals:
        if any(tool == 'feedback' for tool, _ in observation.signals):
            return []  # The original trace has already been collected.
        if not observation.state or not (
            observation.trace or observation.state == "failed"
        ):
            return []
        proposals.add(trace_id)
    added = []
    with _journal_lock(paths):
        rows = _read(paths)
        for pid in sorted(proposals):
            if pid in rows:
                row = rows[pid]
                row["count"] = row.get("count", 1) + 1
                if (
                    row["status"] in ("no_change", "failed", "unavailable", "blocked")
                    and row.get("day") != today
                ):
                    row.update(status="pending", day=today, evidence=evidence)
                continue
            if not _ID.fullmatch(pid) and pid != trace_id:
                continue
            rows[pid] = {
                "status": "pending",
                "count": 1,
                "day": today,
                "evidence": evidence,
                "at": datetime.now(timezone.utc).isoformat(),
            }
            if pid != trace_id:
                added.append(pid)
        _save(paths, rows)
    return added


def _claim(paths, session_id):
    from self_evolution_support.self_evolution_incident_proposals import experiment_request

    with _journal_lock(paths):
        rows = _read(paths)
        from experiment_history import History

        history = History(paths)

        def rank(item):
            pid, row = item
            impact = 4 if row.get("evidence", {}).get("state") == "failed" else 0
            return (
                impact
                + min(row.get("count", 1), 20)
                + history.priority(
                    pid.split("-")[-1] if pid.startswith("trace-") else pid
                )
            )

        ready = [(k, v) for k, v in rows.items() if v.get("status") == "pending"]
        for pid, row in sorted(ready, key=rank, reverse=True):
            trace = re.fullmatch(r"trace-\d{8}-[a-f0-9]{20}", pid)
            if not trace and not _ID.fullmatch(pid):
                continue
            try:
                goal = (
                    "复盘该轮执行轨迹，寻找可从授权源码证实的问题。"
                    if trace
                    else experiment_request(paths, "实验区处理提案 " + pid)
                )
            except (OSError, ValueError):
                row["status"] = "withdrawn"
                _save(paths, rows)
                continue
            if not goal:
                continue
            row.update(
                status="running",
                session=hashlib.sha256(session_id.encode()).hexdigest()[:16],
            )
            _save(paths, rows)
            return pid, goal, row.get("evidence", {})
    return None


def _settle(paths, pid, status, commit=None, comparison=None):
    with _journal_lock(paths):
        rows = _read(paths)
        row = rows[pid]
        row.update(status=status, finished=datetime.now(timezone.utc).isoformat())
        if commit and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
            row["commit"] = commit
        if isinstance(comparison, dict):
            row["comparison"] = {
                k: v
                for k, v in comparison.items()
                if isinstance(k, str)
                and re.fullmatch("[a-z_]{1,40}", k)
                and type(v) is int
            }
            for key in ("regressions", "improvements"):
                if isinstance(comparison.get(key), list):
                    row["comparison"][key] = len(comparison[key])
        _save(paths, rows)


def start_one(handler, bridge, session):
    """One experiment per idle boundary. Never request or invoke promotion."""
    control = getattr(handler, "stop_control", None)
    if control and (control.stopping or control.paused()):
        return
    paths = handler.paths
    if (
        getattr(handler, "_auto_stable_launcher", False)
        and paths.agent_root.parent.name == ".worktrees"
    ):
        from paths import AgentPaths

        paths = AgentPaths.from_root(paths.agent_root.parent.parent)
    if not _store(paths).is_file() or not getattr(bridge, "background_tasks", None):
        return
    if (
        handler.self_evolution_auto_policy is None
        and handler.self_evolution_auto is None
    ):
        return
    sid = session.conversation_id
    pending = getattr(handler, "_auto_pending", None)
    if pending is not None and pending.get(sid):
        return
    handle = bridge.background_tasks.try_start("experiment", sid, "automatic")
    if not handle:
        return

    async def work():
        outcome = "failed"
        pid = None
        try:
            rows = await asyncio.to_thread(_read, paths)
            if not any(row.get("status") == "pending" for row in rows.values()):
                outcome = "succeeded"
                return
            if handle.cancel_event.is_set() or (control and control.paused()):
                outcome = "cancelled"
                return
            auto = handler._new_self_evolution_auto(
                bridge, session_id=sid, background=handle
            )
            if not callable(getattr(auto, "run_experiment", None)):
                return
            job = await asyncio.to_thread(_claim, paths, sid)
            if not job:
                outcome = "succeeded"
                return
            pid, goal, evidence = job

            def cancelled():
                return (
                    handle.cancel_event.is_set()
                    or (control is not None and control.paused())
                    or session.conversation_id != sid
                )

            if cancelled():
                _settle(paths, pid, "cancelled")
                outcome = "cancelled"
                return
            bridge.emit(
                {
                    "type": "turn.notice",
                    "level": "info",
                    "text": f"正在隔离实验区复现提案 {pid}，不会自动合入稳定区。",
                }
            )
            options = {}
            from self_evolution_auto import AutoEvolution

            if isinstance(auto, AutoEvolution):
                from experiment_review import Review

                key = pid.split("-")[-1] if pid.startswith("trace-") else pid
                options["review"] = Review(paths, key, evidence)
            worker = asyncio.create_task(
                asyncio.to_thread(
                    auto.run_experiment, goal, cancelled=cancelled, **options
                )
            )
            try:
                result = await asyncio.shield(worker)
            except asyncio.CancelledError:
                handle.cancel()
                result = await worker
            status = result.status
            if status not in {
                "published",
                "cancelled",
                "blocked",
                "failed",
                "no_change",
                "unavailable",
                "busy",
            }:
                status = "failed"
            if status == "published" and not re.fullmatch(
                r"[a-f0-9]{40}|[a-f0-9]{64}", result.commit or ""
            ):
                status = "failed"
            _settle(
                paths,
                pid,
                "pending" if status == "busy" else status,
                result.commit,
                getattr(result, "comparison", None),
            )
            outcome = (
                "cancelled"
                if status == "cancelled"
                else ("succeeded" if status in {"published", "no_change"} else "failed")
            )
            if not cancelled():
                message = {
                    "published": "候选已通过对比验证，请审阅后决定是否采用。",
                    "no_change": "没有可验证的改进，保留原版本。",
                    "busy": "实验区忙，提案保留待处理。",
                    "unavailable": "隔离验证环境不可用，未提交。",
                }.get(status, "未通过改进验证，未合入稳定区。")
                if options and options["review"].diagnosis:
                    message += (
                        " 复盘意见（模型推测）" + options["review"].diagnosis[:180]
                    )
                bridge.emit(
                    {
                        "type": "turn.notice",
                        "level": "info" if outcome == "succeeded" else "warn",
                        "text": f"实验 {pid}：{message} {result.commit or ''}",
                    }
                )
        except asyncio.CancelledError:
            handle.cancel()
            outcome = "interrupted"
            raise
        except Exception:
            if pid:
                _settle(paths, pid, "interrupted")
            _LOG.warning("experiment unavailable or interrupted")
        finally:
            handle.finish(outcome)

    task = asyncio.create_task(work())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
