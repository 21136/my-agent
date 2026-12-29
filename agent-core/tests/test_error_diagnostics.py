from __future__ import annotations

import asyncio
import json
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import error_diagnostics
import server
from paths import AgentPaths
from session import Session, SessionMeta


def _session(tmp_path: Path) -> tuple[AgentPaths, Session]:
    root = tmp_path / "agent"
    paths = AgentPaths(root, root / "workspace", root / "data", root / "evolve")
    session_dir = paths.data / "sessions" / "diagnostic-session"
    session_dir.mkdir(parents=True)
    session = Session("diagnostic-session", session_dir, "", SessionMeta(), [], paths)
    return paths, session


def test_store_redacts_secrets_and_restores_incident(tmp_path):
    _, session = _session(tmp_path)
    store = error_diagnostics.DiagnosticStore(session)

    record = store.create(
        origin="provider_error",
        title="模型调用失败",
        summary="api_key=summary-secret",
        event={"type": "error", "message": "token=event-secret"},
        exception=RuntimeError("Bearer bearer-secret"),
    )

    serialized = json.dumps(error_diagnostics.public_diagnostic(store.read(record["diagnostic_id"])), ensure_ascii=False)
    assert "summary-secret" not in serialized
    assert "event-secret" not in serialized
    assert "bearer-secret" not in serialized
    assert store.list()[0]["diagnostic_id"] == record["diagnostic_id"]


def test_diagnostic_tools_reject_traversal_and_credentials(tmp_path):
    paths, session = _session(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data", encoding="utf-8")
    (paths.agent_root / ".env").write_text("API_KEY=do-not-read", encoding="utf-8")
    store = error_diagnostics.DiagnosticStore(session)
    record = store.create(origin="test", summary="failure")
    tools = error_diagnostics.DiagnosticTools(session, paths, store, record["diagnostic_id"])

    traversal = tools.call("read_file", {"root": "source", "path": "../outside.txt"})
    credential = tools.call("read_file", {"root": "source", "path": ".env"})

    assert traversal["ok"] is False
    assert credential["ok"] is False
    assert "do-not-read" not in json.dumps((traversal, credential))


def test_work_record_diagnostic_correlates_request_in_safe_backup(tmp_path):
    paths, session = _session(tmp_path)
    from work_records import WorkRecordStore

    request_id = str(uuid.uuid4())
    work_records = WorkRecordStore(session)
    work_records.create_item_with_requirement(
        title="synthetic item", scope={"kind": "independent"},
        requirement="synthetic requirement", event_id=request_id,
        idempotency_key=f"diagnostic-probe:{request_id}",
    )
    previous = work_records._read()
    work_records._publish({
        "schema_version": previous["schema_version"],
        "conversation_id": session.conversation_id,
        "revision": previous["revision"] + 1,
        "items": [],
    }, previous=previous)

    diagnostic_store = error_diagnostics.DiagnosticStore(session)
    diagnostic = diagnostic_store.create(
        origin="work_record_recognition_or_commit",
        summary="record outcome could not be confirmed",
        event={
            "type": "work-record.post-turn.result",
            "session_id": session.conversation_id,
            "request_id": request_id,
            "outcome": "uncertain",
        },
    )
    tools = error_diagnostics.DiagnosticTools(session, paths, diagnostic_store, diagnostic["diagnostic_id"])

    result = tools.call("inspect_work_records", {})

    assert result["ok"] is True
    assert result["items"] == []
    correlation = result["request_correlation"]
    assert correlation["status"] == "complete"
    assert correlation["current_matches"] == []
    assert correlation["checked"] == 1
    assert correlation["skipped"] == 0
    assert correlation["matching_snapshots"][0]["matches"][0]["event_id"] == request_id


def test_bridge_persists_original_exception_and_surfaces_diagnostic_id(tmp_path):
    paths, session = _session(tmp_path)
    events: list[dict] = []
    bridge = server.WsBridge(emit=events.append, paths=paths)
    bridge._session_provider = lambda: session

    try:
        raise ValueError("underlying test failure")
    except ValueError as exc:
        bridge.emit_diagnostic_event(
            {"type": "error", "session_id": session.conversation_id, "message": "request failed"},
            exception=exc,
            origin="test_dispatch",
        )

    error = next(event for event in events if event.get("type") == "error")
    update = next(event for event in events if event.get("type") == "error-diagnostic.update")
    incident = error_diagnostics.DiagnosticStore(session).read(error["diagnostic_id"])
    assert incident["exception"]["type"] == "ValueError"
    assert "underlying test failure" in incident["exception"]["traceback"]
    assert update["diagnostic"]["diagnostic_id"] == error["diagnostic_id"]
    assert update["diagnostic"]["status"] == "captured"


def test_error_event_waits_for_manual_investigation(tmp_path, monkeypatch):
    paths, session = _session(tmp_path)
    calls: list[dict] = []

    class Entry:
        id = "fixture-model"
        supports_tool_call = True

        @staticmethod
        def resolve_api_key(_paths):
            return "fixture-key"

    class Registry:
        default_flash_id = "fixture-model"
        default_pro_id = "fixture-model"
        models = (Entry(),)

        @staticmethod
        def resolve(model_id):
            return Entry() if model_id == "fixture-model" else None

    class FakeClient:
        def __init__(self, paths=None):
            self.paths = paths
            self.config = SimpleNamespace(timeout_sec=30.0)

        def set_cancel_event(self, _event):
            return None

        def chat(self, messages, **kwargs):
            calls.append({"messages": messages, **kwargs})
            if len(calls) == 1:
                return SimpleNamespace(content="", tool_calls=[{
                    "id": "call-read-evidence",
                    "type": "function",
                    "function": {"name": "read_error_evidence", "arguments": "{}"},
                }])
            return SimpleNamespace(content="用户发起调查并完成。", tool_calls=[])

    monkeypatch.setattr("llm_models.get_registry", lambda _paths: Registry())
    monkeypatch.setattr("llm_routing.resolve_model_id_for_role", lambda *_args, **_kwargs: "fixture-model")
    monkeypatch.setattr("llm_client.LLMClient", FakeClient)

    async def exercise():
        events: list[dict] = []
        bridge = server.WsBridge(emit=events.append, paths=paths)
        bridge._session_provider = lambda: session
        bridge.bind_event_loop(asyncio.get_running_loop())
        bridge.emit({
            "type": "error",
            "session_id": session.conversation_id,
            "message": "synthetic automatic-trigger probe",
        })

        error = next(event for event in events if event.get("type") == "error")
        diagnostic_id = error["diagnostic_id"]
        store = error_diagnostics.DiagnosticStore(session)
        await asyncio.sleep(0)
        assert not calls and store.read(diagnostic_id)["status"] == "captured"
        server.WsSessionHandler(paths)._dispatch_error_diagnostic_command(
            dict(type="error-diagnostic.retry", request_id=str(uuid.uuid4()),
                 diagnostic_id=diagnostic_id, session_id=session.conversation_id),
            SimpleNamespace(session=session), bridge)
        for _ in range(300):
            if store.read(diagnostic_id)["status"] == "completed":
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("the emitted error did not complete its diagnostic investigation")

        assert len(calls) == 2
        assert any(
            event.get("type") == "error-diagnostic.update"
            and event.get("diagnostic", {}).get("status") == "completed"
            for event in events
        )
        assert store.read(diagnostic_id)["report"] == "用户发起调查并完成。"
        assert any(
            row.get("evidence", {}).get("tool") == "read_error_evidence"
            for row in store.read(diagnostic_id)["timeline"]
        )

    asyncio.run(exercise())


def test_host_execution_unauthorized_tool_failure_does_not_trigger_auto_investigation():
    assert not server.WsBridge._is_diagnostic_trigger({
        "type": "tool.end", "tool": "run_command", "ok": False,
        "code": "host_execution_unauthorized",
        "summary": "托管执行未授权，请在设置中开启权限。",
    })
    # Other tool failures still capture evidence for manual investigation.
    assert server.WsBridge._is_diagnostic_trigger({
        "type": "tool.end", "tool": "run_command", "ok": False,
        "code": "command_failed",
    })


def test_follow_up_command_is_bound_to_current_session(tmp_path):
    paths, session = _session(tmp_path)
    store = error_diagnostics.DiagnosticStore(session)
    record = store.create(origin="provider_error", summary="fixture failure")
    events: list[dict] = []
    bridge = server.WsBridge(emit=events.append, paths=paths)
    bridge._session_provider = lambda: session
    scheduled: list[tuple[str, str]] = []

    def schedule(diagnostic_id, *, question=""):
        scheduled.append((diagnostic_id, question))
        return True

    bridge.schedule_diagnostic = schedule
    handler = server.WsSessionHandler(paths)
    request_id = str(uuid.uuid4())
    handler._dispatch_error_diagnostic_command(
        {
            "type": "error-diagnostic.ask",
            "request_id": request_id,
            "diagnostic_id": record["diagnostic_id"],
            "session_id": session.conversation_id,
            "question": "请核对异常堆栈。",
        },
        SimpleNamespace(session=session),
        bridge,
    )

    assert scheduled == [(record["diagnostic_id"], "请核对异常堆栈。")]
    assert store.read(record["diagnostic_id"])["questions"] == ["请核对异常堆栈。"]
    assert events[-1]["type"] == "error-diagnostic.command.result"
    assert events[-1]["state"] == "running"

    handler._dispatch_error_diagnostic_command(
        {
            "type": "error-diagnostic.retry",
            "request_id": str(uuid.uuid4()),
            "diagnostic_id": record["diagnostic_id"],
            "session_id": "another-session",
        },
        SimpleNamespace(session=session),
        bridge,
    )
    assert len(scheduled) == 1
    assert events[-1]["state"] == "rejected"


def test_investigation_uses_model_selected_read_only_tools(tmp_path, monkeypatch):
    paths, session = _session(tmp_path)
    store = error_diagnostics.DiagnosticStore(session)
    record = store.create(origin="provider_error", summary="fixture failure")
    calls: list[dict] = []

    class Entry:
        id = "fixture-model"
        supports_tool_call = True

        @staticmethod
        def resolve_api_key(_paths):
            return "fixture-key"

    class Registry:
        default_flash_id = "fixture-model"
        default_pro_id = "fixture-model"
        models = (Entry(),)

        @staticmethod
        def resolve(model_id):
            return Entry() if model_id == "fixture-model" else None

    class FakeClient:
        def __init__(self, paths=None):
            self.paths = paths
            self.config = SimpleNamespace(timeout_sec=30.0)

        def set_cancel_event(self, _event):
            return None

        def chat(self, messages, **kwargs):
            calls.append({"messages": messages, **kwargs})
            if len(calls) == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[{
                        "id": "call-read-evidence",
                        "type": "function",
                        "function": {"name": "read_error_evidence", "arguments": "{}"},
                    }],
                )
            return SimpleNamespace(content="已根据错误现场核实原因。", tool_calls=[])

    monkeypatch.setattr("llm_models.get_registry", lambda _paths: Registry())
    monkeypatch.setattr("llm_routing.resolve_model_id_for_role", lambda *_args, **_kwargs: "fixture-model")
    monkeypatch.setattr("llm_client.LLMClient", FakeClient)
    events: list[dict] = []

    error_diagnostics.run_investigation(
        session=session,
        paths=paths,
        diagnostic_id=record["diagnostic_id"],
        emit=events.append,
        cancel_event=threading.Event(),
        set_client=lambda _client: None,
    )

    completed = store.read(record["diagnostic_id"])
    assert completed["status"] == "completed"
    assert completed["report"] == "已根据错误现场核实原因。"
    assert len(calls) == 2
    assert calls[0]["model"] == "fixture-model"
    assert calls[0]["tools"]  # the model received read-only investigation tools
    assert any(event.get("type") == "error-diagnostic.update" for event in events)
    assert any(item.get("evidence", {}).get("tool") == "read_error_evidence" for item in completed["timeline"])


def test_retry_without_capacity_preserves_previous_result(tmp_path):
    paths, session = _session(tmp_path)
    store = error_diagnostics.DiagnosticStore(session)
    key = store.create(origin='fixture', summary='retry')['diagnostic_id']
    before = store.update(key, status='completed', report='previous')
    events = []
    bridge = server.WsBridge(emit=events.append, paths=paths)
    bridge._session_provider = lambda: session

    async def scenario():
        bridge.bind_event_loop(asyncio.get_running_loop())
        blocker = bridge.background_tasks.try_start('diagnostic', session.conversation_id, 'other')
        try:
            server.WsSessionHandler(paths)._dispatch_error_diagnostic_command(
                dict(type='error-diagnostic.ask', request_id=str(uuid.uuid4()), diagnostic_id=key,
                     session_id=session.conversation_id, question='more?'), SimpleNamespace(session=session), bridge)
            assert events[-1]['state'] == 'unavailable'
            assert store.read(key) == before
        finally:
            blocker.finish('succeeded')

    asyncio.run(scenario())


def test_disconnect_before_dispatch_releases_reservation(tmp_path):
    paths, session = _session(tmp_path)
    store = error_diagnostics.DiagnosticStore(session)
    key = store.create(origin='fixture', summary='disconnect')['diagnostic_id']
    bridge = server.WsBridge(emit=lambda event: None, paths=paths)
    bridge._session_provider = lambda: session

    async def scenario():
        bridge.bind_event_loop(asyncio.get_running_loop())
        assert bridge.schedule_diagnostic(key)
        assert not bridge.schedule_diagnostic(key)
        bridge.mark_connection_closed()
        await asyncio.sleep(0)
        assert store.read(key)['status'] == 'cancelled'
        assert bridge.background_tasks.get('diagnostic', session.conversation_id, key) is None

    asyncio.run(scenario())
