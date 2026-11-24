"""Bounded host evidence for a targeted preview test, persisted with its reply."""
from __future__ import annotations

import hashlib
import json
import re
from uuid import uuid4

from llm_client import HOST_INTERNAL_METADATA_KEY

EVIDENCE_KEY = "preview_test"
_LIMIT = 8
_STATUS = {"passed": "定向回归通过。", "failed": "定向回归失败。",
           "blocked": "未运行完整的定向回归。", "cancelled": "测试已取消。"}
_PATH = re.compile(r"(?:agent-core|desktop)/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+")
_CASE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*(?:::[A-Za-z_][A-Za-z0-9_.]*)*")
_ID = re.compile(r"[a-f0-9]{32}")
_DIGEST = re.compile(r"[a-f0-9]{64}")


def preview_revision(changes: dict) -> str:
    paths = {path: [hashlib.sha256(data).hexdigest() if data is not None else None for data in pair]
             for path, pair in changes.items()}
    return hashlib.sha256(json.dumps(paths, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _items(values, pattern, limit, *, paths=False) -> list[str]:
    if not isinstance(values, (tuple, list)):
        return []
    return list(dict.fromkeys(value for value in values[:48] if type(value) is str and len(value) <= 180
                              and pattern.fullmatch(value) and (not paths or not {".", ".."}.intersection(value.split("/")))))[:limit]


def _count(value) -> int | None:
    return value if type(value) is int and 0 <= value <= 1_000_000 else None


def _text(value, limit) -> str:
    return " ".join(value.split())[:limit] if type(value) is str else ""


def _details(result: dict) -> dict:
    status = result["status"]
    return {"status": status, "detail": _text(result.get("detail"), 340),
            "passed_count": _count(result.get("passed_count")), "failed_count": _count(result.get("failed_count")),
            "tests": _items(result.get("tests"), _PATH, 12, paths=True),
            "failed_cases": _items(result.get("failed_cases"), _CASE, _LIMIT) if status == "failed" else [],
            "unmatched_paths": _items(result.get("unmatched_paths"), _PATH, 12, paths=True)}


def make_evidence(receipt, result) -> dict | None:
    if not isinstance(result, dict) or type(result.get("status")) is not str or result["status"] not in _STATUS:
        return None
    return {"id": uuid4().hex, "receipt_id": receipt.receipt_id, "session_id": receipt.session_id,
            "title": _text(receipt.title, 120), "revision": preview_revision(receipt.changes), **_details(result)}


def recent_evidence(messages: list[dict], sid: str) -> tuple[dict, ...]:
    """Read only host metadata from the exact conversation; never parse chat prose."""
    results, seen = [], set()
    for message in reversed(messages[-256:]):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        metadata = message.get(HOST_INTERNAL_METADATA_KEY)
        result = metadata.get(EVIDENCE_KEY) if isinstance(metadata, dict) else None
        if not isinstance(result, dict) or result.get("session_id") != sid:
            continue
        ident, revision, source, status = (result.get(key) for key in ("id", "revision", "receipt_id", "status"))
        if (type(ident) is not str or not _ID.fullmatch(ident) or ident in seen
                or type(revision) is not str or not _DIGEST.fullmatch(revision)
                or type(source) is not str or not source or len(source) > 160
                or type(status) is not str or status not in _STATUS):
            continue
        results.append({"id": ident, "receipt_id": source, "session_id": sid,
                        "title": _text(result.get("title"), 120), "revision": revision, **_details(result)})
        seen.add(ident)
        if len(results) == _LIMIT:
            break
    return tuple(results)


def format_evidence(result: dict, *, history=False, stale=False) -> str:
    status = result["status"]
    lines = ["已保存的定向回归结果：" + _STATUS[status] if history else _STATUS[status]]
    passed, failed = result["passed_count"], result["failed_count"]
    if status in {"passed", "failed"} and (passed is not None or failed is not None):
        counts = ([f"{passed} 项通过"] if passed is not None else []) + ([f"{failed} 项失败"] if failed is not None else [])
        lines.append("、".join(counts) + "。")
    elif result["detail"]:
        lines.append(result["detail"])
    for key, label in (("tests", "测试范围" if status in {"passed", "failed"} else "已选测试"),
                       ("failed_cases", "失败用例（最多显示 8 项）"), ("unmatched_paths", "没有匹配到回归测试")):
        if result[key]:
            lines.append(label + "：" + "、".join(f"`{item}`" for item in result[key]) + "。")
    if status == "failed" and not result["failed_cases"]:
        lines.append("测试器没有留下可安全展示的失败用例名称。")
    if history:
        if stale:
            lines.append("这是当时的历史结果，不代表当前预览。")
        lines.append("没有重新运行测试；当时的测试未写入两区源码、未提交、未合入。")
    else:
        lines.append("本次测试没有写入两区源码，未提交、未合入。")
    return "\n".join(lines)
