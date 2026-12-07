"""Synthetic WS server for multi-project schedule workbench GUI harness.

Never starts an Agent, worker, or live model. Mirrors confirm-gated overview reads,
schedule_preview, dispatch acknowledgement, and post-dispatch in_progress projection.
The selected-project projection follows the agent-core response shape: bounded
items/requirements report omission counts instead of an `items_page` placeholder.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from websockets.asyncio.server import serve

SESSION = "schedule-workbench-multi-session"
PROJECTS = ("synthetic-a", "synthetic-b", "synthetic-c")
SOURCE_SESSIONS = {
    "synthetic-a": "source-session-a",
    "synthetic-b": "source-session-b",
    "synthetic-c": "source-session-c",
}
SOURCE_REVISION = 3
OVERVIEW_LIMITATIONS = [
    "cross_session_result_read_receipts_not_projected",
    "bounded_project_items_and_requirements",
]
PREVIEW_LIMITATIONS = [
    "只读预览；不会启动任务或修改事项状态",
    "仅基于已授权且有界的项目概况",
    "候选不代表运行授权或满足启动门槛；实际启动仍须通过当前运行与需求文本校验",
]


def _task(project_id: str) -> str:
    return f"Synthetic queued requirement for {project_id}; harness must not execute"


def _candidate(project_id: str, index: int) -> dict:
    return {
        "project_id": project_id,
        "item_id": f"item-{index}",
        "requirement_id": f"req-{index}",
        "priority": 4 - min(index, 3),
        "task": _task(project_id),
        "suggested_read_targets": ["PROJECT.md", "README.md"],
        "suggested_write_targets": ["NOTES.md"],
    }


def _group(project_id: str, *, status: str, index: int, source_session: str | None = None) -> dict:
    requirement_status = status if status in {"queued", "in_progress"} else "queued"
    group = {
        "kind": "project",
        "id": project_id,
        "visibility": "visible",
        "status": status,
        "status_counts": {status: 1},
        "item_count": 1,
        "requirement_count": 1,
        "omitted_item_count": 0,
        "items": [{
            "item_id": f"item-{index}",
            "title": f"Harness item {project_id}",
            "status": status,
            "status_counts": {status: 1},
            "priority": 4 - min(index, 3),
            "omitted_requirement_count": 0,
            "current_results": [],
            "requirements": [{
                "requirement_id": f"req-{index}",
                "text": _task(project_id),
                "status": requirement_status,
                "depends_on": [],
                "schedule_claim": {"state": "claimed"} if status == "in_progress" else None,
                "history": [],
            }],
        }],
    }
    if source_session:
        group["source_session_id"] = source_session
        group["source_revision"] = SOURCE_REVISION
    return group


def _page(visible_groups: int, visible_items: int, *, page_size: int | None = None) -> dict:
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


def _fingerprint(project_ids: list[str], groups: list[dict]) -> str:
    """Mirror agent-core's canonical snapshot digest instead of a label string."""
    payload = {
        "current_session_id": SESSION,
        "sources": [
            {"project_id": project_id, "session_id": SOURCE_SESSIONS[project_id],
             "revision": SOURCE_REVISION}
            for project_id in project_ids
        ],
        "groups": groups,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _overview(
    request_id: str,
    project_ids: list[str],
    *,
    mode: str,
) -> dict:
    if mode == "in_progress":
        groups = [
            _group(project_id, status="in_progress", index=index + 1, source_session=SOURCE_SESSIONS[project_id])
            for index, project_id in enumerate(project_ids)
        ]
        candidates = []
    else:
        groups = [_group(project_id, status="queued", index=index + 1, source_session=SOURCE_SESSIONS[project_id])
                  for index, project_id in enumerate(project_ids)]
        candidates = [_candidate(project_id, index + 1) for index, project_id in enumerate(project_ids)]
    schedule_preview = {
        "state": "visible",
        "candidates": candidates,
        "blocked": [],
        "limitations": list(PREVIEW_LIMITATIONS),
        "omissions": [],
    }
    total_items = sum(group["item_count"] for group in groups)
    return {
        "type": "work-records.overview.result",
        "session_id": SESSION,
        "request_id": request_id,
        "state": "visible" if total_items else "no_records",
        "aggregation_scope": "selected_project_sessions",
        "selected_project_ids": project_ids,
        "work_record_revision": SOURCE_REVISION,
        "schedule_preview": schedule_preview,
        "groups": groups,
        "detail_page": None,
        "unread_important_results": [],
        "unread_important_results_total": 0,
        "unread_important_results_truncated": False,
        "unread_status": "unknown",
        "visibility_limitations": list(OVERVIEW_LIMITATIONS),
        "visibility_counts": {
            "visible_groups": len(groups),
            "visible_items": total_items,
            "collapsed_groups": 0,
            "collapsed_items": 0,
        },
        "snapshot_id": _fingerprint(project_ids, groups),
        "page": _page(len(groups), total_items),
    }


def _local_overview(request_id: str) -> dict:
    """Session-local probe after session.banner auto-query.

    The real current-session projection has no rows here and reports no limitations.
    `shouldShowCurrentWorkOverview` hides `no_records` + `unread_status: known` before
    mapped project sources can be selected, so this synthetic probe keeps `unknown`
    while staying otherwise faithful to the local overview envelope.
    """
    return {
        "type": "work-records.overview.result",
        "session_id": SESSION,
        "request_id": request_id,
        "state": "no_records",
        "groups": [],
        "detail_page": None,
        "unread_important_results": [],
        "unread_important_results_total": 0,
        "unread_important_results_truncated": False,
        "unread_status": "unknown",
        "visibility_limitations": [],
        "visibility_counts": {
            "visible_groups": 0,
            "visible_items": 0,
            "collapsed_groups": 0,
            "collapsed_items": 0,
            "attention_visible_items": 0,
            "attention_visible_groups": 0,
        },
        "snapshot_id": _fingerprint([], []),
        "work_record_revision": 0,
        "page": _page(0, 0, page_size=6),
    }


def _session_banner() -> dict:
    return {
        "type": "session.banner",
        "session_id": SESSION,
        "topics": [],
        "turn_mode": "agent",
        "turn_mode_label": "动手",
        "phase": "S4",
        "active_shell": "grow",
    }


def _session_list() -> dict:
    return {
        "type": "session.list",
        "sessions": [{
            "session_id": SESSION,
            "title": "Harness companion session",
            "preview": "multi-project schedule GUI bootstrap",
            "updated_at": "2026-11-09T12:00:00.000Z",
            "message_count": 0,
        }],
    }


def _confirm_preview(project_ids: list[str]) -> str:
    lines = [
        "确认只读读取下列项目 Session 的工作记录概况：",
        *(f"- 项目 {project_id} → Session {SOURCE_SESSIONS[project_id]}" for project_id in project_ids),
        "批准后仅聚合所选来源内的 project scope 记录；不会启动 worker。",
    ]
    return "\n".join(lines)


async def handle(socket) -> None:
  await socket.send(json.dumps(_session_banner()))
  await socket.send(json.dumps(_session_list()))
  await socket.send(json.dumps({
      "type": "project.list",
      "projects": [{
          "id": project_id,
          "session_id": SOURCE_SESSIONS[project_id],
          "is_current": False,
          "external_adopted": True,
          "external_healthy": True,
      } for project_id in PROJECTS],
  }))

  dispatched_project_ids: list[str] = []
  pending_overview: dict[str, list[str]] = {}
  pending_confirm_to_overview: dict[str, str] = {}

  async for raw in socket:
      event = json.loads(raw)
      kind = event.get("type")

      if kind == "session.list":
          await socket.send(json.dumps(_session_list()))
          continue

      if kind == "work-records.overview.query":
          request_id = event["request_id"]
          project_ids = event.get("project_ids")
          if not project_ids:
              await socket.send(json.dumps(_local_overview(request_id)))
              continue
          project_ids = list(dict.fromkeys(project_ids))
          if dispatched_project_ids and sorted(project_ids) == sorted(dispatched_project_ids):
              await socket.send(json.dumps(_overview(request_id, project_ids, mode="in_progress")))
              continue
          pending_overview[request_id] = project_ids
          confirm_id = str(uuid.uuid4())
          pending_confirm_to_overview[confirm_id] = request_id
          await socket.send(json.dumps({
              "type": "confirm.request",
              "session_id": SESSION,
              "run_id": "harness-run",
              "request_id": confirm_id,
              "preview": _confirm_preview(project_ids),
              "allow_approve_all": False,
          }))
          continue

      if kind == "confirm.response":
          confirm_id = event.get("request_id")
          overview_request = pending_confirm_to_overview.pop(confirm_id, None)
          choice = event.get("choice", "n")
          await socket.send(json.dumps({
              "type": "confirm.done",
              "session_id": SESSION,
              "run_id": "harness-run",
              "request_id": confirm_id,
              "choice": choice,
          }))
          if choice != "y" or not overview_request:
              if overview_request:
                  pending_overview.pop(overview_request, None)
              continue
          project_ids = pending_overview.pop(overview_request, None)
          if not project_ids:
              continue
          await socket.send(json.dumps(_overview(overview_request, project_ids, mode="queued")))
          continue

      if kind == "work-records.schedule.dispatch":
          project_ids = list(dict.fromkeys(event.get("project_ids") or []))
          dispatched_project_ids = project_ids
          await socket.send(json.dumps({
              "type": "work-records.schedule.dispatch.done",
              "session_id": event["session_id"],
              "request_id": event["request_id"],
              "status": "applied",
              "message": "合成夹具记录调度请求；未启动真实 worker。",
              "tool_ok": True,
              "workers": [{"project_id": project_id} for project_id in project_ids],
          }))
          continue

      if kind == "work-record.control":
          await socket.send(json.dumps({
              "type": "work-record.control.done",
              "session_id": event["session_id"],
              "request_id": event["request_id"],
              "item_id": event["item_id"],
              "project_id": event.get("project_id", ""),
              "requirement_id": event.get("requirement_id", ""),
              "action": event["action"],
              "status": "applied",
              "message": "合成夹具记录取消协调；未触碰真实 host。",
          }))


async def main() -> None:
    async with serve(handle, "127.0.0.1", 0) as server:
        print(json.dumps({"port": server.sockets[0].getsockname()[1]}), flush=True)
        await asyncio.to_thread(input)


if __name__ == "__main__":
    asyncio.run(main())
