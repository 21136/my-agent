from __future__ import annotations

import asyncio
import shutil
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

CORE = Path(__file__).resolve().parents[1]
ROOT = CORE.parent
sys.path.insert(0, str(CORE))

from paths import AgentPaths
from session import SessionMeta
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry
from turn_file_history import (
    TurnFileHistoryError,
    begin_turn,
    bound_internal_project_root,
    check_undo_target,
    detach_turn,
    list_diff,
    persist_turn,
)


def make_agent(tmp_path: Path):
    agent_root = tmp_path / "agent"
    shutil.copytree(ROOT / "evolve", agent_root / "evolve")
    (agent_root / "workspace" / "demo").mkdir(parents=True)
    (agent_root / "data" / "sessions" / "session-1").mkdir(parents=True)
    paths = AgentPaths.from_root(agent_root)
    sid_dir = paths.data / "sessions" / "session-1"
    executor_session = ExecutorSession(
        session_dir=sid_dir,
        active_shell="project",
        project_id="demo",
        project_root="workspace/demo",
        turn_mode="agent",
    )
    executor = ToolExecutor(
        registry=ToolRegistry.load(paths), session=executor_session,
        confirm_fn=lambda _preview, _all: "y",
    )
    session = SimpleNamespace(
        conversation_id="session-1", session_dir=sid_dir,
        meta=SessionMeta(active_shell="project", project_id="demo", project_root="workspace/demo"),
        paths=paths,
    )
    # ExecutorSession follows the live bound Session's project fields.
    agent = SimpleNamespace(session=session, executor=executor)
    return paths, session, agent, executor


def test_only_actual_authorized_tool_targets_are_tracked_and_real_handler_undoes(tmp_path, monkeypatch):
    from ws_api_handlers import WsApiHandlers

    monkeypatch.setenv("PYTHONPATH", str(CORE))
    paths, session, agent, executor = make_agent(tmp_path)
    root = paths.workspace / "demo"
    target = root / "note.txt"
    target.write_bytes(b"original\r\n")
    (root / "secret.env").write_text("untouched-secret\n", encoding="utf-8")
    session_id = session.conversation_id
    turn_id = str(uuid.uuid4())

    async def write_and_read_diff():
        capture = begin_turn(session.session_dir, turn_id, root)
        result = await asyncio.to_thread(executor.run, "run_evolved", {
            "tool_name": "write_text", "arguments": {
                "path": "workspace/demo/note.txt", "content": "changed\n", "on_conflict": "overwrite",
            },
        })
        assert result.ok, result.error
        # A concurrent/unrelated direct edit must not be inferred as part of this turn.
        (root / "secret.env").write_text("user-edit\n", encoding="utf-8")
        detach_turn(capture)  # Reset only in the task which installed the context.
        await asyncio.to_thread(persist_turn, capture)

        repl = SimpleNamespace(session=session, agent=agent)
        observed = []
        call_threads = []
        original_run = executor.run
        def traced_run(*args, **kwargs):
            call_threads.append(threading.get_ident())
            result = original_run(*args, **kwargs)
            observed.append(result)
            return result
        executor.run = traced_run
        bridge = SimpleNamespace(
            _session_provider=lambda: session,
            _connection_closed=threading.Event(),
            emitted=[],
            emit=lambda event: bridge.emitted.append(event),
        )
        handler = object.__new__(WsApiHandlers)
        handler.paths = paths
        ws_thread = threading.get_ident()
        request_id = str(uuid.uuid4())
        await handler._dispatch_project_turn_file_change({
            "type": "project.turn.diff", "request_id": request_id,
            "session_id": session_id, "turn_id": turn_id,
        }, repl, bridge)
        diff = bridge.emitted[-1]
        assert diff["type"] == "project.turn.diff.result"
        assert [row["path"] for row in diff["files"]] == ["note.txt"]
        assert "+changed" in diff["files"][0]["diff"]

        await handler._dispatch_project_turn_file_change({
            "type": "project.turn.undo", "request_id": str(uuid.uuid4()),
            "session_id": session_id, "turn_id": turn_id, "path": "note.txt", "confirm": True,
        }, repl, bridge)
        undone = bridge.emitted[-1]
        assert undone["ok"] is True and undone["restored"] == ["note.txt"], (repr(undone), [(r.ok, r.error, r.data) for r in observed])
        assert call_threads and all(thread_id != ws_thread for thread_id in call_threads)
        assert target.read_bytes() == b"original\r\n"
        assert (root / "secret.env").read_text(encoding="utf-8") == "user-edit\n"

    asyncio.run(write_and_read_diff())


def test_executor_tool_operation_tracks_patch_and_trash_and_rejects_nonproject_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(CORE))
    paths, session, agent, executor = make_agent(tmp_path)
    root = paths.workspace / "demo"
    target = root / "existing.txt"
    target.write_text("base\n", encoding="utf-8")
    turn_id = str(uuid.uuid4())

    async def run_tool(tool_name: str, args: dict):
        result = await asyncio.to_thread(executor.run, "run_evolved", {
            "tool_name": tool_name, "arguments": args,
        })
        assert result.ok, result.error

    async def run():
        capture = begin_turn(session.session_dir, turn_id, root)
        archived = await asyncio.to_thread(executor.run, "run_evolved", {
            "tool_name": "append_text", "arguments": {
                "path": "workspace/demo/existing.txt", "content": "append", "separator": "",
            },
        })
        assert not archived.ok  # archived tool never runs and must not enter the history.
        await run_tool("patch_file", {"path": "workspace/demo/existing.txt", "find": "base", "replacement": "patch"})
        for name in ("create_file", "append_file"):
            rejected = await asyncio.to_thread(executor.run, "run_evolved", {
                "tool_name": name, "arguments": {"path": "workspace/demo/new.txt", "content": "synthetic"},
            })
            assert not rejected.ok  # host-only tool cannot target workspace/project paths.
        await run_tool("move_to_trash", {"path": "workspace/demo/gone.txt"})
        detach_turn(capture)
        return capture

    (root / "gone.txt").write_text("trash-me", encoding="utf-8")
    capture = asyncio.run(run())
    rows = persist_turn(capture)
    # create_file/append_file are host-only tools in the current catalog and cannot
    # target workspace paths; they must fail rather than leak into another root.
    assert {row["path"] for row in rows} == {"existing.txt", "gone.txt"}
    assert {row["status"] for row in rows} == {"modified", "deleted"}
    saved = __import__("turn_file_history").read_turn(session.session_dir, turn_id)
    assert saved["gone.txt"]["trash_path"]
    assert (root / "gone.txt").exists() is False


def test_project_binding_rejects_external_root_and_context_reset_is_task_local(tmp_path):
    paths, session, _, _ = make_agent(tmp_path)
    assert bound_internal_project_root(paths, session) == paths.workspace / "demo"
    session.meta.project_root = str(tmp_path / "outside")
    try:
        bound_internal_project_root(paths, session)
        assert False
    except TurnFileHistoryError:
        pass



def test_real_handler_deleted_file_undo_restores_text_and_keeps_root_trash(tmp_path, monkeypatch):
    from ws_api_handlers import WsApiHandlers

    monkeypatch.setenv("PYTHONPATH", str(CORE))
    paths, session, agent, executor = make_agent(tmp_path)
    root = paths.workspace / "demo"
    target = root / "deleted.txt"
    target.write_bytes(b"recover me\r\n")
    turn_id = str(uuid.uuid4())

    async def run():
        capture = begin_turn(session.session_dir, turn_id, root)
        moved = await asyncio.to_thread(executor.run, "run_evolved", {
            "tool_name": "move_to_trash", "arguments": {"path": "workspace/demo/deleted.txt"},
        })
        assert moved.ok, moved.error
        assert not target.exists()
        detach_turn(capture)
        await asyncio.to_thread(persist_turn, capture)

        repl = SimpleNamespace(session=session, agent=agent)
        bridge = SimpleNamespace(
            _session_provider=lambda: session, _connection_closed=threading.Event(),
            emitted=[], emit=lambda event: bridge.emitted.append(event),
        )
        handler = object.__new__(WsApiHandlers)
        handler.paths = paths
        await handler._dispatch_project_turn_file_change({
            "type": "project.turn.undo", "request_id": str(uuid.uuid4()),
            "session_id": session.conversation_id, "turn_id": turn_id,
            "path": "deleted.txt", "confirm": True,
        }, repl, bridge)
        receipt = bridge.emitted[-1]
        assert receipt["ok"] is True, receipt
        assert receipt["restored"] == ["deleted.txt"]
        assert target.read_bytes() == b"recover me\r\n"
        trash_path = paths.agent_root / "_trash" / "deleted.txt"
        assert trash_path.read_bytes() == b"recover me\r\n"

    asyncio.run(run())


def test_whole_turn_undo_skips_newer_edits_and_removes_only_its_new_file(tmp_path, monkeypatch):
    from ws_api_handlers import WsApiHandlers
    from ws_routes import dispatch_protocol
    monkeypatch.setenv('PYTHONPATH', str(CORE))
    paths, session, agent, executor = make_agent(tmp_path)
    root = paths.workspace / 'demo'
    turn = str(uuid.uuid4())
    (root / 'edited.txt').write_bytes(b'initial')
    (root / 'restore.txt').write_bytes(b'initial\r\n')
    events = []
    bridge = SimpleNamespace(_session_provider=lambda: session, _connection_closed=threading.Event(), emit=events.append)
    handler = object.__new__(WsApiHandlers)
    handler.paths = paths
    repl = SimpleNamespace(session=session, agent=agent)

    async def scenario():
        capture = begin_turn(session.session_dir, turn, root)
        try:
            for name in ['edited.txt', 'restore.txt', 'added.txt']:
                result = await asyncio.to_thread(executor.run, 'run_evolved', {
                    'tool_name': 'write_text', 'arguments': {
                        'path': f'workspace/demo/{name}', 'content': 'turn', 'on_conflict': 'overwrite',
                    },
                })
                assert result.ok, result.error
        finally:
            detach_turn(capture)
        await asyncio.to_thread(persist_turn, capture)
        (root / 'edited.txt').write_bytes(b'manual edit')
        payload = dict(type='project.turn.undo', request_id=str(uuid.uuid4()), session_id=session.conversation_id,
                       turn_id=turn, confirm=True)
        assert await dispatch_protocol(handler, payload['type'], payload, repl, bridge, result_view_lease=None)
        assert set(events[-1]['restored']) == {'restore.txt', 'added.txt'}, events
        assert events[-1]['conflicts'] == [{'path': 'edited.txt', 'reason': 'changed_since_turn'}]
        assert (root / 'edited.txt').read_bytes() == b'manual edit'
        assert (root / 'restore.txt').read_bytes() == b'initial\r\n'
        assert not (root / 'added.txt').exists()
    asyncio.run(scenario())


def test_tracking_wrapper_does_not_replay_raised_tool_operation(tmp_path):
    paths, session, _agent, _executor = make_agent(tmp_path)
    root = paths.workspace / "demo"
    target = root / "existing.txt"
    target.write_text("before", encoding="utf-8")
    capture = begin_turn(session.session_dir, str(uuid.uuid4()), root)
    calls = []

    def fail_once():
        calls.append(1)
        raise RuntimeError("fixture failure")

    from turn_file_history import record_authorized_write
    try:
        record_authorized_write(paths, "workspace/demo/existing.txt", fail_once)
        assert False
    except RuntimeError as exc:
        assert str(exc) == "fixture failure"
    finally:
        detach_turn(capture)
    assert len(calls) == 1
    assert not capture.files


def test_turn_report_records_only_real_checks_and_flags_stale_evidence(tmp_path):
    import json
    from tools.schema import tool_fail, tool_ok
    from turn_file_history import record_test_result, turn_report, record_authorized_write
    paths, session, _, _ = make_agent(tmp_path)
    root = paths.workspace / 'demo'
    turn = str(uuid.uuid4())
    capture = begin_turn(session.session_dir, turn, root)
    try:
        for command in ('echo pytest', 'pytest --collect-only', 'pytest; echo ok', 'pytest --help'):
            record_test_result('run_command', {'command': command}, tool_ok('run_command', {'exit_code': 0}))
        record_test_result('run_evolved', {'tool_name': 'structured_test', 'arguments': {'dry_run': True}},
                           tool_ok('run_evolved', {'status': 'passed'}))
        record_test_result('run_evolved', {'tool_name': 'run_command', 'arguments': {'command': 'python test_game.py --private hidden-value'}},
                           tool_fail('run_evolved', 'validation_error', 'failed', details={'exit_code': 1, 'stderr': 'hidden-value'}))
        record_test_result('run_command', {'command': 'python test_game.py'}, tool_ok('run_command', {'exit_code': 0, 'stdout': 'hidden-value\n5 passed, 1 skipped'}, duration_ms=23))
        record_test_result('verify_local_web', {}, tool_ok('verify_local_web', {'page_errors': ['hidden-value']}))
        record_test_result('structured_test', {}, tool_ok('structured_test', {'status': 'blocked'}))
        def write():
            (root / 'notes.txt').write_bytes(b'first')
            return tool_ok('write_text', {})
        record_authorized_write(paths, 'workspace/demo/notes.txt', write)
    finally:
        detach_turn(capture)
    persist_turn(capture)
    (root / 'notes.txt').write_bytes(b'changed by user')
    report = turn_report(session.session_dir, turn, root)
    assert [t['status'] for t in report['tests']] == ['failed', 'passed', 'failed', 'unknown']
    assert report['tests'][1]['duration_ms'] == 23
    assert '通过 5 · 跳过 1' in report['tests'][1]['detail']
    assert '之后文件已改变' in report['tests'][1]['detail']
    assert report['conflicts'] == [{'path': 'notes.txt', 'reason': 'changed_since_turn'}]
    assert 'hidden-value' not in json.dumps(report)


def test_test_only_report_via_executor(tmp_path, monkeypatch):
    from tools.schema import tool_ok
    from turn_file_history import turn_report, record_visual_review
    paths, session, _, executor = make_agent(tmp_path)
    root = paths.workspace / 'demo'
    turn = str(uuid.uuid4())
    capture = begin_turn(session.session_dir, turn, root)
    monkeypatch.setattr(executor, '_execute_builtin', lambda *a, **kw: tool_ok('verify_local_web', {'page_errors': []}))
    try:
        result = executor.run('verify_local_web', {'url': 'http://127.0.0.1:8111'})
        assert result.ok, result.error
        record_visual_review(True)
    finally:
        detach_turn(capture)
    persist_turn(capture)
    report = turn_report(session.session_dir, turn, root)
    assert report['tests'][1]['status'] == 'unknown' and '已收到模型反馈' in report['tests'][1]['detail']
    assert not report['files'] and report['tests'][0]['status'] == 'passed'


def test_real_command_report_preserves_failed_then_passed(tmp_path, monkeypatch):
    from turn_file_history import turn_report
    monkeypatch.setenv('PYTHONPATH', str(CORE))
    paths, session, _, executor = make_agent(tmp_path)
    root = paths.workspace / 'demo'
    turn = str(uuid.uuid4())
    capture = begin_turn(session.session_dir, turn, root)
    try:
        for value in (1, 0):
            (root / 'test_sample.py').write_text(f'raise SystemExit({value})', encoding='utf8')
            result = executor.run('run_command', {'working_dir': 'workspace/demo', 'command': 'python test_sample.py'})
            assert result.ok == (value == 0), result.error
    finally:
        detach_turn(capture)
    persist_turn(capture)
    report = turn_report(session.session_dir, turn, root)
    assert [(item['status'], item['exit_code']) for item in report['tests']] == [('failed', 1), ('passed', 0)]
    assert not report['files']
