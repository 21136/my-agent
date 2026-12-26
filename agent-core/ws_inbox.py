"""Read desktop frames without blocking stop/confirmation behind an active turn."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, Callable, Coroutine
import json
from typing import Any

from sidecar_logging import log_sidecar_exception


async def receive_messages(
    frames: AsyncIterable[str | bytes],
    dispatch: Callable[[dict[str, Any]], Coroutine[Any, Any, Any]],
    reject: Callable[[str], None],
) -> None:
    pending: set[asyncio.Task[Any]] = set()

    def finished(task: asyncio.Task[Any]) -> None:
        pending.discard(task)
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            log_sidecar_exception('websocket message handler failed', exc)

    async for raw in frames:
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            reject('invalid JSON')
            continue
        if not isinstance(message, dict):
            reject('message must be a JSON object')
            continue
        # Session teardown signals the bridge. It must not wait for a model request
        # here, or the cancellation signal could never reach the worker.
        task = asyncio.create_task(dispatch(message))
        pending.add(task)
        task.add_done_callback(finished)
