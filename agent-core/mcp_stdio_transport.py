"""Minimal, bounded JSON-RPC transport for an explicitly configured MCP stdio server.

This module deliberately does not discover executables, inherit the ambient environment,
interpret shell syntax, or grant authority based on server output.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Sequence


class StdioTransportError(RuntimeError):
    """Transport failure; messages never include child stdout/stderr contents."""


class StdioTimeout(StdioTransportError):
    pass


class StdioCancelled(StdioTransportError):
    pass


class StdioProcessExited(StdioTransportError):
    pass


class StdioProtocolError(StdioTransportError):
    pass


class StdioCleanupError(StdioTransportError):
    pass


class JsonRpcStdioTransport:
    """One owned child process speaking one UTF-8 JSON object per stdout line."""

    _ALWAYS_ALLOWED_ENV = frozenset({"PATH", "SystemRoot", "WINDIR", "TEMP", "TMP"})

    def __init__(self, executable: str, argv: Sequence[str] = (), *,
                 environment: Mapping[str, str] | None = None,
                 environment_allowlist: Sequence[str] = (), max_frame_bytes: int = 1_048_576,
                 shutdown_timeout: float = 2.0, send_timeout: float = 5.0,
                 receive_timeout: float = 30.0, max_queued_frames: int = 32):
        path = Path(executable)
        if not path.is_absolute():
            raise ValueError("executable must be an absolute path")
        if not path.is_file():
            raise ValueError("configured executable does not exist")
        if isinstance(argv, (str, bytes)) or any(not isinstance(a, str) or "\0" in a for a in argv):
            raise ValueError("argv must be a sequence of strings")
        if max_frame_bytes < 2 or shutdown_timeout < 0 or send_timeout <= 0 or receive_timeout <= 0 or max_queued_frames < 1:
            raise ValueError("invalid transport limits")
        allow = self._ALWAYS_ALLOWED_ENV | frozenset(environment_allowlist)
        supplied = dict(environment or {})
        if any(k not in allow or not isinstance(v, str) or "\0" in v for k, v in supplied.items()):
            raise ValueError("environment contains a variable outside the explicit allowlist")
        self._executable = str(path)
        self._argv = list(argv)
        self._environment = supplied
        self._max_frame_bytes = max_frame_bytes
        self._shutdown_timeout = shutdown_timeout
        self._send_timeout = send_timeout
        self._receive_timeout = receive_timeout
        self._max_queued_frames = max_queued_frames
        self._process: subprocess.Popen[bytes] | None = None
        self._frames: queue.Queue[dict[str, Any] | BaseException] = queue.Queue(maxsize=max_queued_frames)
        self._write_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._stdin_close_lock = threading.Lock()
        self._stdin_close_started = False
        self._closing = threading.Event()
        self._failure_lock = threading.Lock()
        self._failure: BaseException | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stdout_thread: threading.Thread | None = None
        self._closed = False

    def start(self) -> None:
        if self._process is not None:
            raise StdioTransportError("transport already started")
        try:
            self._process = subprocess.Popen(
                [self._executable, *self._argv], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
                close_fds=True, env=self._environment,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0),
            )
        except (OSError, ValueError) as exc:
            raise StdioTransportError("could not start configured MCP process") from exc
        self._stdout_thread = threading.Thread(target=self._read_stdout, name="mcp-stdio-out", daemon=True)
        self._stderr_thread = threading.Thread(target=self._drain_stderr, name="mcp-stdio-err", daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def send(self, message: Mapping[str, Any], *, timeout: float | None = None,
             cancel: threading.Event | None = None) -> None:
        if self._closed or self._closing.is_set() or self._process is None or self._process.stdin is None:
            raise StdioTransportError("transport is not open")
        if not isinstance(message, Mapping):
            raise TypeError("JSON-RPC message must be an object")
        try:
            data = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
        except (TypeError, ValueError, UnicodeError) as exc:
            raise StdioProtocolError("message is not standard JSON serializable") from exc
        if len(data) - 1 > self._max_frame_bytes:
            raise StdioProtocolError("outgoing frame exceeds configured limit")
        deadline = time.monotonic() + (self._send_timeout if timeout is None else timeout)
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative")
        acquired = False
        try:
            while not acquired:
                if cancel is not None and cancel.is_set():
                    raise StdioCancelled("send cancelled")
                if self._closing.is_set():
                    raise StdioTransportError("transport is closing")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise StdioTimeout("timed out waiting to send MCP frame")
                acquired = self._write_lock.acquire(timeout=min(remaining, 0.05))
            # Do not perform blocking buffered writes on the caller thread. A blocked writer
            # gets a daemon thread and bounded join; timeout tears down only our child.
            done = threading.Event()
            outcome: list[BaseException | None] = [None]
            def writer() -> None:
                try:
                    assert self._process is not None and self._process.stdin is not None
                    self._process.stdin.write(data)
                    self._process.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    outcome[0] = StdioProcessExited("MCP process input is closed")
                finally:
                    done.set()
            thread = threading.Thread(target=writer, name="mcp-stdio-write", daemon=True)
            thread.start()
            while not done.is_set():
                if cancel is not None and cancel.is_set():
                    self._closing.set()
                    self._stop_owned_process(deadline)
                    raise StdioCancelled("send cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._closing.set()
                    self._stop_owned_process(deadline)
                    raise StdioTimeout("timed out sending MCP frame")
                done.wait(min(remaining, 0.05))
            if outcome[0] is not None:
                raise outcome[0]
        finally:
            if acquired:
                self._write_lock.release()

    def receive(self, *, timeout: float | None = None, cancel: threading.Event | None = None) -> dict[str, Any]:
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative")
        duration = self._receive_timeout if timeout is None else timeout
        deadline = time.monotonic() + duration
        while True:
            if cancel is not None and cancel.is_set():
                raise StdioCancelled("receive cancelled")
            with self._failure_lock:
                if self._failure is not None:
                    raise self._failure
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StdioTimeout("timed out waiting for MCP frame")
            try:
                item = self._frames.get(timeout=min(remaining, 0.05))
            except queue.Empty:
                with self._failure_lock:
                    if self._failure is not None:
                        raise self._failure
                proc = self._process
                if proc is not None and proc.poll() is not None:
                    raise StdioProcessExited("MCP process exited")
                continue
            if isinstance(item, BaseException):
                raise item
            with self._failure_lock:
                if self._failure is not None:
                    raise self._failure
                return item

    def _put_frame(self, item: dict[str, Any] | BaseException) -> bool:
        try:
            self._frames.put_nowait(item)
            return True
        except queue.Full:
            # Fail closed: stale queued frames must not be observable after overflow.
            with self._failure_lock:
                if self._failure is None:
                    self._failure = StdioProtocolError("incoming frame queue exceeded limit")
            self._closing.set()
            self._stop_owned_process(time.monotonic() + self._shutdown_timeout)
            return False

    @staticmethod
    def _reject_json_constant(value: str) -> Any:
        raise ValueError(f"non-standard JSON numeric constant: {value}")

    def _read_stdout(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        stream = self._process.stdout
        frame = bytearray()
        try:
            while True:
                chunk = stream.read(1)
                if not chunk:
                    self._put_frame(StdioProtocolError("unterminated JSON-RPC frame") if frame else StdioProcessExited("MCP process output closed"))
                    return
                if chunk == b"\n":
                    raw = bytes(frame)
                    frame.clear()
                    if raw.endswith(b"\r"):
                        raw = raw[:-1]
                    try:
                        text = raw.decode("utf-8", errors="strict")
                        obj = json.loads(text, parse_constant=self._reject_json_constant)
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        self._put_frame(StdioProtocolError("invalid UTF-8 JSON-RPC frame"))
                        return
                    if not isinstance(obj, dict):
                        self._put_frame(StdioProtocolError("JSON-RPC frame must be an object"))
                        return
                    if not self._put_frame(obj):
                        return
                else:
                    frame.extend(chunk)
                    if len(frame) > self._max_frame_bytes:
                        self._put_frame(StdioProtocolError("incoming frame exceeds configured limit"))
                        return
        except (OSError, ValueError):
            self._put_frame(StdioProcessExited("MCP process output failed"))

    def _drain_stderr(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        try:
            while self._process.stderr.read(8192):
                pass
        except OSError:
            pass

    def _request_stdin_close(self, stream: Any) -> None:
        """Close stdin on a daemon so BufferedWriter locks cannot block cleanup."""
        with self._stdin_close_lock:
            if self._stdin_close_started:
                return
            self._stdin_close_started = True

            def close_stream() -> None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

            threading.Thread(target=close_stream, name="mcp-stdio-in-close", daemon=True).start()

    def _stop_owned_process(self, deadline: float) -> bool:
        proc = self._process
        if proc is None:
            return True
        # A send timeout may have consumed its send deadline; still reserve the
        # configured shutdown window for terminating and reaping our direct child.
        deadline = max(deadline, time.monotonic() + self._shutdown_timeout)
        if proc.stdin is not None:
            self._request_stdin_close(proc.stdin)

        remaining = max(0.0, deadline - time.monotonic())
        graceful_wait = remaining * 0.2
        try:
            proc.wait(timeout=graceful_wait)
            return True
        except subprocess.TimeoutExpired:
            pass

        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        remaining = max(0.0, deadline - time.monotonic())
        terminate_wait = remaining * 0.45
        try:
            proc.wait(timeout=terminate_wait)
            return True
        except subprocess.TimeoutExpired:
            pass

        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        remaining = max(0.0, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
            return True
        except subprocess.TimeoutExpired:
            return False

    def close(self) -> None:
        # Serialize state transition only; never join/close reader-owned streams here.
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._closing.set()
            proc = self._process
        if proc is None:
            return
        deadline = time.monotonic() + self._shutdown_timeout
        cleaned = self._stop_owned_process(deadline)
        # Reader threads own stdout/stderr. They are daemon threads and may remain
        # blocked if a descendant inherited a pipe; cleanup success is defined by
        # reaping the owned direct child, not by waiting on unrelated descendants.
        if not cleaned:
            failure = StdioCleanupError("MCP child cleanup could not be confirmed within deadline")
            with self._failure_lock:
                self._failure = failure
            raise failure

    def __enter__(self) -> "JsonRpcStdioTransport":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
