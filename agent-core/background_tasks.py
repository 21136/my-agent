"""Process-local reservations for connection-owned background work."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import threading
from typing import Callable


@dataclass(frozen=True)
class TaskKey:
    kind: str
    session_id: str
    task_id: str


_lock = threading.Lock()
_active: dict[TaskKey, TaskHandle] = {}


def is_active(kind: str, session_id: str, task_id: str) -> bool:
    with _lock:
        return TaskKey(kind, session_id, task_id) in _active


def _interrupt(callback: Callable[[], None]) -> None:
    try:
        callback()
    except Exception:
        logging.getLogger(__name__).exception('Background task cancellation callback failed')


class TaskHandle:
    def __init__(self, owner: BackgroundTasks, key: TaskKey, binding: object):
        self.binding = binding
        self.owner = owner
        self.key = key
        self.cancel_event = threading.Event()
        self.state = 'running'
        self._interrupt: Callable[[], None] | None = None

    def on_cancel(self, callback: Callable[[], None] | None) -> None:
        with _lock:
            if _active.get(self.key) is not self:
                return
            if not self.cancel_event.is_set():
                self._interrupt = callback
                return
        if callback:
            _interrupt(callback)

    def cancel(self) -> bool:
        with _lock:
            if _active.get(self.key) is not self:
                return False
            self.cancel_event.set()
            self.state = 'cancelling'
            callback, self._interrupt = self._interrupt, None
        if callback:
            _interrupt(callback)
        return True

    def finish(self, outcome: str) -> None:
        if outcome not in ('succeeded', 'failed', 'cancelled', 'interrupted'):
            raise ValueError('invalid task outcome')
        with _lock:
            if _active.get(self.key) is not self:
                return
            self.state = outcome
            self._interrupt = None
            del _active[self.key]
            self.owner._history.append((self.key, outcome))


class BackgroundTasks:
    """One owner per connection. Cancellation retains capacity until worker exit."""
    def __init__(self):
        self._closed = False
        self._history = deque(maxlen=128)

    def try_start(self, kind: str, session_id: str, task_id: str, *, limit: int = 1, binding: object = None) -> TaskHandle | None:
        key = TaskKey(kind, session_id, task_id)
        with _lock:
            if self._closed or key in _active:
                return None
            if sum(t.owner is self and k.kind == kind for k, t in _active.items()) >= limit:
                return None
            handle = TaskHandle(self, key, binding)
            _active[key] = handle
            return handle

    def live(self) -> tuple[TaskHandle, ...]:
        with _lock:
            return tuple(t for t in _active.values() if t.owner is self)

    def snapshot(self) -> tuple[tuple[TaskKey, str], ...]:
        """Return recent terminal results and live states without exposing client objects."""
        with _lock:
            return (*self._history, *((k, t.state) for k, t in _active.items() if t.owner is self))

    def get(self, kind: str, session_id: str, task_id: str) -> TaskHandle | None:
        with _lock:
            handle = _active.get(TaskKey(kind, session_id, task_id))
            return handle if handle and handle.owner is self else None

    def cancel_session(self, session_id: str) -> None:
        self._cancel(session_id)

    def close(self) -> None:
        self._cancel(None)

    def _cancel(self, session_id: str | None) -> None:
        with _lock:
            if session_id is None:
                self._closed = True
            tasks = [t for k, t in _active.items() if t.owner is self
                     and (session_id is None or k.session_id == session_id)]
        for task in tasks:
            task.cancel()
