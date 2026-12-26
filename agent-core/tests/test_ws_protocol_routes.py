import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ws_inbox import receive_messages
from ws_routes import dispatch_protocol
from server import WsSessionHandler


def test_inbox_rejects_bad_frames_and_accepts_stop_while_turn_is_busy():
    async def scenario():
        entered, stopped, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        errors = []

        async def frames():
            yield b'\xff'
            yield '{'
            yield '[]'
            yield '{"type":"user.message"}'
            await entered.wait()
            yield '{"type":"turn.cancel"}'
            await finished.wait()

        async def dispatch(message):
            if message['type'] == 'user.message':
                entered.set()
                await stopped.wait()
                finished.set()
            elif message['type'] == 'turn.cancel':
                stopped.set()

        await asyncio.wait_for(receive_messages(frames(), dispatch, errors.append), 2)
        assert errors == ['invalid JSON', 'invalid JSON', 'message must be a JSON object']

    asyncio.run(scenario())


@pytest.mark.parametrize('kind,method', [
    ('project.doc.view.read', '_dispatch_project_doc_view'),
    ('project.doc.read', '_dispatch_doc'),
    ('project.state', '_dispatch_project'),
    ('work-card.receipt.continue', '_dispatch_work_card_receipt_continue'),
    ('session.restart_today', '_dispatch_session_control'),
    ('session.refresh', '_dispatch_session_action'),
    ('proposal.reject', '_dispatch_memory'),
    ('file.stage', '_dispatch_files'),
])
def test_specific_route_consumes_request_once(kind, method):
    callback = AsyncMock()
    handler = SimpleNamespace(**{method: callback})
    message, repl, bridge = {'type': kind}, object(), object()
    assert asyncio.run(dispatch_protocol(handler, kind, message, repl, bridge, result_view_lease=None))
    callback.assert_awaited_once_with(message, repl, bridge)


def test_view_lease_and_user_turn_result_survive_dispatch():
    handler = WsSessionHandler(SimpleNamespace(_fixed_code_root=None))
    lease, repl, bridge = object(), object(), object()
    handler._dispatch_work_card_protocol = AsyncMock()
    message = {'type': 'work-card.result.view'}
    asyncio.run(handler._dispatch(message, repl, bridge, result_view_lease=lease))
    handler._dispatch_work_card_protocol.assert_awaited_once_with(message, repl, bridge, result_view_lease=lease)
    result = object()
    handler._dispatch_user_message = AsyncMock(return_value=result)
    assert asyncio.run(handler._dispatch({'type': 'user.message'}, repl, bridge)) is result


def test_unknown_terminal_operation_and_readonly_write_never_reach_handlers(monkeypatch):
    import server
    errors = []
    monkeypatch.setattr(server, 'emit_error', lambda bridge, text: errors.append(text))
    handler = WsSessionHandler(SimpleNamespace(_fixed_code_root=None), managed_readonly_context=object())
    handler._dispatch_terminal = AsyncMock()
    handler._dispatch_work_card_protocol = AsyncMock()
    for kind in ['terminal.unknown', 'work-card.create']:
        asyncio.run(handler._dispatch({'type': kind}, object(), object()))
    handler._dispatch_terminal.assert_not_called()
    handler._dispatch_work_card_protocol.assert_not_called()
    assert errors == ['unknown type: terminal.unknown', 'managed read-only mode rejects work-card protocol']


def test_desktop_chat_contract_matches_backend():
    import subprocess
    script = Path(__file__).resolve().parents[2] / 'scripts' / 'generate_chat_contract.py'
    subprocess.run([sys.executable, str(script), '--check'], check=True)
