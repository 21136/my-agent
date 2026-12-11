from __future__ import annotations

import sys
import asyncio
import json
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from project_worker_feedback import resolve_feedback_target
import llm_client
import llm_role_model_preferences
from llm_client import LLMResponse
from server import WsSessionHandler
from session import create_new
from tests.isolation_helpers import temporary_agent_paths

class _SemanticRouterFixture:
    decision_by_text = {}
    last_messages = None

    def __init__(self, *, paths=None):
        self.paths = paths

    def chat(self, messages, **kwargs):
        type(self).last_messages = messages
        assert kwargs["tools"] == []
        return LLMResponse("fixture", json.dumps(type(self).decision_by_text[messages[-1]["content"]]), [], "stop", None, {})


def test_feedback_target_requires_high_confidence_exact_active_mapped_project():
    candidates = {"alpha": "Alpha", "beta": "Beta"}
    assert resolve_feedback_target(
        {"route": "project_worker_feedback", "confidence": "high", "project_id": "alpha"},
        mapped_project_ids={"alpha", "beta"}, active_project_ids={"alpha", "beta"},
    ) == ("alpha", None)


def test_feedback_target_fails_closed_for_ambiguous_or_unmapped_or_inactive_project():
    candidates = {"alpha": "Alpha", "beta": "Beta"}
    for decision, active in [
        ({"route": "project_worker_feedback", "confidence": "low", "project_id": "alpha"}, {"alpha"}),
        ({"route": "project_worker_feedback", "confidence": "high", "project_id": "ambiguous"}, {"alpha", "beta"}),
        ({"route": "project_worker_feedback", "confidence": "high", "project_id": "beta"}, {"alpha"}),
    ]:
        project_id, reason = resolve_feedback_target(
            decision, mapped_project_ids=set(candidates), active_project_ids=active,
        )
        assert project_id is None
        assert reason in {"router_uncertain", "project_ambiguous", "project_not_authorized_or_active"}


def test_non_feedback_decision_preserves_existing_routes():
    assert resolve_feedback_target(
        {"route": "work_instruction", "confidence": "high"},
        mapped_project_ids={"alpha"}, active_project_ids={"alpha"},
    ) == (None, None)


def test_project_worker_feedback_classifier_resolves_exact_semantic_candidate_without_real_model(monkeypatch):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        monkeypatch.setattr(llm_client, "LLMClient", _SemanticRouterFixture)
        monkeypatch.setattr(llm_role_model_preferences, "load_role_model_preferences", lambda _paths: {"main": "fixture-model"})
        _SemanticRouterFixture.decision_by_text = {
            "The notes from Beta look inconsistent": {
                "route": "feedback", "confidence": "high", "project_id": "beta",
            },
        }
        handler = WsSessionHandler(paths)
        result = asyncio.run(handler._classify_project_worker_feedback(
            "The notes from Beta look inconsistent", session, {"alpha": "Alpha", "beta": "Beta"},
        ))
        assert result == ("feedback", None, "beta")
        prompt = _SemanticRouterFixture.last_messages[0]["content"]
        assert '"project_id": "alpha"' in prompt and '"project_id": "beta"' in prompt
        assert "Never use keyword rules" in prompt


def test_feedback_resolution_rejects_unmapped_and_multiple_reservations_fail_at_host_boundary():
    assert resolve_feedback_target(
        {"route": "project_worker_feedback", "confidence": "high", "project_id": "alpha"},
        mapped_project_ids={"beta"}, active_project_ids={"alpha"},
    ) == (None, "project_not_authorized_or_active")
def test_pending_host_reservations_are_semantic_candidates_without_changing_active_query(monkeypatch):
    from paths import write_agent_state_payload
    from types import SimpleNamespace
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        project_root = paths.workspace / "beta"
        project_root.mkdir(parents=True)
        (project_root / "PROJECT.md").write_text("# Beta Work\n", encoding="utf-8")
        write_agent_state_payload(paths, {"project_sessions": {"beta": session.conversation_id}})
        class Host:
            def live_instruction_candidates(self, candidate_session, *, run_id):
                assert candidate_session is session and run_id == "parent-run"
                return ({"project_id": "beta", "state": "pending", "task_id": "waiting"},)
            def enqueue_live_instruction(self, *_args, **_kwargs):
                return {"state": "queued"}
            def active_writing_project_ids(self, _conversation_id):
                return frozenset()
        repl = SimpleNamespace(agent=SimpleNamespace(project_worker_host=Host()))
        labels = WsSessionHandler(paths)._active_project_worker_feedback_candidates(session, repl, "parent-run")
        assert labels == {"beta": "Beta Work"}

def test_pending_worker_feedback_routes_on_parent_run_persists_and_emits_delivery_stages():
    from types import SimpleNamespace
    from uuid import uuid4
    from paths import write_agent_state_payload
    from server import WsBridge
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        (paths.workspace / "beta").mkdir(parents=True)
        (paths.workspace / "beta" / "PROJECT.md").write_text("# Beta", encoding="utf-8")
        write_agent_state_payload(paths, {"project_sessions": {"beta": session.conversation_id}})
        events = []
        bridge = WsBridge(emit=events.append, paths=paths)
        assert bridge.begin_turn(mode="ordinary")
        bridge._turn_busy.set()
        bridge.lifecycle_conversation_id = session.conversation_id
        snapshot = bridge.lifecycle.snapshot()
        calls = []
        class Host:
            def live_instruction_candidates(self, bound_session, *, run_id):
                assert bound_session is session and run_id == snapshot.run_id
                return ({"project_id": "beta", "state": "pending", "task_id": "third"},)
            def enqueue_live_instruction(self, bound_session, *, run_id, project_id, request_id, text, on_state):
                calls.append((bound_session, run_id, project_id, request_id, text))
                on_state("queued", "accepted")
                on_state("in_worker_request", "included_in_model_request")
                return {"state": "queued", "reason": "accepted"}
        repl = SimpleNamespace(session=session, agent=SimpleNamespace(project_worker_host=Host()))
        handler = WsSessionHandler(paths)
        async def route(*_args): return ("feedback", None, "beta")
        handler._classify_project_worker_feedback = route
        request_id = str(uuid4())
        asyncio.run(handler._route_active_work_message_locked({
            "type": "user.message", "request_id": request_id,
            "session_id": session.conversation_id, "text": "Beta 的进度说明不清楚",
        }, repl, bridge, snapshot))
        assert calls == [(session, snapshot.run_id, "beta", request_id, "Beta 的进度说明不清楚")]
        assert session.messages[-1]["content"] == "Beta 的进度说明不清楚"
        assert any(event.get("type") == "user.message.persisted" and event.get("request_id") == request_id for event in events)
        states = [event["state"] for event in events if event.get("type") == "project.worker.feedback.state"]
        assert states == ["queued", "in_worker_request"]
        assert all("已执行" not in event.get("message", "") for event in events)
