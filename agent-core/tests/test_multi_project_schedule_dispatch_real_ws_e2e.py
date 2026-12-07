"""POSIX: companion schedule.dispatch → real ProjectWorkerHost (mock HTTP transport only)."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from pathlib import Path

import httpx
import os
import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import server
from project_mode import create_project
from project_switch import record_project_session
from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tests.test_project_worker_host import _host, _response
from work_records import WorkRecordStore

COMPANION_ID = "20261109-aaaaaaa1"
PROJECTS = ("mp-ws-alpha", "mp-ws-beta", "mp-ws-gamma")
TASKS = {
    "mp-ws-alpha": "Alpha WS schedule dispatch host task.",
    "mp-ws-beta": "Beta WS schedule dispatch host task.",
    "mp-ws-gamma": "Gamma WS schedule dispatch host task.",
}
SOURCE_SESSIONS = {
    "mp-ws-alpha": "20261109-bbbbbbb2",
    "mp-ws-beta": "20261109-ccccccc3",
    "mp-ws-gamma": "20261109-ddddddd4",
}


def _posix_test_publish_parent_by_handle(namespace, raw: bytes) -> None:
    """CI/POSIX shim: parent binding publication is Win32-native in production."""
    target = namespace._path
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
    temporary.write_bytes(raw)
    temporary.replace(target)


def _worker_model(request: httpx.Request) -> httpx.Response:
    if "mp-ws-beta" in request.content.decode("utf-8"):
        return httpx.Response(503, request=request, json={"error": "isolated synthetic provider failure"})
    return _response(
        request,
        {"role": "assistant", "content": "Synthetic worker completed.", "tool_calls": []},
        "stop",
    )


@pytest.mark.parametrize(
    ("selected", "candidate_projects"),
    [
        (PROJECTS[:2], PROJECTS[:2]),
        (PROJECTS, PROJECTS),
        (PROJECTS[:2], PROJECTS[:1]),
    ],
    ids=("two-projects", "three-projects", "selected-two-only-alpha-candidate"),
)
def test_companion_schedule_dispatch_real_host(monkeypatch, caplog, selected, candidate_projects):
    if os.name != "nt":
        import multi_project_work_record_bindings as mpb
        monkeypatch.setattr(mpb, "_publish_parent_by_handle", _posix_test_publish_parent_by_handle)
    with temporary_agent_paths(copy_tool_dirs=()) as paths:
        for project_id in selected:
            create_project(paths, project_id, project_template="light")
            source = create_new(paths, conversation_id=SOURCE_SESSIONS[project_id])
            source.meta.project_id = project_id
            source.meta.project_root = f"workspace/{project_id}"
            source.meta.harness = "desktop"
            source.meta.turn_mode = "agent"
            source.save()
            if project_id in candidate_projects:
                store = WorkRecordStore(source)
                item = store.create_item(
                    title=f"Schedule item {project_id}",
                    scope={"kind": "project", "project_id": project_id},
                )
                store.add_requirement(item["item_id"], TASKS[project_id], event_id=f"req-{project_id}")
            record_project_session(paths, project_id, source.conversation_id)

        companion = create_new(paths, conversation_id=COMPANION_ID)
        companion.meta.harness = "desktop"
        companion.meta.turn_mode = "agent"
        companion.meta.active_shell = "grow"
        companion.save()
        assert not (companion.meta.project_id or "").strip()

        monkeypatch.setattr(server, "resume_desktop_or_create", lambda _paths: companion)
        real_build = server._build_repl

        def build_repl(bound_session, bound_paths, bridge, **kwargs):
            repl = real_build(bound_session, bound_paths, bridge, **kwargs)
            host, _clients = _host(bound_paths, monkeypatch, _worker_model)
            repl.agent.project_worker_host = host
            return repl

        monkeypatch.setattr(server, "_build_repl", build_repl)
        monkeypatch.setattr(server.WsBridge, "emit_session_state", lambda *_a: None)
        monkeypatch.setattr(server, "emit_corruption_notices", lambda *_a: None)
        monkeypatch.setattr(server, "_emit_pending_work_card_references", lambda *_a: None)

        async def run_socket() -> list[dict]:
            received: list[dict] = []
            async with serve(server.WsSessionHandler(paths).handle, "127.0.0.1", 0) as ws_server:
                port = ws_server.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}") as websocket:
                    deadline = asyncio.get_running_loop().time() + 45
                    overview_request = str(uuid.uuid4())
                    await websocket.send(json.dumps({
                        "type": "work-records.overview.query",
                        "session_id": COMPANION_ID,
                        "request_id": overview_request,
                        "project_ids": list(selected),
                        "page_size": 6,
                        "detail_paging": True,
                    }))
                    overview: dict | None = None
                    while asyncio.get_running_loop().time() < deadline:
                        event = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
                        received.append(event)
                        if event.get("type") == "confirm.request":
                            await websocket.send(json.dumps({
                                "type": "confirm.response",
                                "request_id": event["request_id"],
                                "choice": "y",
                            }))
                        if (event.get("type") == "work-records.overview.result"
                                and event.get("request_id") == overview_request):
                            overview = event
                            break
                    assert overview is not None, received
                    assert overview.get("aggregation_scope") == "selected_project_sessions"
                    candidates = overview["schedule_preview"]["candidates"]
                    assert len(candidates) == len(candidate_projects)
                    assert {candidate["project_id"] for candidate in candidates} == set(candidate_projects)
                    workers = []
                    for candidate in candidates:
                        workers.append({
                            "project_id": candidate["project_id"],
                            "item_id": candidate["item_id"],
                            "requirement_id": candidate["requirement_id"],
                            "priority": candidate["priority"],
                            "task": TASKS[candidate["project_id"]],
                            "read_targets": ["PROJECT.md"],
                            "write_targets": ["NOTES.md"],
                        })
                    dispatch_request = str(uuid.uuid4())
                    await websocket.send(json.dumps({
                        "type": "work-records.schedule.dispatch",
                        "session_id": COMPANION_ID,
                        "request_id": dispatch_request,
                        # Dispatch contract requires exactly the worker projects, not all overview selections.
                        "project_ids": list(candidate_projects),
                        "workers": workers,
                    }))
                    dispatch_done: dict | None = None
                    while asyncio.get_running_loop().time() < deadline:
                        event = json.loads(await asyncio.wait_for(websocket.recv(), timeout=15))
                        received.append(event)
                        if event.get("type") == "confirm.request":
                            await websocket.send(json.dumps({
                                "type": "confirm.response",
                                "request_id": event["request_id"],
                                "choice": "y",
                            }))
                        if (event.get("type") == "work-records.schedule.dispatch.done"
                                and event.get("request_id") == dispatch_request):
                            dispatch_done = event
                            break
                    assert dispatch_done is not None, received
                    return received, overview, dispatch_done

            caplog.set_level(logging.INFO, logger="my_agent.sidecar")
            events, overview, dispatch_done = asyncio.run(run_socket())

            assert dispatch_done["status"] == "applied", dispatch_done.get("message")
            assert dispatch_done.get("tool_ok") is True
            worker_rows = dispatch_done.get("workers") or []
            assert len(worker_rows) == len(candidate_projects)
            statuses = {row["project_id"]: row["status"] for row in worker_rows}
            assert statuses == {
                project_id: "failed" if project_id == "mp-ws-beta" else "model_turn_finished"
                for project_id in candidate_projects
            }
            assert not (companion.meta.project_id or "").strip()

            trace_lines = [record.getMessage() for record in caplog.records
                           if "event=project_worker_batch " in record.getMessage()]
            lifecycle = [dict(field.split("=", 1) for field in line.split() if "=" in field)
                         for line in trace_lines]
            ended = {row["project_id"]: row for row in lifecycle if row.get("phase") == "ended"}
            assert set(ended) == set(candidate_projects)
            assert {project_id: row["status"] for project_id, row in ended.items()} == statuses

            chat_notices = [event for event in events if event.get("type") == "turn.notice"]
            assert not any("历史快照" in (event.get("text") or "") for event in chat_notices)
            assert overview["schedule_preview"]["candidates"]


LARGE_PROJECT = "mp-ws-large"
SMALL_PROJECT = "mp-ws-small"
LARGE_SESSION = "20261109-eeeeeee5"
SMALL_SESSION = "20261109-fffffff6"
LARGE_HIDDEN_TASK = "Hidden highest priority large record task."
LARGE_FILLER_TASKS = tuple(f"Visible queued filler task {index}." for index in range(5))
SMALL_TASK = "Small project schedule dispatch task."


def test_companion_schedule_dispatch_large_record_hidden_top_candidate(monkeypatch, caplog):
    """Isolated display-truncated large record whose top candidate is hidden.

    The display page keeps five items, so the sixth (priority-5) item is omitted
    from ``groups``; the read-only schedule projection must still expose it from
    the full authorized snapshot. Dispatch must start exactly that hidden
    candidate (plus the other selected project) through the real host, with every
    confirmation answered over the same websocket. Only model HTTP is mocked.
    """
    if os.name != "nt":
        import multi_project_work_record_bindings as mpb
        monkeypatch.setattr(mpb, "_publish_parent_by_handle", _posix_test_publish_parent_by_handle)
    with temporary_agent_paths(copy_tool_dirs=()) as paths:
        create_project(paths, LARGE_PROJECT, project_template="light")
        large = create_new(paths, conversation_id=LARGE_SESSION)
        large.meta.project_id = LARGE_PROJECT
        large.meta.project_root = f"workspace/{LARGE_PROJECT}"
        large.meta.harness = "desktop"
        large.meta.turn_mode = "agent"
        large.save()
        large_store = WorkRecordStore(large)
        large_scope = {"kind": "project", "project_id": LARGE_PROJECT}
        filler_items = []
        filler_requirements = []
        for index, task in enumerate(LARGE_FILLER_TASKS):
            filler_item = large_store.create_item(title=f"Queued filler {index}", scope=large_scope)
            filler_requirement = large_store.add_requirement(
                filler_item["item_id"], task, event_id=f"large-filler-{index}",
            )
            large_store.set_item_priority(
                filler_item["item_id"], 1, event_id=f"large-filler-priority-{index}",
                idempotency_key=f"large-filler-priority-{index}",
            )
            large_store.set_requirement_control(
                filler_item["item_id"], filler_requirement["requirement_id"],
                action="queue", expected_status="pending",
                event_id=f"large-queue-{index}", idempotency_key=f"large-queue-{index}",
            )
            filler_items.append(filler_item)
            filler_requirements.append(filler_requirement)
        hidden_item = large_store.create_item(title="Hidden highest priority", scope=large_scope)
        large_store.set_item_priority(
            hidden_item["item_id"], 5, event_id="large-hidden-priority",
            idempotency_key="large-hidden-priority",
        )
        hidden_requirement = large_store.add_requirement(
            hidden_item["item_id"], LARGE_HIDDEN_TASK, event_id="large-hidden-task",
        )
        record_project_session(paths, LARGE_PROJECT, large.conversation_id)

        create_project(paths, SMALL_PROJECT, project_template="light")
        small = create_new(paths, conversation_id=SMALL_SESSION)
        small.meta.project_id = SMALL_PROJECT
        small.meta.project_root = f"workspace/{SMALL_PROJECT}"
        small.meta.harness = "desktop"
        small.meta.turn_mode = "agent"
        small.save()
        small_store = WorkRecordStore(small)
        small_item = small_store.create_item(
            title="Small visible item", scope={"kind": "project", "project_id": SMALL_PROJECT},
        )
        small_requirement = small_store.add_requirement(
            small_item["item_id"], SMALL_TASK, event_id="small-task",
        )
        record_project_session(paths, SMALL_PROJECT, small.conversation_id)

        companion = create_new(paths, conversation_id=COMPANION_ID)
        companion.meta.harness = "desktop"
        companion.meta.turn_mode = "agent"
        companion.meta.active_shell = "grow"
        companion.save()
        assert not (companion.meta.project_id or "").strip()

        monkeypatch.setattr(server, "resume_desktop_or_create", lambda _paths: companion)
        real_build = server._build_repl
        worker_bodies: list[dict] = []

        def worker_model(request: httpx.Request) -> httpx.Response:
            worker_bodies.append(json.loads(request.content.decode("utf-8")))
            return _response(
                request,
                {"role": "assistant", "content": "Large record worker completed.", "tool_calls": []},
                "stop",
            )

        def build_repl(bound_session, bound_paths, bridge, **kwargs):
            repl = real_build(bound_session, bound_paths, bridge, **kwargs)
            host, _clients = _host(bound_paths, monkeypatch, worker_model)
            repl.agent.project_worker_host = host
            return repl

        monkeypatch.setattr(server, "_build_repl", build_repl)
        monkeypatch.setattr(server.WsBridge, "emit_session_state", lambda *_a: None)
        monkeypatch.setattr(server, "emit_corruption_notices", lambda *_a: None)
        monkeypatch.setattr(server, "_emit_pending_work_card_references", lambda *_a: None)

        async def run_socket():
            received: list[dict] = []
            confirm_previews: list[str] = []
            confirm_request_ids: list[str] = []
            confirm_choices: dict[str, str] = {}
            async with serve(server.WsSessionHandler(paths).handle, "127.0.0.1", 0) as ws_server:
                port = ws_server.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}") as websocket:
                    deadline = asyncio.get_running_loop().time() + 60

                    async def read_until(request_id: str, done_type: str) -> dict | None:
                        while asyncio.get_running_loop().time() < deadline:
                            event = json.loads(await asyncio.wait_for(websocket.recv(), timeout=30))
                            received.append(event)
                            if event.get("type") == "confirm.request":
                                confirm_previews.append(event.get("preview") or "")
                                confirm_request_ids.append(event["request_id"])
                                await websocket.send(json.dumps({
                                    "type": "confirm.response",
                                    "request_id": event["request_id"],
                                    "choice": "y",
                                }))
                            elif event.get("type") == "confirm.done" and type(event.get("request_id")) is str:
                                confirm_choices[event["request_id"]] = event.get("choice")
                            if event.get("type") == done_type and event.get("request_id") == request_id:
                                return event
                        return None

                    overview_request = str(uuid.uuid4())
                    await websocket.send(json.dumps({
                        "type": "work-records.overview.query",
                        "session_id": COMPANION_ID,
                        "request_id": overview_request,
                        "project_ids": [LARGE_PROJECT, SMALL_PROJECT],
                        "page_size": 6,
                        "detail_paging": True,
                    }))
                    overview = await read_until(overview_request, "work-records.overview.result")
                    assert overview is not None, received

                    preview = overview["schedule_preview"]
                    candidates = preview["candidates"]
                    dispatch_request = str(uuid.uuid4())
                    await websocket.send(json.dumps({
                        "type": "work-records.schedule.dispatch",
                        "session_id": COMPANION_ID,
                        "request_id": dispatch_request,
                        "project_ids": [LARGE_PROJECT, SMALL_PROJECT],
                        "workers": [{
                            "project_id": candidate["project_id"],
                            "item_id": candidate["item_id"],
                            "requirement_id": candidate["requirement_id"],
                            "priority": candidate["priority"],
                            "task": candidate["task"],
                            "read_targets": ["PROJECT.md"],
                            "write_targets": ["NOTES.md"],
                        } for candidate in (
                            next(row for row in candidates if row["project_id"] == LARGE_PROJECT),
                            next(row for row in candidates if row["project_id"] == SMALL_PROJECT),
                        )],
                    }))
                    dispatch_done = await read_until(
                        dispatch_request, "work-records.schedule.dispatch.done",
                    )
                    assert dispatch_done is not None, received
                    return received, overview, dispatch_done, confirm_previews, confirm_request_ids, confirm_choices

        caplog.set_level(logging.INFO, logger="my_agent.sidecar")
        (events, overview, dispatch_done, confirm_previews,
         confirm_request_ids, confirm_choices) = asyncio.run(run_socket())

        large_group = next(group for group in overview["groups"] if group["id"] == LARGE_PROJECT)
        assert large_group["item_count"] > 5
        assert large_group["omitted_item_count"] == 1
        assert hidden_item["item_id"] not in {item["item_id"] for item in large_group["items"]}

        preview = overview["schedule_preview"]
        assert preview["state"] == "visible" and preview["omissions"] == []
        candidates = preview["candidates"]
        assert len(candidates) == 2, "one highest-priority candidate per selected project"
        first = candidates[0]
        assert (first["project_id"], first["item_id"], first["requirement_id"], first["priority"]) == (
            LARGE_PROJECT, hidden_item["item_id"], hidden_requirement["requirement_id"], 5,
        )
        assert first["task"] == LARGE_HIDDEN_TASK
        # The omitted item remains the highest-priority row of the complete projection.
        assert [(row["project_id"], row["requirement_id"]) for row in candidates[:2]] == [
            (LARGE_PROJECT, hidden_requirement["requirement_id"]),
            (SMALL_PROJECT, small_requirement["requirement_id"]),
        ]
        assert [row["priority"] for row in candidates] == [5, 3]
        assert any("另有 5 个同项目候选留在队列中" in text for text in preview["limitations"])

        assert dispatch_done["status"] == "applied", dispatch_done.get("message")
        assert dispatch_done.get("tool_ok") is True
        worker_rows = dispatch_done.get("workers") or []
        assert len(worker_rows) == 2
        assert {row["project_id"]: row["status"] for row in worker_rows} == {
            LARGE_PROJECT: "model_turn_finished",
            SMALL_PROJECT: "model_turn_finished",
        }
        assert {row["project_id"]: row["model_summary"] for row in worker_rows} == {
            LARGE_PROJECT: "Large record worker completed.",
            SMALL_PROJECT: "Large record worker completed.",
        }
        assert all(row["requests"] == 1 for row in worker_rows)
        assert not (companion.meta.project_id or "").strip()

        assert len(worker_bodies) == 2
        worker_wire = [json.dumps(body, ensure_ascii=False) for body in worker_bodies]
        assert sum(LARGE_HIDDEN_TASK in body for body in worker_wire) == 1
        assert sum(SMALL_TASK in body for body in worker_wire) == 1
        assert not any(task in body for body in worker_wire for task in LARGE_FILLER_TASKS)

        # Every confirmation raised by the overview and the dispatch was answered
        # over the same websocket and settled as approved.
        assert confirm_request_ids and len(set(confirm_request_ids)) == len(confirm_request_ids)
        assert set(confirm_choices) == set(confirm_request_ids)
        assert set(confirm_choices.values()) == {"y"}

        source_reads = [text for text in confirm_previews if "是否授权当前对话读取" in text]
        assert len(source_reads) == 3
        assert all(LARGE_PROJECT in text and SMALL_PROJECT in text for text in source_reads)
        assert all(LARGE_SESSION in text and SMALL_SESSION in text for text in source_reads)

        dispatch_confirmations = [
            text for text in confirm_previews
            if text.startswith("确认按当前工作调度预览启动下列 worker")
        ]
        assert len(dispatch_confirmations) == 1
        dispatched = json.loads(dispatch_confirmations[0].split("\n", 1)[1])
        assert dispatched["schedule_candidates"] == [
            {"item_id": hidden_item["item_id"], "priority": 5,
             "project_id": LARGE_PROJECT, "requirement_id": hidden_requirement["requirement_id"]},
            {"item_id": small_item["item_id"], "priority": 3,
             "project_id": SMALL_PROJECT, "requirement_id": small_requirement["requirement_id"]},
        ]
        assert [row["task"] for row in dispatched["workers"]] == [LARGE_HIDDEN_TASK, SMALL_TASK]

        batch_binds = [text for text in confirm_previews
                       if text.startswith("PROJECT_WORKER_BATCH_BIND_CONFIRM\n")]
        assert len(batch_binds) == 1
        bind_payload = json.loads(batch_binds[0][batch_binds[0].index("\n{"):])
        assert [row["requirement_id"] for row in bind_payload["tasks"]] == [
            hidden_requirement["requirement_id"], small_requirement["requirement_id"],
        ]
        assert [row["item_title"] for row in bind_payload["tasks"]] == [
            "Hidden highest priority", "Small visible item",
        ]

        source_writes = [text for text in confirm_previews
                         if text.startswith("CROSS_SESSION_SCHEDULE_SOURCE_WRITE_CONFIRM\n")]
        assert len(source_writes) == 2
        assert sum(hidden_requirement["requirement_id"] in text for text in source_writes) == 1
        assert sum(small_requirement["requirement_id"] in text for text in source_writes) == 1
        assert not any(requirement["requirement_id"] in text
                       for text in source_writes for requirement in filler_requirements)

        batch_authorizations = [
            text for text in confirm_previews
            if text.startswith("PROJECT_WORKER_BATCH_AUTHORIZATION_CONFIRM\n")
        ]
        assert len(batch_authorizations) == 1
        authorization_payload = json.loads(batch_authorizations[0].split("\n", 1)[1])
        assert [row["task"] for row in authorization_payload["projects"]] == [
            LARGE_HIDDEN_TASK, SMALL_TASK,
        ]
        assert not any(task in batch_authorizations[0] for task in LARGE_FILLER_TASKS)

        trace_lines = [record.getMessage() for record in caplog.records
                       if "event=project_worker_batch " in record.getMessage()]
        lifecycle = [dict(field.split("=", 1) for field in line.split() if "=" in field)
                     for line in trace_lines]
        ended = {row["project_id"]: row for row in lifecycle if row.get("phase") == "ended"}
        assert set(ended) == {LARGE_PROJECT, SMALL_PROJECT}
        assert {project_id: row["status"] for project_id, row in ended.items()} == {
            LARGE_PROJECT: "model_turn_finished", SMALL_PROJECT: "model_turn_finished",
        }
