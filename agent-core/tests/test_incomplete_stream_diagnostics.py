"""Diagnostics for incomplete SSE streams: logs and persisted host metadata."""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import llm_client
from llm_client import LLMClient, LLMConfig, LLMIncompleteStreamError, StreamHandlers, _consume_sse_stream
from llm_incomplete_stream import host_internal_diag
from llm_request_trace import model_request_scope
from llm_models import ModelEntry


def _sse_line(value: dict[str, object]) -> bytes:
    return ("data: " + json.dumps(value) + "\n\n").encode()


class _StreamServer(ThreadingHTTPServer):
    daemon_threads = True


def _build_client(monkeypatch, *, port: int, timeout_sec: float) -> LLMClient:
    entry = ModelEntry(
        id="diag-fixture",
        name="Fixture",
        vendor="0x567",
        provider_model="fixture-terra",
        api_key="local-test-key",
        base_url=f"http://127.0.0.1:{port}",
        api_key_env="LLM_API_KEY",
        supports_tool_call=True,
    )
    monkeypatch.setattr(llm_client, "get_registry", lambda *_a: SimpleNamespace(
        default_flash_id="diag-fixture", resolve=lambda _id: entry))
    monkeypatch.setattr(logging.getLogger("my_agent.sidecar"), "propagate", True)
    return LLMClient(LLMConfig(
        api_key="local-test-key",
        base_url=f"http://127.0.0.1:{port}",
        model="diag-fixture",
        model_coding="diag-fixture",
        timeout_sec=timeout_sec,
        context_limit_override=None,
    ))


@pytest.fixture
def trace_caplog(caplog):
    caplog.set_level(logging.INFO, logger="my_agent.sidecar")
    return caplog


def _assert_diag_logged(exc: LLMIncompleteStreamError, caplog, *, reason: str):
    assert exc.reason == reason
    assert isinstance(exc.diagnostics, dict)
    assert exc.diagnostics.get("incomplete_reason") == reason
    host = host_internal_diag(exc.diagnostics)
    assert host.get("incomplete_reason") == reason
    text = caplog.text
    assert "event=llm_stream_incomplete" in text
    assert f"incomplete_reason={reason}" in text
    assert "phase=finished" in text and "outcome=stream_incomplete" in text


def _chat_expect_incomplete(client: LLMClient, *, reason: str, caplog) -> LLMIncompleteStreamError:
    with model_request_scope("main", "01234567-89ab-cdef-0123-456789abcdef"):
        with pytest.raises(LLMIncompleteStreamError) as caught:
            client.chat([{"role": "user", "content": "diag"}], stream=StreamHandlers(), reasoning_effort="medium")
    exc = caught.value
    _assert_diag_logged(exc, caplog, reason=reason)
    return exc


def test_eof_incomplete_stream_diagnostics(monkeypatch, trace_caplog):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("X-Request-Id", "req_diag_fixture_001")
            self.end_headers()
            self.wfile.write(_sse_line({"choices": [{"delta": {"content": "partial"}, "finish_reason": None}]}))
            self.wfile.flush()

        def log_message(self, *_args):
            pass

    server = _StreamServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    client = _build_client(monkeypatch, port=port, timeout_sec=0.5)
    try:
        exc = _chat_expect_incomplete(client, reason="eof", caplog=trace_caplog)
        assert exc.diagnostics.get("reader_end") is True
        assert exc.diagnostics.get("done_received") is False
        assert exc.diagnostics.get("content_chars") == len("partial")
    finally:
        server.shutdown()
        thread.join(timeout=1)


def test_timeout_after_visible_output_diagnostics(monkeypatch, trace_caplog):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("X-Request-Id", "req_diag_timeout")
            self.end_headers()
            self.wfile.write(_sse_line({"choices": [{"delta": {"content": "partial"}, "finish_reason": None}]}))
            self.wfile.flush()
            time.sleep(0.7)

        def log_message(self, *_args):
            pass

    server = _StreamServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = _build_client(monkeypatch, port=server.server_port, timeout_sec=0.2)
    try:
        exc = _chat_expect_incomplete(client, reason="timeout", caplog=trace_caplog)
        assert exc.diagnostics.get("cause_type") == "ReadTimeout"
        assert exc.diagnostics.get("last_content_delta_ms") is not None
    finally:
        server.shutdown()
        thread.join(timeout=1)


def test_network_after_visible_output_diagnostics():
    class BrokenStream:
        status_code = 200

        def iter_lines(self):
            yield 'data: {"choices":[{"index":0,"delta":{"content":"partial"},"finish_reason":null}]}'
            raise httpx.RemoteProtocolError("connection reset by peer")

    with pytest.raises(LLMIncompleteStreamError) as caught:
        _consume_sse_stream(
            BrokenStream(),
            handlers=StreamHandlers(),
            fallback_model="local",
            timeout_sec=120.0,
        )
    exc = caught.value
    assert exc.reason == "network"
    assert exc.diagnostics.get("cause_type") == "RemoteProtocolError"
    assert exc.diagnostics.get("reader_end") is False


def test_eof_differs_from_network_after_partial():
    class EofStream:
        status_code = 200

        def iter_lines(self):
            yield 'data: {"choices":[{"index":0,"delta":{"content":"partial"},"finish_reason":null}]}'

    with pytest.raises(LLMIncompleteStreamError) as eof_caught:
        _consume_sse_stream(EofStream(), handlers=StreamHandlers(), fallback_model="local", timeout_sec=120.0)
    assert eof_caught.value.reason == "eof"
    assert eof_caught.value.diagnostics.get("reader_end") is True


def test_protocol_unknown_finish_reason_diagnostics():
    class Lines:
        status_code = 200

        def iter_lines(self):
            yield 'data: {"choices":[{"index":0,"delta":{"content":"partial"},"finish_reason":"mystery"}]}'
            yield "data: [DONE]"

    with pytest.raises(LLMIncompleteStreamError) as caught:
        _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local", timeout_sec=120.0)
    exc = caught.value
    assert exc.reason == "protocol"
    assert exc.diagnostics.get("wire_finish_reason") == "mystery"
    assert exc.diagnostics.get("done_received") is False


def test_completed_stream_control_has_no_incomplete_diagnostics(trace_caplog):
    class Lines:
        status_code = 200

        def iter_lines(self):
            yield 'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}'
            yield "data: [DONE]"

    response = _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local", timeout_sec=120.0)
    assert response.content == "ok"
    assert response.finish_reason == "stop"
    assert "llm_stream_incomplete" not in trace_caplog.text