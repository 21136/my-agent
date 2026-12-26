import asyncio
import json
from types import SimpleNamespace
import threading
import pytest
from background_tasks import BackgroundTasks
from experiment_learning import TurnObservation, collect, start_one, _read
from paths import AgentPaths


@pytest.fixture
def paths(tmp_path):
    (tmp_path / "evolve").mkdir()
    (tmp_path / "evolve/_index.core.toml").write_text(
        '[[topic]]\nid="workflow"\nname="workflow"\ndescription="scope"\nprompt="workflow.md"\n',
        encoding="utf-8",
    )
    (tmp_path / "data").mkdir()
    return AgentPaths.from_root(tmp_path)


def test_privacy_and_non_actionable_signals(paths):
    obs = TurnObservation()
    for _ in range(12):
        obs.tool(
            "read_file",
            {"path": "private.txt"},
            SimpleNamespace(ok=False, error=SimpleNamespace(code="permission_denied")),
        )
    assert not obs.finish("你又弄错了", False)
    for _ in range(12):
        obs.tool(
            "custom",
            {"path": "private.txt"},
            SimpleNamespace(ok=False, error=SimpleNamespace(code="tool_not_found")),
        )
    assert len(obs.finish("你又弄错了", True)) == 4
    assert not collect(paths, "session", obs, "你又弄错了 private.txt", True)
    ids = collect(paths, "session", obs, "你又弄错了 private.txt", True)
    assert len(ids) == 4
    assert not collect(paths, "session", obs, "你又弄错了 private.txt", True)
    for file in paths.agent_root.rglob("*"):
        if file.is_file():
            assert "private.txt" not in file.read_text(encoding="utf-8")


def test_background_runs_once_without_promotion(paths):
    for _ in range(2):
        collect(paths, "s", TurnObservation(), "又要我手动操作", True)
    calls = []

    def experiment(goal, *, cancelled):
        assert not cancelled()
        calls.append(goal)
        return SimpleNamespace(
            status="published", commit="a" * 40, comparison={"fixed": 1}
        )

    auto = SimpleNamespace(run_experiment=experiment)
    handler = SimpleNamespace(
        paths=paths,
        self_evolution_auto_policy=None,
        self_evolution_auto=auto,
        _new_self_evolution_auto=lambda *a, **kw: auto,
    )
    events = []
    bridge = SimpleNamespace(
        background_tasks=BackgroundTasks(),
        cancel_event=threading.Event(),
        emit=events.append,
    )
    session = SimpleNamespace(conversation_id="s")

    async def run():
        for _ in range(2):
            start_one(handler, bridge, session)
            start_one(handler, bridge, session)
            for i in range(200):
                if not bridge.background_tasks.get("experiment", "s", "automatic"):
                    break
                await asyncio.sleep(0.01)

    asyncio.run(run())
    assert len(calls) == 1 and "manual_intervention" in calls[0]
    row = next(iter(_read(paths).values()))
    assert row["status"] == "published" and row["comparison"]["fixed"] == 1
    assert "审阅" in events[-1]["text"]


def test_unclassified_trace_queued_without_arguments_and_prioritized(paths):
    from experiment_learning import _claim, _settle

    for state in ["settled", "failed", "failed"]:
        obs = TurnObservation(state=state, tokens=123)
        obs.tool("custom", {"input": "PRIVATE"}, SimpleNamespace(ok=True))
        assert collect(paths, "s", obs, "PRIVATE", False) == []
    rows = _read(paths)
    assert len(rows) == 2 and "PRIVATE" not in json.dumps(rows)
    pid, goal, evidence = _claim(paths, "s")
    assert (
        evidence["state"] == "failed"
        and evidence["tokens"] == 123
        and rows[pid]["count"] == 2
    )
    _settle(paths, pid, "no_change")
    assert _claim(paths, "s")[2]["state"] == "settled"
    assert _claim(paths, "s") is None


def test_background_cancellation_latches_until_real_exit(paths):
    from stop_control import StopControl

    for _ in range(2):
        collect(paths, "s", TurnObservation(), "又要我手动操作", True)
    started = threading.Event()
    interrupted = threading.Event()
    release = threading.Event()

    def experiment(goal, *, cancelled):
        started.set()
        assert release.wait(4)
        assert cancelled()
        return SimpleNamespace(status="cancelled", commit=None)

    def factory(bridge, *, session_id, background):
        background.on_cancel(interrupted.set)
        return SimpleNamespace(run_experiment=experiment)

    control = StopControl(paths)
    handler = SimpleNamespace(
        paths=paths,
        stop_control=control,
        self_evolution_auto_policy=True,
        _new_self_evolution_auto=factory,
    )
    bridge = SimpleNamespace(
        background_tasks=BackgroundTasks(),
        cancel_event=threading.Event(),
        emit=lambda _: None,
    )

    async def run():
        session = SimpleNamespace(conversation_id="s")
        start_one(handler, bridge, session)
        assert await asyncio.to_thread(started.wait, 2)
        handle = bridge.background_tasks.get("experiment", "s", "automatic")
        bridge.cancel_event.set()
        assert not handle.cancel_event.is_set()
        handle.cancel()
        bridge.cancel_event.clear()
        assert interrupted.is_set() and handle.cancel_event.is_set()
        assert bridge.background_tasks.live() == (handle,)
        release.set()
        for _ in range(200):
            if not bridge.background_tasks.live():
                break
            await asyncio.sleep(0.01)
        assert handle.state == "cancelled"

    asyncio.run(run())
    assert next(iter(_read(paths).values()))["status"] == "cancelled"
