from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import self_evolution_scoped_commit as scoped

pytestmark = pytest.mark.skipif(os.name != "nt", reason="exercises the Windows Git runner")


def test_windows_runner_uses_files_and_preserves_exact_input_and_output(monkeypatch):
    observed = {}

    def fake_run(command, **kwargs):
        observed.update(kwargs)
        observed["command"] = command
        assert kwargs["stdin"] not in (subprocess.PIPE, None)
        assert kwargs["stdout"] is not subprocess.PIPE
        assert kwargs["stderr"] is not subprocess.PIPE
        assert kwargs["stdin"].read() == b"input\x00bytes\r\n"
        kwargs["stdout"].write(b"out\x00\xff")
        kwargs["stderr"].write(b"diagnostic\xff")
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(scoped.subprocess, "run", fake_run)
    result = scoped._run_windows_bounded(
        ["git.exe", "status"], input_bytes=b"input\x00bytes\r\n", env={"K": "V"}, timeout=2.5,
    )

    assert result.returncode == 3
    assert result.stdout == b"out\x00\xff"
    assert result.stderr == b"diagnostic\xff"
    assert observed["stdin"].closed
    assert observed["stdout"].closed
    assert observed["stderr"].closed
    assert observed["timeout"] == 2.5
    assert observed["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_windows_runner_uses_devnull_without_input(monkeypatch):
    observed = {}

    def fake_run(command, **kwargs):
        observed.update(kwargs)
        kwargs["stdout"].write(b"ok")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(scoped.subprocess, "run", fake_run)
    result = scoped._run_windows_bounded(["git.exe", "rev-parse"], input_bytes=None,
                                         env={}, timeout=1.0)

    assert observed["stdin"] == subprocess.DEVNULL
    assert result.stdout == b"ok"
    assert result.stderr == b""


def test_windows_runner_preserves_timeout_for_scoped_git_translation(monkeypatch):
    observed = {}

    def fake_run(command, **kwargs):
        observed.update(kwargs)
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["stdout"] is not subprocess.PIPE
        assert kwargs["stderr"] is not subprocess.PIPE
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(scoped.subprocess, "run", fake_run)
    with pytest.raises(subprocess.TimeoutExpired):
        scoped._run_windows_bounded(["git.exe", "status"], input_bytes=None,
                                    env={}, timeout=0.01)

    assert observed["timeout"] == 0.01


def test_windows_git_timeout_becomes_scoped_timeout_error(monkeypatch, tmp_path):
    monkeypatch.setattr(scoped, "_git_executable", lambda: Path("git.exe"))

    def timed_out(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(["git.exe", "rev-parse"], 0.01)

    monkeypatch.setattr(scoped, "_run_windows_bounded", timed_out)
    with pytest.raises(TimeoutError, match="git outcome unknown: rev-parse"):
        scoped._run(tmp_path, ("rev-parse", "HEAD"), timeout=0.01)


def test_windows_runner_fails_closed_when_output_exceeds_capture_bound(monkeypatch):
    monkeypatch.setattr(scoped, "_MAX_GIT_OUTPUT_BYTES", 3)

    def too_much_output(command, **kwargs):
        kwargs["stdout"].write(b"four")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(scoped.subprocess, "run", too_much_output)
    with pytest.raises(ValueError, match="128 MiB scoped-command bound"):
        scoped._run_windows_bounded(["git.exe", "status"], input_bytes=None,
                                    env={}, timeout=1.0)


def test_scoped_git_command_uses_only_exact_root_safe_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(scoped, "_git_executable", lambda: Path("git.exe"))
    observed = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        return subprocess.CompletedProcess(command, 0, stdout=b"ok", stderr=b"")

    monkeypatch.setattr(scoped, "_run_windows_bounded", fake_run)
    assert scoped._run(tmp_path, ("status",)) == b"ok"
    command = observed["command"]
    safe = f"safe.directory={tmp_path.as_posix()}"
    assert command.count(safe) == 1
    assert "safe.directory=*" not in command
    assert command.index("-c") < command.index(safe) < command.index("-C")


def test_check_ignore_git_command_uses_exact_registered_root(monkeypatch, tmp_path):
    command = scoped._git_command(tmp_path, "check-ignore", "-q", "--", "new.txt",
                                  hooks=tmp_path / "empty-hooks", literal_pathspecs=False)
    safe = f"safe.directory={tmp_path.as_posix()}"
    assert command.count(safe) == 1
    assert "safe.directory=*" not in command
    assert "--literal-pathspecs" not in command
    assert command[-4:] == ["check-ignore", "-q", "--", "new.txt"]
