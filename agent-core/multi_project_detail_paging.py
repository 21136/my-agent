"""Read-only, revision-bound pages of one authorized project record source.

This backend building block is not an execution grant. The caller must obtain a
fresh host-issued source receipt for every request, including cursor follow-ups.
"""
from __future__ import annotations

import base64
import json
from threading import Event
from typing import Any

from multi_project_work_record_bindings import _is_issued_authorized_project_record_source
from multi_project_work_records import _read_project_sessions
from session import Session

_PAGE_MAX = 20
_DETAIL_REQUIREMENTS_MAX = 20
_TEXT_MAX = 4096
_DEPENDENCIES_MAX = 64
_CURSOR_MAX = 2048


def _encode(value: dict[str, Any]) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode(value: Any) -> dict[str, Any]:
    if type(value) is not str or not value or len(value) > _CURSOR_MAX:
        raise ValueError("invalid project detail cursor")
    def pairs(rows):
        result = {}
        for key, item in rows:
            if key in result:
                raise ValueError("duplicate cursor field")
            result[key] = item
        return result
    try:
        data = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True),
                          object_pairs_hook=pairs)
    except (ValueError, UnicodeError, TypeError) as exc:
        raise ValueError("invalid project detail cursor") from exc
    if type(data) is not dict:
        raise ValueError("invalid project detail cursor")
    return data


def list_authorized_project_item_page(
    current_session: Session, project_id: str, source: Any, *, cursor: str | None = None,
    page_size: int = 5, cancel_event: Event,
) -> dict[str, Any]:
    """Return bounded, read-only item and requirement details for one source snapshot."""
    if (type(current_session) is not Session or type(project_id) is not str or not project_id.strip()
            or type(page_size) is not int or not 1 <= page_size <= _PAGE_MAX
            or not isinstance(cancel_event, Event) or cancel_event.is_set()
            or not _is_issued_authorized_project_record_source(source)
            or source.conversation_id != current_session.conversation_id
            or source.project_id != project_id or source.store.project_id != project_id):
        raise PermissionError("invalid authorized project detail scope")
    mapping = _read_project_sessions(current_session.paths)
    source_id = source.store.session_id
    if mapping.get(project_id) != source_id:
        raise PermissionError("project source mapping changed")
    source.store.validate_scope()
    snapshot = source.store.snapshot()
    revision = snapshot.get("revision")
    if type(revision) is not int or revision < 0 or type(snapshot.get("items")) is not list:
        raise PermissionError("invalid project source snapshot")
    binding = {"scope": "project_item_page_v1", "conversation_id": current_session.conversation_id,
               "project_id": project_id, "source_session_id": source_id, "revision": revision,
               "page_size": page_size}
    offset = 0
    if cursor is not None:
        decoded = _decode(cursor)
        if set(decoded) != {"binding", "offset"} or decoded["binding"] != binding:
            raise PermissionError("project detail cursor expired or scope changed")
        offset = decoded["offset"]
        if type(offset) is not int or offset <= 0 or offset % page_size:
            raise ValueError("invalid project detail offset")
    items = []
    for item in snapshot["items"]:
        if type(item) is not dict or item.get("scope") != {"kind": "project", "project_id": project_id}:
            continue
        item_id, title, requirements = item.get("item_id"), item.get("title"), item.get("requirements")
        priority = item.get("priority", 3)
        if (type(item_id) is not str or not item_id or len(item_id) > 256 or type(title) is not str
                or len(title.encode("utf-8")) > _TEXT_MAX or type(requirements) is not list
                or len(requirements) > 500 or type(priority) is not int or not 0 <= priority <= 5):
            raise PermissionError("invalid project item")
        projected_requirements = []
        current_results = []
        for req in requirements:
            if type(req) is not dict:
                raise PermissionError("invalid project requirement")
            req_id, text, status = req.get("requirement_id"), req.get("text"), req.get("status", "unknown")
            dependencies = req.get("depends_on", [])
            if (type(req_id) is not str or not req_id or len(req_id) > 256 or type(text) is not str
                    or len(text.encode("utf-8")) > _TEXT_MAX or type(status) is not str or len(status) > 64
                    or type(dependencies) is not list or len(dependencies) > _DEPENDENCIES_MAX
                    or any(type(dep) is not str or not dep or len(dep) > 256 for dep in dependencies)):
                raise PermissionError("invalid project requirement")
            raw_claim = req.get("schedule_claim")
            claim = None if raw_claim is None else {"state": raw_claim.get("state") if type(raw_claim) is dict
                                                     and raw_claim.get("state") in {"claimed", "unknown"} else "unknown"}
            projected_requirements.append({"id": req_id, "text": text, "status": status,
                                           "dependencies": dependencies, "claim": claim})
            current_run_id = req.get("current_run_id")
            runs = [run for run in item.get("runs", []) if type(run) is dict
                    and run.get("requirement_id") == req_id and run.get("run_id") == current_run_id]
            if type(current_run_id) is str and current_run_id and len(runs) == 1:
                run = runs[0]
                result_id, result_status = run.get("result_id"), run.get("status", "unknown")
                summary = run.get("result_summary", "")
                if (type(result_id) is str and result_id and len(result_id) <= 256 and type(result_status) is str
                        and len(result_status) <= 64 and type(summary) is str and len(summary.encode("utf-8")) <= _TEXT_MAX):
                    current_results.append({"requirement_id": req_id, "result_id": result_id,
                                            "status": result_status, "summary": summary})
        status_order = ("blocked", "unknown", "waiting_confirmation", "in_progress", "stopped", "queued", "pending", "completed")
        requirement_statuses = [row["status"] for row in projected_requirements]
        item_status = next((status for status in status_order if status in requirement_statuses), "no_requirements")
        items.append({"item_id": item_id, "title": title, "priority": priority, "status": item_status,
                      "requirement_count": len(requirements), "requirements": projected_requirements[:_DETAIL_REQUIREMENTS_MAX],
                      "omitted_requirement_count": max(0, len(projected_requirements) - _DETAIL_REQUIREMENTS_MAX),
                      "current_results": current_results[:_DETAIL_REQUIREMENTS_MAX]})
    items.sort(key=lambda row: (-row["priority"], row["title"].casefold(), row["item_id"]))
    if cursor is not None and offset >= len(items):
        raise ValueError("project detail offset outside snapshot")
    rows = items[offset:offset + page_size]
    next_offset = offset + len(rows)
    next_cursor = _encode({"binding": binding, "offset": next_offset}) if next_offset < len(items) else None
    source.store.validate_scope()
    if (cancel_event.is_set() or not _is_issued_authorized_project_record_source(source)
            or source.store.snapshot().get("revision") != revision
            or _read_project_sessions(current_session.paths).get(project_id) != source_id):
        raise PermissionError("project detail snapshot changed")
    return {"scope": "project_item_page_v1", "project_id": project_id, "source_session_id": source_id,
            "revision": revision, "items": rows, "offset": offset, "total": len(items),
            "has_more": next_cursor is not None, "next_cursor": next_cursor}
