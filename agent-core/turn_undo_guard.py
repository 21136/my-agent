"""A per-call undo precondition, propagated to the executor via asyncio.to_thread."""
from contextvars import ContextVar
from typing import Callable

undo_precondition: ContextVar[Callable[[], bool] | None] = ContextVar('undo_precondition', default=None)
