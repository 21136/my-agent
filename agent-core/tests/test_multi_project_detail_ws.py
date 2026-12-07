"""Server protocol tests: selected-source page requires fresh confirmation."""
from __future__ import annotations
import asyncio
import uuid
from types import SimpleNamespace
from server import WsBridge, WsSessionHandler
from tests.test_multi_project_work_records_overview_api import _fixture


def test_project_page_dispatch_requires_authorization_on_each_page(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id = projects[0][0]
    events = []
    approvals = []
    bridge = WsBridge(emit=events.append, paths=parent.paths)
    bridge.confirm_with_receipt = lambda preview, allow: (approvals.append(preview) or ("y", "receipt"))
    handler = WsSessionHandler(parent.paths)
    repl = SimpleNamespace(session=parent, agent=SimpleNamespace(session=parent))
    async def request(**kwargs):
        request_id = str(uuid.uuid4())
        await handler._handle_incoming({"type": "work-records.project-items.query", "session_id": parent.conversation_id,
            "request_id": request_id, "project_id": project_id, "page_size": 1, **kwargs}, repl, bridge)
        return next(event for event in events if event.get("request_id") == request_id)
    first = asyncio.run(request())
    assert first["status"] == "ok" and first["page"]["project_id"] == project_id
    assert len(approvals) == 1
    bridge.confirm_with_receipt = lambda *_: ("n", "receipt")
    denied = asyncio.run(request())
    assert denied["status"] == "error" and denied["page"] is None
    wrong = asyncio.run(request(cursor="invalid"))
    assert wrong["status"] == "error" and wrong["page"] is None
