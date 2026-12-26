from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import pytest
from websockets.exceptions import ConnectionClosed

from ws_outbox import send_outbox


class Socket:
    def __init__(self, *, fail: bool = False):
        self.sent: list[dict] = []
        self.fail = fail

    async def send(self, raw: str) -> None:
        if self.fail:
            raise ConnectionClosed(None, None)
        self.sent.append(json.loads(raw))


class Bridge:
    def __init__(self):
        self._work_card_receipt_lock = asyncio.Lock()
        self.closed = False

    def mark_connection_closed(self):
        self.closed = True


def queue(*events):
    result: asyncio.Queue = asyncio.Queue()
    for event in (*events, None):
        result.put_nowait(event)
    return result


def test_send_outbox_sends_ordinary_events_without_offer_marker():
    async def run():
        socket = Socket()
        bridge = Bridge()
        markers = []
        await send_outbox(socket, queue({"type": "ordinary", "text": "你好"}), bridge, markers.append)
        assert socket.sent == [{"type": "ordinary", "text": "你好"}]
        assert markers == []
        assert not bridge.closed

    asyncio.run(run())


def test_send_outbox_marks_card_only_after_successful_send_under_ack_lock():
    async def run():
        socket = Socket()
        bridge = Bridge()
        markers = []
        lock_held = []

        def mark(event):
            lock_held.append(bridge._work_card_receipt_lock.locked())
            markers.append(event)

        card = {"type": "work-card.present", "card_id": "card-1", "text": "卡片"}
        await send_outbox(socket, queue(card), bridge, mark)
        assert socket.sent == [card]
        assert markers == [card]
        assert lock_held == [True]

    asyncio.run(run())


def test_send_outbox_marks_connection_closed_and_does_not_mark_failed_card():
    async def run():
        socket = Socket(fail=True)
        bridge = Bridge()
        markers = []
        await send_outbox(
            socket,
            queue({"type": "work-card.present", "card_id": "card-1"}),
            bridge,
            markers.append,
        )
        assert bridge.closed
        assert markers == []
        assert socket.sent == []

    asyncio.run(run())


def test_send_outbox_card_without_bridge_uses_regular_send_path():
    async def run():
        socket = Socket()
        markers = []
        card = {"type": "work-card.present", "card_id": "card-1"}
        await send_outbox(socket, queue(card), None, markers.append)
        assert socket.sent == [card]
        assert markers == []

    asyncio.run(run())


def test_send_outbox_regular_send_failure_marks_bridge_closed():
    async def run():
        socket = Socket(fail=True)
        bridge = Bridge()
        await send_outbox(socket, queue({"type": "ordinary"}), bridge, lambda _event: None)
        assert bridge.closed

    asyncio.run(run())
