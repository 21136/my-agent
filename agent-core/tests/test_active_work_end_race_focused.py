from __future__ import annotations

import asyncio
import json
import sys
import uuid

import pytest
from pathlib import Path
from types import SimpleNamespace

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import server
from llm_client import LLMResponse
from server import WsBridge, WsSessionHandler
from session import create_new
from tests.isolation_helpers import temporary_agent_paths


def _active_fixture(paths):
    session = create_new(paths)
    events = []
    bridge = WsBridge(emit=events.append, paths=paths)
    assert bridge.begin_turn(mode="ordinary")
    bridge._turn_busy.set()
    bridge.lifecycle_conversation_id = session.conversation_id
    repl = SimpleNamespace(session=session, agent=SimpleNamespace(llm=object()))
    return session, events, bridge, repl, WsSessionHandler(paths)


async def _settle_queued_normal_turn(handler, repl, bridge, request):
    async with server.TURN_LOCK:
        await handler._dispatch(request, repl, bridge)


def test_work_route_finishing_during_natural_end_is_handed_to_same_session_normal_turn(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request_id = str(uuid.uuid4())
        request = {
            "type": "user.message", "request_id": request_id,
            "session_id": session.conversation_id, "text": "add one focused regression test",
        }
        dispatched = []

        async def normal_dispatch(message, routed_repl, routed_bridge):
            dispatched.append((message, routed_repl, routed_bridge))
            assert routed_bridge.begin_turn(mode="ordinary")
            current = routed_bridge.lifecycle.snapshot()
            assert current is not None
            routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)
            assert routed_bridge.begin_turn(mode="ordinary")
            current = routed_bridge.lifecycle.snapshot()
            assert current is not None
            routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)
            assert routed_bridge.begin_turn(mode="ordinary")
            current = routed_bridge.lifecycle.snapshot()
            assert current is not None
            routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)

        monkeypatch.setattr(handler, "_dispatch", normal_dispatch)

        async def classify_then_natural_end(_text, _session):
            assert bridge.finish_execution("completed", ok=True, run_id=old.run_id)
            return "work_instruction", None

        handler._classify_active_work_message = classify_then_natural_end

        async def scenario():
            await handler._handle_incoming(request, repl, bridge)
            await asyncio.sleep(0.25)

        asyncio.run(scenario())
        assert dispatched == [(request, repl, bridge)]
        assert session.conversation_id == dispatched[0][1].session.conversation_id
        assert not bridge._work_instructions
        assert any(event.get("type") == "chat.start" for event in events) is False


def test_timeout_route_is_handed_to_new_normal_turn_but_user_stop_is_not(tmp_path, monkeypatch):
    for finish_reason, user_stopped in (("timeout", False), ("cancelled", True)):
        with temporary_agent_paths() as paths:
            session, _events, bridge, repl, handler = _active_fixture(paths)
            old = bridge.lifecycle.snapshot()
            assert old is not None
            request_id = str(uuid.uuid4())
            request = {
                "type": "user.message", "request_id": request_id,
                "session_id": session.conversation_id, "text": "add a focused verification",
            }
            dispatched = []

            async def normal_dispatch(message, routed_repl, routed_bridge):
                dispatched.append((message, routed_repl, routed_bridge))
                assert routed_bridge.begin_turn(mode="ordinary")
                current = routed_bridge.lifecycle.snapshot()
                assert current is not None
                routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)
                assert routed_bridge.begin_turn(mode="ordinary")
                current = routed_bridge.lifecycle.snapshot()
                assert current is not None
                routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)

            monkeypatch.setattr(handler, "_dispatch", normal_dispatch)

            async def classify_after_terminal(_text, _session):
                assert bridge.finish_execution(
                    finish_reason, ok=False, run_id=old.run_id,
                )
                if user_stopped:
                    bridge._accepted_user_stop = (old.run_id, "user-stop-action")
                return "work_instruction", None

            handler._classify_active_work_message = classify_after_terminal

            async def scenario():
                await handler._handle_incoming(request, repl, bridge)
                if not user_stopped:
                    await asyncio.sleep(0.25)

            asyncio.run(scenario())
            assert bool(dispatched) is (not user_stopped)
            if dispatched:
                assert dispatched == [(request, repl, bridge)]


def test_final_response_queue_gets_one_ordered_followup_model_request(tmp_path):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        session.meta.turn_mode = "agent"
        events = []
        bridge = WsBridge(emit=events.append, paths=paths)
        from server import _build_repl
        repl = _build_repl(session, paths, bridge)
        assert bridge.begin_turn(mode="ordinary")
        run = bridge.lifecycle.snapshot()
        assert run is not None
        bridge.lifecycle_conversation_id = session.conversation_id
        bridge._turn_busy.set()
        requests = [str(uuid.uuid4()), str(uuid.uuid4())]
        bridge._active_message_seen_requests.update(requests)
        calls = []

        class FinalRequestQueueingLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, messages, **_kwargs):
                calls.append(messages)
                if len(calls) == 1:
                    for index, request_id in enumerate(requests, start=1):
                        assert bridge.enqueue_work_instruction(
                            request_id=request_id, run_id=run.run_id, session=session,
                            text=f"follow-up instruction {index}",
                        ) == "queued"
                    return LLMResponse("fixture", "initial final answer", [], "stop", None, {})
                return LLMResponse("fixture", "follow-up completed", [], "stop", None, {})

        repl.agent.llm = FinalRequestQueueingLLM()
        repl.agent.llm.set_cancel_event(repl.agent.cancel_event)
        asyncio.run(server._run_line(
            repl, bridge, "complete this work", paths, lock_held=True,
            prestarted_run_id=run.run_id,
        ))

        assert len(calls) == 2
        follow_up_prompt = repr(calls[1])
        assert follow_up_prompt.index("follow-up instruction 1") < follow_up_prompt.index("follow-up instruction 2")
        for request_id in requests:
            states = [event["state"] for event in events
                      if event.get("type") == "work.instruction.state"
                      and event.get("request_id") == request_id]
            assert states == ["queued", "delivered"]
        assert all(any(row.get("_host_internal", {}).get("work_instruction_request_id") == request_id
                       for row in session.messages) for request_id in requests)
        terminal = bridge.lifecycle.snapshot()
        assert terminal is not None and terminal.state == "settled"


def test_queued_instruction_losing_final_checkpoint_race_is_retried_after_timeout(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request_id = str(uuid.uuid4())
        request = {
            "type": "user.message", "request_id": request_id,
            "session_id": session.conversation_id, "text": "add a verification step",
        }
        dispatched = []

        async def normal_dispatch(message, routed_repl, routed_bridge):
            dispatched.append((message, routed_repl, routed_bridge))
            assert routed_bridge.begin_turn(mode="ordinary")
            current = routed_bridge.lifecycle.snapshot()
            assert current is not None
            routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)

        monkeypatch.setattr(handler, "_dispatch", normal_dispatch)

        async def semantic_work(_text, _session):
            return "work_instruction", None

        handler._classify_active_work_message = semantic_work

        async def scenario():
            await handler._handle_incoming(request, repl, bridge)
            assert bridge._work_instructions[request_id].state == "queued"
            assert bridge.finish_execution("timeout", ok=False, run_id=old.run_id)
            bridge.finish_work_instructions(old.run_id, session.conversation_id, "timeout")
            for _ in range(60):
                if dispatched:
                    break
                await asyncio.sleep(0.05)

        asyncio.run(scenario())
        assert dispatched == [(request, repl, bridge)]
        states = [event["state"] for event in events
                  if event.get("type") == "work.instruction.state"
                  and event.get("request_id") == request_id]
        assert states == ["queued", "undelivered"]
        assert [event for event in events if event.get("request_id") == request_id
                and event.get("type") == "chat.error"] == []


def test_explicit_user_stop_settles_queued_instruction_without_automatic_resume(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request_id = str(uuid.uuid4())
        request = {
            "type": "user.message", "request_id": request_id,
            "session_id": session.conversation_id, "text": "add one check",
        }
        dispatched = []

        async def normal_dispatch(message, routed_repl, routed_bridge):
            dispatched.append((message, routed_repl, routed_bridge))

        monkeypatch.setattr(handler, "_dispatch", normal_dispatch)

        async def semantic_work(_text, _session):
            return "work_instruction", None

        handler._classify_active_work_message = semantic_work

        async def scenario():
            await handler._handle_incoming(request, repl, bridge)
            assert bridge._work_instructions[request_id].state == "queued"
            assert bridge.request_execution_stop(old.run_id)
            bridge.finish_work_instructions(old.run_id, session.conversation_id, "cancelled")
            await asyncio.sleep(0.2)

        asyncio.run(scenario())
        assert dispatched == []
        terminal = [event for event in events
                    if event.get("type") == "work.instruction.state"
                    and event.get("request_id") == request_id][-1]
        assert terminal["state"] == "undelivered"
        assert terminal["reason"] == "run_stopped_before_checkpoint"


def test_two_late_messages_share_ordered_handoff_and_explain_retry_status(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        messages = [
            {"type": "user.message", "request_id": str(uuid.uuid4()),
             "session_id": session.conversation_id, "text": "first queued request"},
            {"type": "user.message", "request_id": str(uuid.uuid4()),
             "session_id": session.conversation_id, "text": "second queued request"},
        ]
        bridge._active_message_request_order[messages[0]["request_id"]] = 1
        bridge._active_message_request_order[messages[1]["request_id"]] = 2
        dispatched = []

        async def normal_dispatch(message, routed_repl, routed_bridge):
            dispatched.append(message["request_id"])
            assert routed_repl.session is session
            assert routed_bridge is bridge
            assert bridge.begin_turn(mode="ordinary")
            current = bridge.lifecycle.snapshot()
            assert current is not None
            bridge.finish_execution("completed", ok=True, run_id=current.run_id)

        monkeypatch.setattr(handler, "_dispatch", normal_dispatch)
        assert bridge.finish_execution("timeout", ok=False, run_id=old.run_id)

        async def drain():
            assert handler._handoff_active_work_message_after_end(messages[1], repl, bridge, session, old.run_id)
            assert handler._handoff_active_work_message_after_end(messages[0], repl, bridge, session, old.run_id)
            for _ in range(60):
                if len(dispatched) == 2:
                    break
                await asyncio.sleep(0.05)

        asyncio.run(drain())
        assert dispatched == [message["request_id"] for message in messages]
        notices = [event for event in events if event.get("type") == "notice"
                   and event.get("request_id") in {message["request_id"] for message in messages}]
        assert len(notices) == 2
        assert all("\u91cd\u8bd5" in event["text"] and "\u4e0d\u662f" in event["text"] for event in notices)
        assert not any(event.get("code", "").startswith("late_work_handoff") for event in events)


def test_route_waiting_for_route_lock_classifies_then_hands_off_after_natural_end(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, _events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "add one regression test",
        }
        dispatched = []
        classified = []

        async def normal_dispatch(message, routed_repl, routed_bridge):
            dispatched.append(message["request_id"])
            assert routed_bridge.begin_turn(mode="ordinary")
            current = routed_bridge.lifecycle.snapshot()
            assert current is not None
            routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)

        monkeypatch.setattr(handler, "_dispatch", normal_dispatch)

        async def semantic_work(text, routed_session):
            classified.append((text, routed_session))
            return "work_instruction", None

        handler._classify_active_work_message = semantic_work

        async def scenario():
            await bridge._active_message_route_lock.acquire()
            task = asyncio.create_task(handler._route_active_work_message(request, repl, bridge, old))
            await asyncio.sleep(0.05)
            assert bridge.finish_execution("completed", ok=True, run_id=old.run_id)
            bridge._active_message_route_lock.release()
            await task
            for _ in range(60):
                if dispatched:
                    break
                await asyncio.sleep(0.05)

        asyncio.run(scenario())
        assert classified == [(request["text"], session)]
        assert dispatched == [request["request_id"]]


def test_second_admitted_route_waits_for_slow_first_classifier_in_order(tmp_path):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        messages = [
            {"type": "user.message", "request_id": str(uuid.uuid4()),
             "session_id": session.conversation_id, "text": "first slow classification"},
            {"type": "user.message", "request_id": str(uuid.uuid4()),
             "session_id": session.conversation_id, "text": "second queued classification"},
        ]
        classified = []

        async def semantic_work(text, _session):
            classified.append(text)
            if text == messages[0]["text"]:
                await asyncio.sleep(2.1)
            return "work_instruction", None

        handler._classify_active_work_message = semantic_work

        async def scenario():
            await asyncio.gather(*(handler._route_active_work_message(message, repl, bridge, old)
                                   for message in messages))
            assert bridge.request_execution_stop(old.run_id)
            bridge.finish_work_instructions(old.run_id, session.conversation_id, "cancelled")
            await asyncio.sleep(0.15)

        asyncio.run(scenario())
        assert classified == [message["text"] for message in messages]
        queued_ids = [event.get("request_id") for event in events
                      if event.get("type") == "work.instruction.state" and event.get("state") == "queued"]
        assert queued_ids == [message["request_id"] for message in messages]
        assert not any(event.get("code") == "route_wait_timeout" for event in events)


def test_failed_late_handoff_reports_retry_failure_without_claiming_delivery(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "add one check",
        }

        async def failed_dispatch(*_args):
            raise RuntimeError("synthetic dispatch failure")

        monkeypatch.setattr(handler, "_dispatch", failed_dispatch)
        assert bridge.finish_execution("timeout", ok=False, run_id=old.run_id)

        async def drain():
            assert handler._handoff_active_work_message_after_end(request, repl, bridge, session, old.run_id)
            for _ in range(80):
                if any(event.get("code") in {"late_work_handoff_unavailable", "late_work_handoff_outcome_unknown"}
                       for event in events):
                    break
                await asyncio.sleep(0.05)

        asyncio.run(drain())
        assert any(event.get("type") == "notice" and event.get("request_id") == request["request_id"]
                   and "\u6b63\u5e38\u6388\u6743" in event.get("text", "") for event in events)
        failure = next(event for event in events
                       if event.get("code") in {"late_work_handoff_unavailable", "late_work_handoff_outcome_unknown"})
        assert failure.get("request_id") == request["request_id"]
        assert failure.get("code") == "late_work_handoff_outcome_unknown"
        assert not any(event.get("type") == "work.instruction.state"
                       and event.get("request_id") == request["request_id"]
                       and event.get("state") == "delivered" for event in events)


def test_late_route_does_not_handoff_to_a_rebound_session(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        other_session = create_new(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "do one focused update",
        }
        dispatched = []

        async def normal_dispatch(*args):
            dispatched.append(args)

        monkeypatch.setattr(handler, "_dispatch", normal_dispatch)

        async def semantic_work(_text, _session):
            repl.session = other_session
            return "work_instruction", None

        handler._classify_active_work_message = semantic_work
        assert bridge.finish_execution("completed", ok=True, run_id=old.run_id)
        asyncio.run(handler._route_active_work_message(request, repl, bridge, old))
        assert dispatched == []
        assert not bridge._active_work_followup_batches
        assert any(event.get("code") == "run_ended_during_routing" for event in events)


def test_final_response_continuation_does_not_exceed_original_model_round_budget(tmp_path):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        from server import _build_repl
        repl = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths))
        calls = []

        class OneRoundLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                calls.append(1)
                return LLMResponse("fixture", "final answer", [], "stop", None, {})

        repl.agent.llm = OneRoundLLM()
        repl.agent._work_instruction_checkpoint = lambda phase, *_args: phase == "after_response"
        result = repl.agent._run_parent_tool_loop(
            max_rounds=1, tools=[], model=session.meta.llm_model, segment_start_index=0,
        )
        assert len(calls) == 1
        assert result.finish_reason == "stop"
        assert result.exceeded is False


@pytest.mark.parametrize("route,finish_reason", [("chat", "completed"), ("clarify", "timeout")])
def test_late_chat_and_clarify_routes_stay_no_tools_and_are_not_dropped(tmp_path, monkeypatch, route, finish_reason):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "please explain this status",
        }
        parallel = []
        ordinary = []

        async def capture_parallel(message, routed_repl, routed_bridge, snapshot, *, forced_response=None):
            parallel.append((message, routed_repl, routed_bridge, snapshot.run_id, forced_response))

        async def capture_ordinary(*args, **kwargs):
            ordinary.append((args, kwargs))

        monkeypatch.setattr(handler, "_dispatch_parallel_chat", capture_parallel)
        monkeypatch.setattr(handler, "_dispatch", capture_ordinary)

        async def semantic_route(_text, _session):
            assert bridge.finish_execution(finish_reason, ok=finish_reason == "completed", run_id=old.run_id)
            return route, "router_uncertain" if route == "clarify" else None

        handler._classify_active_work_message = semantic_route

        async def scenario():
            await handler._handle_incoming(request, repl, bridge)
            for _ in range(50):
                if parallel:
                    break
                await asyncio.sleep(0.05)

        asyncio.run(scenario())
        assert len(parallel) == 1
        assert parallel[0][:4] == (request, repl, bridge, old.run_id)
        assert (parallel[0][4] is not None) is (route == "clarify")
        assert ordinary == []
        assert not any(event.get("code") == "run_ended_during_routing" for event in events)


def test_chat_route_waiting_to_start_classification_survives_natural_end(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "what happened?",
        }
        classified = []
        parallel = []

        async def semantic_chat(text, routed_session):
            classified.append((text, routed_session))
            return "chat", None

        async def capture_parallel(message, routed_repl, routed_bridge, snapshot, *, forced_response=None):
            parallel.append((message, routed_repl, routed_bridge, snapshot.run_id, forced_response))

        monkeypatch.setattr(handler, "_dispatch_parallel_chat", capture_parallel)
        handler._classify_active_work_message = semantic_chat

        async def scenario():
            await bridge._active_message_route_lock.acquire()
            task = asyncio.create_task(handler._route_active_work_message(request, repl, bridge, old))
            await asyncio.sleep(0.05)
            assert bridge.finish_execution("completed", ok=True, run_id=old.run_id)
            bridge._active_message_route_lock.release()
            await task
            for _ in range(50):
                if parallel:
                    break
                await asyncio.sleep(0.05)

        asyncio.run(scenario())
        assert classified == [(request["text"], session)]
        assert len(parallel) == 1 and parallel[0][0] == request
        assert parallel[0][4] is None
        assert not any(event.get("code") == "run_ended_during_routing" for event in events)


def test_coordinator_reports_current_message_if_session_changes_before_dispatch(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        other = create_new(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "continue the requested work",
        }

        async def unexpected_dispatch(*_args):
            pytest.fail("session-rebound message must not dispatch")

        monkeypatch.setattr(handler, "_dispatch", unexpected_dispatch)
        assert bridge.finish_execution("timeout", ok=False, run_id=old.run_id)
        original_lock = server.TURN_LOCK

        class RebindingLock:
            async def acquire(self):
                await original_lock.acquire()
                repl.session = other

            def release(self):
                original_lock.release()

        monkeypatch.setattr(server, "TURN_LOCK", RebindingLock())

        async def drain():
            assert handler._handoff_active_work_message_after_end(request, repl, bridge, session, old.run_id)
            for _ in range(50):
                if any(event.get("request_id") == request["request_id"] and event.get("type") == "chat.error"
                       for event in events):
                    break
                await asyncio.sleep(0.05)

        # Handoff admission requires the session still be bound; queue first, then
        # arrange the rebind at the serialized dispatch boundary.
        repl.session = session
        asyncio.run(drain())
        assert any(event.get("request_id") == request["request_id"] and event.get("type") == "chat.error"
                   for event in events)


def test_coordinator_does_not_call_completed_request_unexecuted_after_later_failure(tmp_path, monkeypatch):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        first = {"type": "user.message", "request_id": str(uuid.uuid4()),
                 "session_id": session.conversation_id, "text": "first message"}
        second = {"type": "user.message", "request_id": str(uuid.uuid4()),
                  "session_id": session.conversation_id, "text": "second message"}
        bridge._active_message_request_order[first["request_id"]] = 1
        bridge._active_message_request_order[second["request_id"]] = 2
        dispatches = []

        async def dispatch(message, routed_repl, routed_bridge):
            dispatches.append(message["request_id"])
            if message["request_id"] == first["request_id"]:
                assert routed_bridge.begin_turn(mode="ordinary")
                current = routed_bridge.lifecycle.snapshot()
                assert current is not None
                routed_bridge.finish_execution("completed", ok=True, run_id=current.run_id)
            else:
                raise RuntimeError("synthetic second dispatch failure")

        monkeypatch.setattr(handler, "_dispatch", dispatch)
        assert bridge.finish_execution("timeout", ok=False, run_id=old.run_id)

        async def drain():
            assert handler._handoff_active_work_message_after_end(second, repl, bridge, session, old.run_id)
            assert handler._handoff_active_work_message_after_end(first, repl, bridge, session, old.run_id)
            for _ in range(100):
                if any(event.get("type") == "chat.error" for event in events):
                    break
                await asyncio.sleep(0.05)

        asyncio.run(drain())
        assert dispatches == [first["request_id"], second["request_id"]]
        assert not any(event.get("request_id") == first["request_id"] and event.get("type") == "chat.error"
                       for event in events)
        assert any(event.get("request_id") == second["request_id"] and event.get("type") == "chat.error"
                   for event in events)


def test_late_chat_route_is_not_retargeted_after_session_rebind(tmp_path):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        other = create_new(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "what happened?",
        }
        dispatched = []

        async def semantic_chat(_text, _session):
            repl.session = other
            return "chat", None

        async def capture_parallel(*args, **kwargs):
            dispatched.append((args, kwargs))

        handler._classify_active_work_message = semantic_chat
        handler._dispatch_parallel_chat = capture_parallel
        assert bridge.finish_execution("completed", ok=True, run_id=old.run_id)
        asyncio.run(handler._route_active_work_message(request, repl, bridge, old))
        assert dispatched == []
        assert any(event.get("code") == "run_ended_during_routing"
                   and event.get("request_id") == request["request_id"] for event in events)


def test_explicitly_stopped_run_does_not_handoff_late_chat(tmp_path):
    with temporary_agent_paths() as paths:
        session, events, bridge, repl, handler = _active_fixture(paths)
        old = bridge.lifecycle.snapshot()
        assert old is not None
        request = {
            "type": "user.message", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "text": "what happened?",
        }
        dispatched = []

        async def capture_parallel(*args, **kwargs):
            dispatched.append((args, kwargs))

        handler._dispatch_parallel_chat = capture_parallel
        assert bridge.request_execution_stop(old.run_id)
        asyncio.run(handler._route_active_work_message(request, repl, bridge, old))
        assert dispatched == []
        assert not bridge._active_work_followup_batches
        assert any(event.get("code") == "run_ended_during_routing"
                   and event.get("request_id") == request["request_id"] for event in events)
