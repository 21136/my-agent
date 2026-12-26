"""Operator stop controls. All bridge membership and admission changes run on the WS loop."""

import asyncio
from contextvars import ContextVar
from contextlib import contextmanager
import threading

_router = ContextVar("stop_router", default=None)


@contextmanager
def routing_scope(bridge, run_id):
    event = threading.Event()
    bridge._routing_requests[event] = (run_id, None)
    token = _router.set((bridge, event))
    try:
        yield
    finally:
        _router.reset(token)
        bridge._routing_requests.pop(event, None)


def track_router(client):
    scope = _router.get()
    if scope:
        bridge, event = scope
        run_id, _ = bridge._routing_requests[event]
        bridge._routing_requests[event] = (run_id, client)
        if hasattr(client, "set_cancel_event"):
            client.set_cancel_event(event)


def routing_cancelled():
    scope = _router.get()
    return scope is not None and scope[1].is_set()


def interrupt_routes(bridge, run_id=None):
    for event, (owner, client) in tuple(bridge._routing_requests.items()):
        if (run_id is None or owner == run_id) and not event.is_set():
            event.set()
            callback = getattr(client, "cancel_current_request", None)
            if callable(callback):
                threading.Thread(target=callback, daemon=True).start()


class StopControl:
    def __init__(self, paths, stable_launcher=False):
        root = paths.agent_root
        if stable_launcher and root.parent.name == ".worktrees":
            root = root.parent.parent
        self.paths = paths
        self._memory_stamp = None
        self._memory_pending = 0
        self.marker = root / "data" / "automatic-experiments.paused"
        self.connections = {}
        self.epoch = 0
        self.stopping = False
        self.local_pause = False
        self._last = None
        self._watch = None

    def paused(self):
        return self.local_pause or self.marker.is_symlink() or self.marker.exists()

    def bind(self, bridge):
        self.connections[id(bridge)] = bridge
        self._last = None
        if self._watch is None or self._watch.done():
            self._watch = asyncio.create_task(self.watch())

    def release(self, bridge):
        if not any(self.count(bridge)):
            self.connections.pop(id(bridge), None)

    @staticmethod
    def count(bridge):
        run = bridge.lifecycle.snapshot()
        foreground = int(
            bridge._turn_busy.is_set()
            or bool(run and run.state in ("queued", "running", "stopping"))
        )
        active = bridge.background_tasks.live()
        with bridge._parallel_chat_lock:
            parallel = len(bridge._parallel_chats)
        with bridge._overview_query_lock:
            overview = int(bridge._active_overview_query is not None)
        extra = sum(not task.done() for task in bridge._post_turn_tasks)
        extra += sum(
            not task.done()
            for task in bridge._active_work_followup_coordinators.values()
        )
        extra += int(bridge._auto_recognition_active is not None)
        with bridge._active_work_route_condition:
            extra += sum(bridge._active_work_routes.values())
        return (
            foreground,
            len(active) + overview + extra,
            sum(t.key.kind == "experiment" for t in active),
            parallel,
        )

    def pending_memories(self):
        # Keep chat chrome count-only; do not fetch personal text into the drawer.
        try:
            from personal_memory import _path, _read
            if self.paths._fixed_code_root or self.paths._managed_readonly_context:
                return 0
            stat = _path(self.paths).stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            if self._memory_stamp != stamp:
                self._memory_pending = sum(r['status']=='pending' for r in _read(self.paths)['items'])
                self._memory_stamp = stamp
            return self._memory_pending
        except (AttributeError, ValueError, OSError, RuntimeError, RecursionError):
            return 0

    def report(self, force=False):
        counts = [0, 0, 0, 0]
        for bridge in self.connections.values():
            for i, n in enumerate(self.count(bridge)):
                counts[i] += n
        if not any(counts):
            self.stopping = False
        event = dict(
            type="control.stop.state",
            paused=self.paused(),
            stopping=self.stopping,
            foreground=counts[0],
            background=counts[1],
            experiments=counts[2],
            parallel=counts[3],
        )
        kinds = [t.key.kind for b in self.connections.values() for t in b.background_tasks.live()]
        event.update(reviews=kinds.count('feedback-review'), learning=kinds.count('memory-learning'),
                     pendingMemories=self.pending_memories())
        if force or event != self._last:
            for bridge in self.connections.values():
                if not bridge._connection_closed.is_set():
                    bridge.emit(event.copy())
            self._last = event

    async def watch(self):
        while self.connections:
            if self.paused():
                self.stop_jobs("experiment")
            for bridge in tuple(self.connections.values()):
                if bridge._connection_closed.is_set():
                    self.release(bridge)
            self.report()
            await asyncio.sleep(0.25 if self.stopping else 0.65)

    def stop_jobs(self, kind=None):
        for bridge in self.connections.values():
            for task in bridge.background_tasks.live():
                if kind is None or task.key.kind == kind or (kind == "experiment" and task.key.kind == "feedback-review"):
                    task.cancel()

    def command(self, bridge, message):
        action = message.get("action")
        if set(message) != {"type", "action"} or action not in (
            "all",
            "pause",
            "resume",
            "experiment",
            "status",
        ):
            return
        if bridge._connection_closed.is_set():
            return
        self.connections[id(bridge)] = bridge
        if action in ("pause", "resume"):
            try:
                if action == "pause":
                    self.local_pause = True
                    self.marker.parent.mkdir(parents=True, exist_ok=True)
                    if not self.marker.exists():
                        self.marker.touch(exist_ok=False)
                else:
                    if self.marker.is_symlink() or (
                        self.marker.exists() and self.marker.stat().st_size
                    ):
                        raise ValueError("invalid pause marker")
                    self.marker.unlink(missing_ok=True)
                self.local_pause = False
            except (OSError, ValueError):
                bridge.emit(
                    {"type": "notice", "text": "实验暂停设置写入失败，请核对权限。"}
                )
        if action == "all":
            self.stopping = True
            self.epoch += 1
            for peer in self.connections.values():
                interrupt_routes(peer)
                peer.invalidate_post_turn()
                peer.cancel_overview_query()
                peer._cancel_parallel_chats()
                run = peer.lifecycle.snapshot()
                if run and run.state in ("queued", "running"):
                    peer.request_execution_stop(run.run_id)
                elif peer._turn_busy.is_set():
                    peer.request_cancel()
            self.stop_jobs()
        elif action in ("pause", "experiment"):
            self.stop_jobs("experiment")
        self.report(True)
