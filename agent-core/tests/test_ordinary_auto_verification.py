from __future__ import annotations

from agent import Agent
from tests.isolation_helpers import temporary_agent_paths
from tests.test_agent_semantic_intent_routes import _new_session, _response, _ScriptedMainModel
from tools.schema import tool_ok


def _turn(monkeypatch, *, precheck=None, dry_run=False, test_status='passed',
          related=True, text='Fix the broken behavior.', already_fixed=False):
    with temporary_agent_paths(copy_tool_dirs=('common/write_text', 'project/structured_test')) as paths:
        session = _new_session(paths, 'verification', mode='agent')
        session.meta.active_shell = 'project'
        session.meta.project_id = 'demo'
        session.meta.project_root = 'workspace/demo'
        session.save()
        root = paths.workspace / 'demo'
        root.mkdir()
        (root / 'app.py').write_text('old = 0\n', encoding='utf-8')
        if related:
            (root / 'test_app.py').write_text('def test_app(): pass\n', encoding='utf-8')
        write = _response(tool='write_text', arguments={'path': 'workspace/demo/app.py', 'content': 'fixed = 1', 'dry_run': dry_run})
        read = _response(tool='read_file', arguments={'path': 'workspace/demo/app.py'})
        existing = _response(tool='verify_related_changes', arguments={'paths': ['workspace/demo/app.py']})
        check = _response(tool='run_evolved', arguments={
            'tool_name': 'structured_test', 'arguments': {'suite': 'pytest', 'working_dir': 'workspace/demo',
            'extra_args': ['test_app.py']},
        })
        steps = [read, existing] if already_fixed else ([check, write] if precheck == 'before' else
                [write, check] if precheck == 'after' else [write])
        llm = _ScriptedMainModel([*steps, _response(text='Model reply.')])
        agent = Agent.create(session, llm=llm, confirm_fn=lambda *_: 'n')
        executor_calls = []

        def run(name, arguments):
            executor_calls.append((name, arguments))
            if name == 'write_text':
                return tool_ok(name, {'path': 'workspace/demo/app.py', 'dry_run': dry_run})
            if name == 'read_file':
                return tool_ok(name, {'path': 'workspace/demo/app.py', 'content': 'old = 0\n'})
            assert name == 'run_evolved' and arguments['tool_name'] == 'structured_test'
            return tool_ok(name, {'status': test_status, 'exit_code': 0 if test_status == 'passed' else 1,
                                  'failed': [{'test': 'test_app'}] if test_status == 'failed' else []})

        monkeypatch.setattr(agent.executor, 'run', run)
        turn = agent.run_turn(text, spawn_explore=False)
        return turn, executor_calls


def test_fix_runs_only_matching_regression_before_reporting_done(monkeypatch):
    turn, commands = _turn(monkeypatch)
    assert len(commands) == 2
    assert commands[-1][1]['arguments']['working_dir'] == 'workspace/demo'
    assert commands[-1][1]['arguments']['extra_args'][-1] == 'test_app.py'
    assert '定向回归通过' in turn.assistant_text


def test_real_failure_never_inherits_model_success(monkeypatch):
    turn, commands = _turn(monkeypatch, test_status='failed')
    assert len(commands) == 2
    assert '定向回归失败' in turn.assistant_text
    assert 'test_app' in turn.assistant_text


def test_no_safe_match_never_escalates_to_full_suite(monkeypatch):
    turn, commands = _turn(monkeypatch, related=False)
    assert len(commands) == 1
    assert '未运行定向回归' in turn.assistant_text


def test_dry_run_and_user_opt_out_do_not_launch_test(monkeypatch):
    turn, commands = _turn(monkeypatch, dry_run=True)
    assert commands[0][0] == 'write_text' and len(commands) == 1
    assert turn.assistant_text == 'Model reply.'
    for request in ('改好，但这次不要跑测试。', '改好，先不测。', '直接修改，暂时不做测试。'):
        turn, commands = _turn(monkeypatch, text=request)
        assert commands[0][0] == 'write_text' and len(commands) == 1
        assert '未运行定向回归' in turn.assistant_text


def test_only_current_postimage_evidence_avoids_duplicate_run(monkeypatch):
    _, commands = _turn(monkeypatch, precheck='before')
    assert [name for name, _ in commands] == ['run_evolved', 'write_text', 'run_evolved']
    turn, commands = _turn(monkeypatch, precheck='after')
    assert [name for name, _ in commands] == ['write_text', 'run_evolved']
    assert '定向回归通过' in turn.assistant_text


def test_already_correct_can_verify_exact_inspected_path_without_rewriting(monkeypatch):
    turn, commands = _turn(monkeypatch, already_fixed=True)
    assert [name for name, _ in commands] == ['read_file', 'run_evolved']
    assert '定向回归通过' in turn.assistant_text


def test_normal_turn_runs_real_targeted_pytest_and_not_unrelated_tests(monkeypatch):
    from pathlib import Path

    calls = []
    with temporary_agent_paths(copy_tool_dirs=('common/write_text', 'project/structured_test')) as paths:
        monkeypatch.setenv('MY_AGENT_ROOT', str(paths.agent_root))
        monkeypatch.setenv('PYTHONPATH', str(Path(__file__).resolve().parents[1]))
        monkeypatch.setenv('PYTEST_DISABLE_PLUGIN_AUTOLOAD', '1')
        monkeypatch.setenv('PYTHONDONTWRITEBYTECODE', '1')
        monkeypatch.delenv('PYTEST_ADDOPTS', raising=False)
        session = _new_session(paths, 'real-verification', mode='agent')
        session.meta.active_shell = 'project'
        session.meta.project_id = 'demo'
        session.meta.project_root = 'workspace/demo'
        session.save()
        root = paths.workspace / 'demo'
        root.mkdir()
        (root / 'app.py').write_text('answer = 0\n', encoding='utf-8')
        (root / 'test_app.py').write_text(
            'import os, pathlib, runpy\n'
            'def test_app():\n'
            '    assert pathlib.Path.cwd() == pathlib.Path(__file__).parent\n'
            '    assert runpy.run_path("app.py")["answer"] == 42\n'
            '    pathlib.Path("check-ran.txt").write_text("ran")\n', encoding='utf-8',
        )
        (root / 'test_unrelated.py').write_text('def test_should_not_run():\n    assert False\n', encoding='utf-8')
        model = _ScriptedMainModel([
            _response(tool='write_text', arguments={
                'path': 'workspace/demo/app.py', 'content': 'answer = 42\n', 'on_conflict': 'overwrite',
            }), _response(text='Implemented.'),
        ])
        agent = Agent.create(session, llm=model, confirm_fn=lambda *args: calls.append(args) or 'y')
        result = agent.run_turn('Fix the answer.', spawn_explore=False)
        assert '定向回归通过' in result.assistant_text, result.assistant_text
        assert (root / 'check-ran.txt').read_text(encoding='utf-8') == 'ran'
        assert 'test_unrelated.py' not in result.assistant_text


def test_stopping_structured_test_stops_its_child(tmp_path):
    import sys
    import threading
    import time
    from types import SimpleNamespace

    import pytest
    from tools.builtin.run_evolved import _EvolvedCancelledError, execute_evolved_tool

    ready, escaped = tmp_path / 'ready', tmp_path / 'escaped'
    child = f'import time; from pathlib import Path; time.sleep(2); Path({str(escaped)!r}).touch()'
    script = tmp_path / 'main.py'
    script.write_text(
        'import subprocess, sys, time\nfrom pathlib import Path\n'
        f'subprocess.Popen([{sys.executable!r}, "-c", {child!r}], stdin=subprocess.DEVNULL)\n'
        f'Path({str(ready)!r}).touch()\ntime.sleep(20)\n', encoding='utf-8',
    )
    tool = SimpleNamespace(name='structured_test', entry=SimpleNamespace(script_path=script),
                           directory=tmp_path, policy=SimpleNamespace(timeout_sec=6))
    cancel = threading.Event()

    def stop_after_child_spawns():
        deadline = time.monotonic() + 3
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.03)
        cancel.set()

    stopper = threading.Thread(target=stop_after_child_spawns)
    stopper.start()
    with pytest.raises(_EvolvedCancelledError):
        execute_evolved_tool(tool, {}, cancel_event=cancel)
    stopper.join(timeout=4)
    assert ready.exists()
    time.sleep(2.1)
    assert not escaped.exists(), 'pytest process survived cancellation and performed a late write'


def test_noop_verification_rejects_missing_read_and_other_project_paths():
    from ordinary_auto_verification import OrdinaryTurnVerification

    with temporary_agent_paths() as paths:
        state = OrdinaryTurnVerification(paths, 'workspace/demo', 'Fix the existing behavior.', 'test')
        requests = ['workspace/demo/app.py', 'workspace/foreign/app.py']
        for path in requests:
            state.observe('read_file', {'path': path}, tool_ok('read_file', {'path': path, 'exists': path == requests[1]}))
            assert not state.confirmed_read_targets({'paths': [path]})
