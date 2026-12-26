"""Per-session offline experiments for reversible context reduction policies.

This module never calls a model, mutates a Session, or persists message/summary
text. It records only bounded aggregate metrics and cryptographic fingerprints in
the owning session directory.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import stat
from pathlib import Path
from typing import Any

BASELINE = "baseline"
EVIDENCE = "evidence"
POLICIES = (BASELINE, EVIDENCE)
DEFAULT_CHAR_BUDGET = 4000
MIN_EVIDENCE_SAMPLES = 8
MIN_COVERAGE_GAIN = 0.10
_MAX_HISTORY = 64
_STATE_NAME = "context_evolution.json"
_LOCK_NAME = ".context_evolution.lock"
_TOKEN_RE = re.compile(r"[\w./:-]{2,}", re.UNICODE)
_PATH_RE = re.compile(r"(?:workspace/|(?:agent-core|desktop|docs|protocol|scripts)/)[\w./-]+", re.I)
_ERROR_RE = re.compile(r"error|exception|traceback|failed|failure|denied|timeout|fatal|错误|异常|失败|拒绝|超时", re.I)
_COMMAND_RE = re.compile(r"(?:^|\b)(?:python(?:\d+(?:\.\d+)?)?|pytest|node|npm|git|pnpm|yarn|cargo|go|powershell|pwsh)\s+[^\r\n]{2,160}", re.I)


def _session_dir(session: Any) -> Path:
    raw = getattr(session, "session_dir", None)
    if not isinstance(raw, (str, Path)):
        raise ValueError("session has no local session_dir")
    lexical = Path(raw).expanduser().absolute()
    info = lexical.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("session_dir must be a real directory")
    paths = getattr(session, "paths", None)
    data_root = getattr(paths, "data", None)
    agent_root = getattr(paths, "agent_root", None)
    if not isinstance(data_root, (str, Path)) or not isinstance(agent_root, (str, Path)):
        raise ValueError("session has no local agent data root")
    expected_data = Path(agent_root).resolve(strict=True) / "data"
    resolved_data = Path(data_root).resolve(strict=True)
    if resolved_data != expected_data:
        raise ValueError("session data root must be the agent's local data directory")
    sessions_root = expected_data / "sessions"
    root_info = sessions_root.lstat()
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise ValueError("sessions root must be a real directory")
    resolved = lexical.resolve(strict=True)
    try:
        resolved.relative_to(sessions_root.resolve(strict=True))
    except ValueError as exc:
        raise ValueError("session_dir is outside this agent's sessions root") from exc
    return resolved


def _state_path(directory: Path) -> Path:
    path = directory / _STATE_NAME
    info = path.lstat() if path.exists() or path.is_symlink() else None
    if info is not None and (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)):
        raise ValueError("context evolution state is not a regular file")
    return path


def _lock(directory: Path) -> int:
    path = directory / _LOCK_NAME
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    os.write(fd, str(os.getpid()).encode("ascii"))
    return fd


def _unlock(directory: Path, fd: int) -> None:
    held = os.fstat(fd)
    os.close(fd)
    path = directory / _LOCK_NAME
    try:
        current = path.lstat()
        if stat.S_ISREG(current.st_mode) and (current.st_dev, current.st_ino) == (held.st_dev, held.st_ino):
            path.unlink()
    except FileNotFoundError:
        pass


def _empty_state() -> dict[str, Any]:
    return {"version": 1, "evaluations": 0, "history": [], "aggregate": {p: {"hits": 0, "total": 0} for p in POLICIES}}


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_state()
    raw = path.read_text(encoding="utf-8")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("history"), list):
        raise ValueError("invalid context evolution state")
    return value


def _atomic_save(path: Path, state: dict[str, Any]) -> None:
    text = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=".context-evolution-", suffix=".tmp", dir=path.parent)
    temp_path = Path(temporary)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise ValueError("context evolution target became a symbolic link")
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def _tool_texts(messages: list[dict[str, Any]]) -> list[str]:
    return [message["content"] for message in messages
            if isinstance(message, dict) and message.get("role") == "tool"
            and isinstance(message.get("content"), str) and message["content"]]


def _user_text(messages: list[dict[str, Any]]) -> str:
    return "\n".join(message["content"] for message in messages
                     if isinstance(message, dict) and message.get("role") == "user"
                     and isinstance(message.get("content"), str))


def _evidence_terms(body: str) -> list[tuple[str, int]]:
    weighted: dict[str, int] = {}
    for value in _PATH_RE.findall(body):
        weighted[value.casefold()] = max(weighted.get(value.casefold(), 0), 4)
    for value in _COMMAND_RE.findall(body):
        command = " ".join(value.split())[:160].casefold()
        weighted[command] = max(weighted.get(command, 0), 3)
    for line in body.splitlines():
        if _ERROR_RE.search(line):
            phrase = " ".join(line.split())[:180].casefold()
            if len(phrase) >= 8:
                weighted[phrase] = max(weighted.get(phrase, 0), 4)
    for token in _TOKEN_RE.findall(body):
        folded = token.casefold()
        if len(folded) >= 4 and not folded.isdigit():
            weighted.setdefault(folded, 1)
    return list(weighted.items())[:500]


def _baseline_clip(text: str, budget: int) -> str:
    # Compare against the exact production baseline; import lazily to avoid a
    # module cycle when this evaluator is loaded from the context pipeline.
    from context import _truncate_tool_output_semantically

    return _truncate_tool_output_semantically(text, budget)


def _evidence_clip(text: str, budget: int, terms: list[tuple[str, int]]) -> str:
    if len(text) <= budget:
        return text
    if budget <= 1:
        return text[:max(0, budget)]
    lines = text.splitlines(keepends=True)
    if not lines:
        return text[:budget]
    scored: list[tuple[int, int, int]] = []
    offset = 0
    lowered = text.casefold()
    present = [(term, weight) for term, weight in terms if term in lowered]
    for index, line in enumerate(lines):
        low = line.casefold()
        score = sum(weight for term, weight in present if term in low)
        if _ERROR_RE.search(line):
            score += 4
        if _PATH_RE.search(line):
            score += 3
        if _COMMAND_RE.search(line):
            score += 2
        scored.append((score, offset, offset + len(line)))
        offset += len(line)
    chosen: list[tuple[int, int]] = []
    used = 0
    # Include evidence-bearing lines in occurrence order, trimming a single
    # unusually long line rather than displacing all later evidence.
    for score, start, end in sorted(scored, key=lambda row: (-row[0], row[1])):
        if score <= 0 or used >= budget:
            continue
        take = min(end - start, budget - used)
        if take:
            chosen.append((start, start + take))
            used += take
    if used < budget:
        for start, end in ((0, len(lines[0])), (max(0, len(text) - len(lines[-1])), len(text))):
            if used >= budget:
                break
            take = min(end - start, budget - used)
            if take:
                chosen.append((start, start + take))
                used += take
    merged: list[tuple[int, int]] = []
    for start, end in sorted(chosen):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    output: list[str] = []
    for start, end in merged:
        if output:
            output.append("\n…[offline evidence selection]…\n")
        output.append(text[start:end])
    selected = "".join(output)
    if len(selected) > budget:
        selected = selected[:budget]
    return selected


def _coverage(clipped: str, terms: list[tuple[str, int]]) -> tuple[int, int]:
    if not terms:
        return 0, 0
    folded = clipped.casefold()
    present = [(term, weight) for term, weight in terms if term in folded]
    return sum(weight for _, weight in present), sum(weight for _, weight in terms)


def _policy_metrics(texts: list[str], selection_terms: list[tuple[str, int]],
                   digest_terms: list[tuple[str, int]]) -> dict[str, Any]:
    budget = DEFAULT_CHAR_BUDGET
    clips = {
        BASELINE: [_baseline_clip(text, budget) for text in texts],
        EVIDENCE: [_evidence_clip(text, budget, selection_terms) for text in texts],
    }
    metrics: dict[str, Any] = {}
    for policy, selected in clips.items():
        hits = total = 0
        for clip in selected:
            one_hits, one_total = _coverage(clip, digest_terms)
            hits += one_hits
            total += one_total
        metrics[policy] = {
            "tool_outputs": len(texts),
            "chars_budget": budget,
            "chars_used": sum(len(clip) for clip in selected),
            "evidence_hits": hits,
            "evidence_total": total,
            "coverage": round(hits / total, 6) if total else 0.0,
        }
    return metrics


def _selection(state: dict[str, Any]) -> tuple[str, str]:
    history = state.get("history", [])
    recent = history[-32:] if isinstance(history, list) else []
    samples = sum(1 for row in recent if isinstance(row, dict) and int(row.get("tool_outputs", 0)) > 0)
    baseline_hits = sum(int(row.get("baseline_hits", 0)) for row in recent if isinstance(row, dict))
    evidence_hits = sum(int(row.get("evidence_hits", 0)) for row in recent if isinstance(row, dict))
    total = sum(int(row.get("evidence_total", 0)) for row in recent if isinstance(row, dict))
    if samples < MIN_EVIDENCE_SAMPLES or total <= 0:
        return BASELINE, "insufficient_evidence"
    latest = next((row for row in reversed(recent) if isinstance(row, dict)), {})
    if latest.get("mechanical") or int(latest.get("evidence_total", 0)) <= 0:
        return BASELINE, "latest_evaluation_not_applicable"
    if int(latest.get("evidence_hits", 0)) < int(latest.get("baseline_hits", 0)):
        return BASELINE, "recent_degradation"
    baseline = baseline_hits / total
    evidence = evidence_hits / total
    if evidence < baseline or evidence - baseline < MIN_COVERAGE_GAIN:
        return BASELINE, "evidence_not_better"
    return EVIDENCE, "evidence_gain_verified"


def apply_policy(session: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the reversible session policy before the normal tool trimmer.

    Baseline is a strict no-op: the existing production trimmer receives the
    original messages unchanged. Evidence mode uses the same user-derived
    selection terms and character budget as the offline evaluator.
    """
    if choose_policy(session) != EVIDENCE:
        return messages
    selection_terms = _evidence_terms(_user_text(messages))
    changed: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or message.get("role") != "tool" or len(content) <= DEFAULT_CHAR_BUDGET:
            changed.append(message)
            continue
        changed.append({**message, "content": _evidence_clip(content, DEFAULT_CHAR_BUDGET, selection_terms)})
    return changed


def evaluate(session: Any, messages: list[dict[str, Any]], body: str, *, mechanical: bool = False) -> dict[str, Any]:
    """Offline paired comparison; persist only numeric metrics and SHA-256 digests."""
    if not isinstance(messages, list) or not isinstance(body, str):
        return {"ok": False, "error": "messages must be a list and body must be text", "policy": BASELINE}
    try:
        directory = _session_dir(session)
        path = _state_path(directory)
        lock_fd = _lock(directory)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "policy": BASELINE}
    try:
        state = _load(path)
        texts = _tool_texts(messages)
        # Selection hints are derived only from user messages, never from the
        # digest being evaluated. The digest supplies scoring targets separately.
        selection_terms = _evidence_terms(_user_text(messages))
        digest_terms = _evidence_terms(body)
        metrics = _policy_metrics(texts, selection_terms, digest_terms)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        message_hash = hashlib.sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        baseline = metrics[BASELINE]
        evidence = metrics[EVIDENCE]
        row = {
            "digest_sha256": digest,
            "messages_sha256": message_hash,
            "mechanical": bool(mechanical),
            "tool_outputs": len(texts),
            "evidence_total": baseline["evidence_total"],
            "baseline_hits": baseline["evidence_hits"],
            "evidence_hits": evidence["evidence_hits"],
            "baseline_chars_used": baseline["chars_used"],
            "evidence_chars_used": evidence["chars_used"],
        }
        history = state.get("history")
        if not isinstance(history, list):
            raise ValueError("invalid context evolution history")
        history.append(row)
        state["history"] = history[-_MAX_HISTORY:]
        state["evaluations"] = int(state.get("evaluations", 0)) + 1
        state["aggregate"] = {
            policy: {
                "hits": sum(int(item.get("evidence_hits" if policy == EVIDENCE else "baseline_hits", 0)) for item in state["history"]),
                "total": sum(int(item.get("evidence_total", 0)) for item in state["history"]),
            } for policy in POLICIES
        }
        policy, reason = _selection(state)
        state["selected_policy"] = policy
        state["selection_reason"] = reason
        _atomic_save(path, state)
        return {"ok": True, "metrics": metrics, "selected_policy": policy, "selection_reason": reason, "persisted": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "policy": BASELINE, "persisted": False}
    finally:
        _unlock(directory, lock_fd)


def choose_policy(session: Any) -> str:
    """Read the session-local reversible policy; all uncertainty falls back."""
    try:
        directory = _session_dir(session)
        path = _state_path(directory)
        state = _load(path)
        policy, _reason = _selection(state)
        stored = state.get("selected_policy")
        return EVIDENCE if policy == EVIDENCE and stored == EVIDENCE else BASELINE
    except Exception:
        return BASELINE
