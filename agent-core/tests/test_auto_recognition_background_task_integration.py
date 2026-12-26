from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_server_auto_recognition_ws_chain_focused import harness


def test_confirmation_does_not_hold_auto_recognition_background_slot(tmp_path, monkeypatch):
    class Provider:
        paths = None

        def chat(self, messages, **kwargs):
            return '{"action":"record","kind":"requirement","title":"item",' \
                   '"requirement":"deliverable","scope":"independent","item_id":null}'

    session, _, held, _, wait, begin, message, finish = harness(tmp_path, monkeypatch, Provider())

    async def run():
        ws, task = await begin()
        first_id = await message(ws, 'first task')
        first = await wait(ws, lambda e: e.get('type') == 'confirm.request'
                           and e.get('confirm_kind') == 'work_record_post_turn')

        # Leave local confirmation unanswered; the second recognition must still start.
        second_id = await message(ws, 'second task')
        second = await wait(ws, lambda e: e.get('type') == 'confirm.request'
                            and e.get('confirm_kind') == 'work_record_post_turn'
                            and e.get('request_id') != first['request_id'])
        first_candidate = first['work_record_candidate']
        second_candidate = second['work_record_candidate']
        assert first_candidate['request_id'] == first_id
        assert second_candidate['request_id'] == second_id
        manager = held['bridge'].background_tasks
        assert manager.get('auto_recognition', session.conversation_id, first_id) is None
        assert manager.get('auto_recognition', session.conversation_id, second_id) is None

        await ws.incoming.put({'type': 'work-record.auto-recognition.set',
                               'session_id': session.conversation_id,
                               'request_id': str(uuid.uuid4()), 'action': 'revoke'})
        await finish(ws, task)

    asyncio.run(run())
