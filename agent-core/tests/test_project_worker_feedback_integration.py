"""Integration coverage for main-session feedback delivery to project workers."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import server
from project_mode import create_project
from project_switch import record_project_session
from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tests.test_project_worker_host import (
    _host,
    _request,
    _reservation_live,
)


def _feedback_fixture(paths, monkeypatch, *, fail_enqueue=False):
    projects = ("feedback-alpha", "feedback-beta", "feedback-queued")
    session = create_new(paths)
    session._ordinary_work_intent = "execute"
    for project_id in projects:
        create_project(paths, project_id, project_template="light")
        record_project_session(paths, project_id, session.conversation_id)

    def unused_worker_model(request: httpx.Request) -> httpx.Response:
        raise AssertionError("feedback routing must not call a worker model")

    events = []
    bridge = server.WsBridge(emit=events.append, paths=paths)
    assert bridge.begin_turn(mode="ordinary")
    bridge._turn_busy.set()
    bridge.lifecycle_conversation_id = session.conversation_id
    work_snapshot = bridge.lifecycle.snapshot()
    assert work_snapshot is not None

    host, _clients = _host(paths, monkeypatch, unused_worker_model)
    parent_run_id, turn_epoch = work_snapshot.run_id, 17
    requests = [_request(project_id, f"task-{project_id}", "Implement the requested work.")
                for project_id in projects]
    reservations = host.reserve_many(
        session,
        requests,
        parent_run_id=parent_run_id,
        turn_epoch=turn_epoch,
        live_binding_check=_reservation_live(session, parent_run_id, turn_epoch),
    )
    assert len(reservations) == len(projects)
    # run_many consumes the complete reservation batch before starting the first
    # worker, so even a worker waiting behind the two-worker concurrency cap is
    # eligible for parent-session feedback. Exercise that host lifecycle edge
    # without running a model turn or starting background worker threads.
    assert host._consume_reservations(
        session, requests, reservations,
        parent_run_id=parent_run_id, turn_epoch=turn_epoch,
    ) is None

    repl = SimpleNamespace(
        session=session,
        agent=SimpleNamespace(project_worker_host=host),
    )
    handler = server.WsSessionHandler(paths)

    async def route_feedback(_text, _session, candidates):
        assert candidates == {
            "feedback-alpha": "feedback-alpha",
            "feedback-beta": "feedback-beta",
            "feedback-queued": "feedback-queued",
        }
        return "feedback", None, "feedback-queued"

    handler._classify_project_worker_feedback = route_feedback
    assert host.active_writing_project_ids(session.conversation_id) == set(projects)
    assert handler._active_project_worker_feedback_candidates(session, repl, parent_run_id) == {pid: pid for pid in projects}
    if fail_enqueue:
        host.enqueue_live_instruction = lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("synthetic host failure")
        )
    return projects, session, host, reservations, events, bridge, repl, handler


def _user_message(session, text):
    return {
        "type": "user.message",
        "request_id": str(uuid.uuid4()),
        "session_id": session.conversation_id,
        "text": text,
    }


def test_main_session_feedback_reaches_only_the_selected_worker_even_when_queued(monkeypatch):
    with temporary_agent_paths() as paths:
        projects, session, host, reservations, events, bridge, repl, handler = _feedback_fixture(
            paths, monkeypatch,
        )
        work_snapshot = bridge.lifecycle.snapshot()
        assert work_snapshot is not None
        message = _user_message(session, "Use the revised approach for feedback-queued.")

        asyncio.run(handler._route_active_work_message_locked(message, repl, bridge, work_snapshot))

        queued = [event for event in events if event.get("type") == "project.worker.feedback.state"
                  and event.get("request_id") == message["request_id"]]
        from tests.chat_contract_checks import assert_chat_events
        assert "project.worker.feedback.state" in assert_chat_events(events)
        assert queued, events
        assert queued[-1]["project_id"] == "feedback-queued"
        assert queued[-1]["state"] == "queued"
        assert any(event.get("type") == "user.message.persisted"
                   and event.get("request_id") == message["request_id"] for event in events)
        # Consume through the same host-side queue the worker model loop polls.
        target = next(row for row in reservations if row.project_id == "feedback-queued")
        siblings = [row for row in reservations if row.project_id != "feedback-queued"]
        delivered = host._take_live_instructions(target)
        assert len(delivered) == 1
        assert delivered[0]["request_id"] == message["request_id"]
        assert delivered[0]["text"] == message["text"]
        assert all(host._take_live_instructions(row) == [] for row in siblings)
        assert {row.project_id for row in reservations} == set(projects)


def test_main_session_feedback_host_failure_is_reported_undelivered(monkeypatch):
    with temporary_agent_paths() as paths:
        _projects, session, _host_instance, _reservations, events, bridge, repl, handler = _feedback_fixture(
            paths, monkeypatch, fail_enqueue=True,
        )
        work_snapshot = bridge.lifecycle.snapshot()
        assert work_snapshot is not None
        message = _user_message(session, "Use the revised approach for feedback-queued.")

        asyncio.run(handler._route_active_work_message_locked(message, repl, bridge, work_snapshot))

        feedback_states = [event for event in events if event.get("type") == "project.worker.feedback.state"
                           and event.get("request_id") == message["request_id"]]
        from tests.chat_contract_checks import assert_chat_events
        assert "project.worker.feedback.state" in assert_chat_events(events)
        assert feedback_states, events
        assert feedback_states[-1]["state"] == "undelivered"
        assert feedback_states[-1]["reason"] == "host_unavailable"
        assert not any(event.get("state") in {"queued", "in_worker_request"}
                       for event in feedback_states)
