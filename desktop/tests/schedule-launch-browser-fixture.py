"""Local synthetic WS endpoint for schedule-launch browser E2E; never creates an Agent or worker.

Selected-project reads follow the agent-core handshake: a query without `project_ids`
returns the current-Session envelope, and a query with `project_ids` is authorized via
`confirm.request` before the bounded selected-project overview is returned.
"""
import asyncio
import hashlib
import json
import uuid
from websockets.asyncio.server import serve

SESSION = "schedule-launch-browser-session"
PROJECT = "synthetic-project"
SOURCE_SESSION = "synthetic-source-session"
SOURCE_REVISION = 3
TASK = "Synthetic queued requirement; must not execute"
OVERVIEW_LIMITATIONS = [
    "cross_session_result_read_receipts_not_projected",
    "bounded_project_items_and_requirements",
]
PREVIEW_LIMITATIONS = [
    "只读预览；不会启动任务或修改事项状态",
    "仅基于已授权且有界的项目概况",
    "候选不代表运行授权或满足启动门槛；实际启动仍须通过当前运行与需求文本校验",
]


def _fingerprint(groups):
    payload = {
        "current_session_id": SESSION,
        "sources": [{"project_id": PROJECT, "session_id": SOURCE_SESSION,
                     "revision": SOURCE_REVISION}],
        "groups": groups,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _page(visible_groups, visible_items, *, page_size=None):
    return {
        "page_size": page_size if page_size is not None else (visible_groups or 1),
        "offset": 0,
        "total_groups": visible_groups,
        "total_visible_groups": visible_groups,
        "total_visible_items": visible_items,
        "total_collapsed_groups": 0,
        "total_collapsed_items": 0,
        "has_more": False,
        "next_cursor": None,
    }


def _local_overview(request_id):
    """Current-Session envelope; keep `unknown` so the topbar entry stays mounted."""
    return {
        "type": "work-records.overview.result", "session_id": SESSION, "request_id": request_id,
        "state": "no_records", "groups": [], "detail_page": None,
        "unread_important_results": [], "unread_important_results_total": 0,
        "unread_important_results_truncated": False, "unread_status": "unknown",
        "visibility_limitations": [],
        "visibility_counts": {
            "visible_groups": 0, "visible_items": 0,
            "collapsed_groups": 0, "collapsed_items": 0,
            "attention_visible_items": 0, "attention_visible_groups": 0,
        },
        "snapshot_id": _fingerprint([]), "work_record_revision": 0,
        "page": _page(0, 0, page_size=6),
    }


def _selected_overview(request_id):
    groups = [{
        "kind": "project", "id": PROJECT, "visibility": "visible", "status": "queued",
        "status_counts": {"queued": 1}, "item_count": 1, "requirement_count": 1,
        "omitted_item_count": 0, "source_session_id": SOURCE_SESSION,
        "source_revision": SOURCE_REVISION,
        "items": [{
            "item_id": "synthetic-item", "title": "Synthetic item",
            "status": "queued", "status_counts": {"queued": 1}, "priority": 3,
            "omitted_requirement_count": 0, "current_results": [],
            "requirements": [{
                "requirement_id": "synthetic-req", "text": TASK, "status": "queued",
                "depends_on": [], "schedule_claim": None, "history": [],
            }],
        }],
    }]
    return {
        "type": "work-records.overview.result", "session_id": SESSION, "request_id": request_id,
        "state": "visible", "aggregation_scope": "selected_project_sessions",
        "selected_project_ids": [PROJECT], "work_record_revision": SOURCE_REVISION,
        "schedule_preview": {
            "state": "visible",
            "candidates": [{
                "project_id": PROJECT, "item_id": "synthetic-item",
                "requirement_id": "synthetic-req", "priority": 3, "task": TASK,
                "suggested_read_targets": ["PROJECT.md", "README.md"],
                "suggested_write_targets": ["NOTES.md"],
            }],
            "blocked": [], "limitations": list(PREVIEW_LIMITATIONS), "omissions": [],
        },
        "groups": groups, "detail_page": None,
        "unread_important_results": [], "unread_important_results_total": 0,
        "unread_important_results_truncated": False, "unread_status": "unknown",
        "visibility_limitations": list(OVERVIEW_LIMITATIONS),
        "visibility_counts": {
            "visible_groups": 1, "visible_items": 1,
            "collapsed_groups": 0, "collapsed_items": 0,
        },
        "snapshot_id": _fingerprint(groups),
        "page": _page(1, 1),
    }


async def handle(socket):
    await socket.send(json.dumps({"type": "session.banner", "session_id": SESSION}))
    await socket.send(json.dumps({"type": "project.list", "projects": [
        {"id": PROJECT, "session_id": SOURCE_SESSION, "is_current": False,
          "external_adopted": True, "external_healthy": True}
    ]}))
    pending_confirm_to_overview = {}
    async for raw in socket:
        event = json.loads(raw)
        kind = event.get("type")
        if kind == "work-records.overview.query":
            request_id = event["request_id"]
            project_ids = event.get("project_ids")
            if not project_ids:
                await socket.send(json.dumps(_local_overview(request_id)))
                continue
            confirm_id = str(uuid.uuid4())
            pending_confirm_to_overview[confirm_id] = request_id
            await socket.send(json.dumps({
                "type": "confirm.request", "session_id": SESSION, "run_id": "harness-run",
                "request_id": confirm_id,
                "preview": "确认只读读取项目 synthetic-project 的工作记录概况；不会启动 worker。",
                "allow_approve_all": False,
            }))
        elif kind == "confirm.response":
            confirm_id = event.get("request_id")
            overview_request = pending_confirm_to_overview.pop(confirm_id, None)
            choice = event.get("choice", "n")
            await socket.send(json.dumps({
                "type": "confirm.done", "session_id": SESSION, "run_id": "harness-run",
                "request_id": confirm_id, "choice": choice,
            }))
            if choice == "y" and overview_request:
                await socket.send(json.dumps(_selected_overview(overview_request)))
        elif kind == "work-records.schedule.dispatch":
            await socket.send(json.dumps({
                "type": "work-records.schedule.dispatch.done",
                "session_id": event["session_id"],
                "request_id": event["request_id"],
                "status": "rejected",
                "message": "合成夹具未启动 worker（仅记录 dispatch 帧）。",
            }))


async def main():
    async with serve(handle, "127.0.0.1", 0) as server:
        print(json.dumps({"port": server.sockets[0].getsockname()[1]}), flush=True)
        await asyncio.to_thread(input)


asyncio.run(main())
