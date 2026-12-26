from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from websockets.exceptions import ConnectionClosed


async def send_outbox(
    websocket: Any,
    outbox: asyncio.Queue[dict[str, Any] | None],
    bridge: Any | None,
    mark_offer: Callable[[dict[str, Any]], None],
) -> None:
    """Send queued websocket events, preserving work-card offer/ACK ordering."""
    while True:
        event = await outbox.get()
        if event is None:
            break

        if type(event) is dict and event.get("type") == "work-card.present" and bridge is not None:
            # An ACK racing an in-flight send must not precede the durable offer
            # marker. A failed send therefore leaves no offer evidence to ACK.
            async with bridge._work_card_receipt_lock:
                try:
                    await websocket.send(json.dumps(event, ensure_ascii=False))
                except ConnectionClosed:
                    bridge.mark_connection_closed()
                    break
                mark_offer(event)
            continue

        try:
            await websocket.send(json.dumps(event, ensure_ascii=False))
        except ConnectionClosed:
            if bridge is not None:
                bridge.mark_connection_closed()
            break
