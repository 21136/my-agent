import threading
from types import SimpleNamespace
from server import WsBridge, WsSessionHandler, _ParallelChatRequest
from tests.isolation_helpers import temporary_agent_paths
from stop_control import StopControl


def command(control, bridge, action):
    control.command(bridge, {"type": "control.stop", "action": action})


def test_global_waits_for_every_worker_and_can_start_again():
    with temporary_agent_paths() as paths:
        events = []
        control = StopControl(paths)
        a, b = [WsBridge(events.append, paths) for _ in range(2)]
        assert a.begin_turn()
        a._turn_busy.set()
        run = a.lifecycle.snapshot().run_id
        interrupted = threading.Event()
        a._auto_interrupt = interrupted.set
        parallel = _ParallelChatRequest("request", run, None)
        b._parallel_chats["request"] = parallel
        job = b.background_tasks.try_start("experiment", "s", "automatic")
        other = b.background_tasks.try_start("diagnostic", "s", "diagnostic")
        overview = b.begin_overview_query("view")
        command(control, b, "status")
        command(control, a, "all")
        assert interrupted.wait(2) and a.cancel_event.is_set()
        assert parallel.cancel_event.is_set() and overview.is_set()
        assert job.cancel_event.is_set() and other.cancel_event.is_set()
        assert events[-1]["stopping"] and events[-1]["background"] == 3
        a._turn_busy.clear()
        a.end_turn()
        a.finish_execution("cancelled", ok=False, run_id=run)
        b.finish_parallel_chat(parallel)
        b.finish_overview_query("view", overview)
        other.finish("cancelled")
        control.report(True)
        assert events[-1]["stopping"] and events[-1]["experiments"] == 1
        job.finish("cancelled")
        control.report(True)
        assert not events[-1]["stopping"] and not events[-1]["foreground"]
        assert (
            a.begin_turn() and not a.cancel_event.is_set() and job.cancel_event.is_set()
        )
        a.end_turn()


def test_pause_persists_and_experiment_stop_does_not_touch_user_turn():
    with temporary_agent_paths() as paths:
        events = []
        bridge = WsBridge(events.append, paths)
        handler = WsSessionHandler(paths)
        assert bridge.begin_turn()
        job = bridge.background_tasks.try_start("experiment", "s", "automatic")
        other = bridge.background_tasks.try_start("diagnostic", "s", "diagnostic")
        try:
            assert handler._dispatch_inline(
                {"type": "control.stop", "action": "pause"}, bridge
            )
            assert job.cancel_event.is_set() and not other.cancel_event.is_set()
            assert StopControl(paths).paused() and not bridge.cancel_event.is_set()
            command(handler.stop_control, bridge, "resume")
            assert not StopControl(paths).paused() and job.cancel_event.is_set()
            job.finish("cancelled")
            job = bridge.background_tasks.try_start("experiment", "s", "automatic")
            assert bridge.request_execution_stop(bridge.lifecycle.snapshot().run_id)
            assert not job.cancel_event.is_set()
            command(handler.stop_control, bridge, "experiment")
            assert job.cancel_event.is_set() and not handler.stop_control.paused()
        finally:
            other.finish("cancelled")
            job.finish("cancelled")
            bridge.end_turn()


def test_stale_stop_and_invalid_action_are_inert():
    with temporary_agent_paths() as paths:
        bridge = WsBridge(lambda e: None, paths)
        control = StopControl(paths)
        assert bridge.begin_turn()
        assert not bridge.request_execution_stop("stale")
        control.command(
            bridge, {"type": "control.stop", "action": "all", "extra": True}
        )
        assert not bridge.cancel_event.is_set() and not control.stopping
        bridge.end_turn()


def test_route_stop_interrupts_only_bound_request():
    from stop_control import routing_scope, track_router, routing_cancelled

    with temporary_agent_paths() as paths:
        bridge = WsBridge(lambda e: None, paths)
        assert bridge.begin_turn()
        run_id = bridge.lifecycle.snapshot().run_id
        stopped = threading.Event()
        with routing_scope(bridge, run_id):
            track_router(SimpleNamespace(cancel_current_request=stopped.set))
            assert not bridge.request_execution_stop("old") and not routing_cancelled()
            assert bridge.request_execution_stop(run_id)
            assert stopped.wait(1) and routing_cancelled()
        assert not bridge._routing_requests
        bridge.end_turn()
