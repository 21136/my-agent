"""Natural-language project routing through the real desktop WebSocket/worker path."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import httpx
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import server
from llm_client import LLMResponse
from project_mode import create_project
from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tests.test_project_worker_host import _host, _response


class _NaturalLanguageParent:
    def __init__(self, expected_ids: tuple[str, ...], workers: list[dict]):
        self.expected_ids = expected_ids
        self.workers = workers
        self.calls = 0
        self.description = ""

    def set_cancel_event(self, _event): pass
    def cancel_current_request(self): pass

    def chat(self, messages, *, tools=None, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            tool = next(row["function"] for row in tools
                        if row.get("function", {}).get("name") == "run_project_workers")
            self.description = tool["description"]
            # The model sees the canonical IDs in dispatch guidance, not merely
            # the user's display names or an assumed current-project context.
            assert all(project_id in self.description for project_id in self.expected_ids)
            choices = tool["parameters"]["properties"]["workers"]["items"]["properties"]["project_id"]["enum"]
            assert set(choices) == set(self.expected_ids)
            assert any("主聊天是工作区派工入口" in str(row.get("content")) for row in messages)
            return LLMResponse(model="parent-synthetic", content=None, tool_calls=[{
                "id": "natural-language-dispatch", "type": "function",
                "function": {"name": "run_project_workers",
                             "arguments": json.dumps({"workers": self.workers})},
            }], finish_reason="tool_calls", usage=None, raw={})
        return LLMResponse(model="parent-synthetic", content="派工已返回。",
                           tool_calls=[], finish_reason="stop", usage=None, raw={})


def test_natural_chinese_project_requests_dispatch_canonical_projects_via_real_websocket(monkeypatch):
    cases = [
        ("帮我给 Blue_App 的 NOTES.md 写一段项目简介，参考 PROJECT.md", ("blue-app",)),
        ("把 Blue_App 和 Red_App 的项目简介分别补到各自的 NOTES.md，内容参考对应 PROJECT.md",
         ("blue-app", "red-app")),
    ]
    real_build_repl = server._build_repl
    worker_posts: list[dict] = []
    with temporary_agent_paths(copy_tool_dirs=()) as paths:
        for project_id in ("blue-app", "red-app"):
            create_project(paths, project_id, project_template="light")

        for index, (user_text, project_ids) in enumerate(cases):
            assert "run_project_workers" not in user_text
            workers = [{"project_id": project_id,
                        "task": f"Read PROJECT.md and write a short project introduction to NOTES.md for {project_id}.",
                        "read_targets": ["PROJECT.md"], "write_targets": ["NOTES.md"]}
                       for project_id in project_ids]
            session = create_new(paths, conversation_id=f"natural-project-route-{index}")
            session.meta.turn_mode = "agent"
            session.meta.harness = "desktop"
            session.save()
            parent = _NaturalLanguageParent(project_ids, workers)
            monkeypatch.setattr(server, "resume_desktop_or_create", lambda _paths, s=session: s)
            initial_binding = session.meta.project_id

            def build_repl(bound_session, bound_paths, bridge, *, _parent=parent, **kwargs):
                repl = real_build_repl(bound_session, bound_paths, bridge, **kwargs)
                repl.agent.llm = _parent
                host, _clients = _host(bound_paths, monkeypatch, lambda request: _worker_response(request, worker_posts))
                repl.agent.project_worker_host = host
                return repl

            monkeypatch.setattr(server, "_build_repl", build_repl)
            monkeypatch.setattr(server.WsBridge, "emit_session_state", lambda *_args: None)
            monkeypatch.setattr(server, "emit_corruption_notices", lambda *_args: None)
            monkeypatch.setattr(server, "_emit_pending_work_card_references", lambda *_args: None)
            events = asyncio.run(_send_message(paths, user_text))

            assert parent.calls >= 2
            assert any(event.get("type") == "user.message.persisted" for event in events)
            assert any(event.get("type") == "confirm.request" for event in events)
            assert any(event.get("type") == "turn.start" for event in events)
            assert session.meta.project_id == initial_binding, "worker dispatch must not switch the main session"
            assert len(worker_posts) == sum(len(row[1]) for row in cases[:index + 1])
            tool_result = next(json.loads(message["content"]) for message in session.messages
                               if message.get("role") == "tool"
                               and json.loads(message["content"]).get("tool") == "run_project_workers")
            assert tool_result["ok"] is True, tool_result
            assert {row["project_id"] for row in tool_result["data"]["workers"]} == set(project_ids)


def _worker_response(request: httpx.Request, posts: list[dict]) -> httpx.Response:
    posts.append(json.loads(request.content.decode("utf-8")))
    return _response(request, {"role": "assistant", "content": "Synthetic project intro written.",
                               "tool_calls": []}, "stop")


async def _send_message(paths, user_text: str) -> list[dict]:
    received: list[dict] = []
    async with serve(server.WsSessionHandler(paths).handle, "127.0.0.1", 0) as ws_server:
        port = ws_server.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}") as websocket:
            request_id = str(uuid.uuid4())
            await websocket.send(json.dumps({"type": "user.message", "text": user_text,
                                             "request_id": request_id}))
            deadline = asyncio.get_running_loop().time() + 30
            while asyncio.get_running_loop().time() < deadline:
                event = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
                received.append(event)
                if event.get("type") == "confirm.request":
                    await websocket.send(json.dumps({"type": "confirm.response",
                        "request_id": event["request_id"], "choice": "y"}))
                if event.get("type") == "turn.end" and any(
                        row.get("type") == "turn.start" for row in received):
                    return received
    raise AssertionError("timed out waiting for natural-language worker dispatch")


def test_workspace_matching_and_duplicate_dispatch(monkeypatch):
    from types import SimpleNamespace
    import workspace_dispatch as routing

    monkeypatch.setattr(routing, 'list_projects', lambda _: ['app', 'blue-app', 'red-app', 'private-app'])
    monkeypatch.setattr(routing, 'list_external_bindings', lambda _: {
        'blue-app': SimpleNamespace(external_root='D:/private/蓝色商城'),
        'red-app': SimpleNamespace(external_root='D:/private/红色商城'),
    })
    match = routing.workspace_targets(None, '给蓝色商城和 Blue_App 写介绍')
    assert match.ids == ('blue-app',)
    assert 'private' not in match.guidance()
    assert match.check({'workers': [{'project_id': 'red-app'}]})
    assert not match.check({'workers': [{'project_id': 'blue-app'}]})
    sent = []
    agent = SimpleNamespace(executor=SimpleNamespace(run=lambda name, args: sent.append(args)), _workspace_dispatches=set())
    task = {'project_id': 'blue-app', 'task': '更新', 'read_targets': [], 'write_targets': ['a', 'b']}
    routing.dispatch_once(agent, {'workers': [task]})
    assert not routing.dispatch_once(agent, {'workers': [{**task, 'write_targets': ['b', 'a']}]}).ok
    assert len(sent) == 1
    monkeypatch.setattr(routing, 'list_external_bindings', lambda _: {
        pid: SimpleNamespace(external_root=f'D:/{pid}/商城') for pid in ('blue-app', 'red-app')
    })
    ambiguous = routing.workspace_targets(None, '给商城写简介')
    assert ambiguous.ambiguous and ambiguous.check({'workers': [task]})


def test_new_workspace_assignment_during_another_worker_is_for_parent():
    from tests.test_active_work_multi_project_routing import _active_fixture
    with temporary_agent_paths() as paths:
        session, _, bridge, repl, handler = _active_fixture(paths)
        text = '再给 Red_App 的 NOTES.md 补个说明'
        request_id = str(uuid.uuid4())
        handler._active_project_worker_feedback_candidates = lambda *_: {'blue-app': 'blue-app'}

        async def feedback(*_):
            return 'not_feedback', None, None

        async def route(*_):
            return 'workspace_task', None

        handler._classify_project_worker_feedback = feedback
        handler._classify_active_work_message = route
        asyncio.run(handler._handle_incoming({'type': 'user.message', 'text': text, 'request_id': request_id,
                                              'session_id': session.conversation_id}, repl, bridge))
        instruction = bridge._work_instructions[request_id]
        assert instruction.surface_text == text and instruction.companion_orchestration
        assert 'run_project_workers' in instruction.text and instruction.text.endswith(text)
