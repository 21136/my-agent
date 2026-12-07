"""Local HTTP regressions for SSE completion and interruption handling."""
from __future__ import annotations

import json
import queue as queue_module
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from llm_client import (
    LLMCancelledError, LLMClient, LLMConfig, LLMIncompleteStreamError, LLMResponse, StreamHandlers,
    _SSE_READER_QUEUE_SIZE, _consume_sse_stream,
)


def _sse(value: dict[str, object]) -> bytes:
    return ("data: " + json.dumps(value) + "\n\n").encode()


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class SSETransportReliabilityTests(unittest.TestCase):
    def _run_stream(self, write_body, *, timeout: float = 0.45):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                write_body(self)

            def log_message(self, *_args):
                pass

        server = _Server(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cfg = LLMConfig(api_key="local-test", base_url=f"http://127.0.0.1:{server.server_port}",
                        model="local", model_coding="local", timeout_sec=timeout,
                        context_limit_override=None)
        client = LLMClient(cfg)
        http = httpx.Client(timeout=httpx.Timeout(timeout, connect=timeout))
        try:
            started = time.monotonic()
            response = client._chat_stream(
                http, f"http://127.0.0.1:{server.server_port}/chat", {},
                {"model": "local", "messages": [], "stream": True},
                StreamHandlers(), "local", timeout,
            )
            return response, time.monotonic() - started
        finally:
            http.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)

    def test_chat_passes_effective_timeout_to_http_and_stream_tracker(self):
        from llm_client import StreamIncompleteTracker

        cfg = LLMConfig(api_key="local", base_url="http://localhost", model="local",
                        model_coding="local", timeout_sec=7.0, context_limit_override=None)
        entry = MagicMock()
        entry.id = entry.provider_model = "local"
        entry.resolve_api_key.return_value = "local"
        entry.chat_completions_url.return_value = "http://localhost/chat"
        transport = httpx.MockTransport(lambda request: httpx.Response(
            200, content=b'data: [DONE]\n\n', request=request,
        ))
        for override, expected in ((None, 7.0), (0.25, 0.25), (0.0, 0.0)):
            with self.subTest(override=override):
                with patch("llm_client.get_registry") as registry, \
                     patch("llm_client.make_httpx_client", side_effect=lambda **kw: httpx.Client(
                         transport=transport, timeout=kw["timeout"]
                     )) as make_client, \
                     patch("llm_client.StreamIncompleteTracker", wraps=StreamIncompleteTracker) as tracker:
                    registry.return_value.resolve.return_value = entry
                    kwargs = {} if override is None else {"timeout_sec": override}
                    LLMClient(cfg).chat([], model="local", stream=StreamHandlers(), **kwargs)
                    make_client.assert_called_once_with(timeout=expected)
                    self.assertEqual(tracker.call_args.kwargs["timeout_sec"], expected)

    def test_finished_choice_gets_short_usage_tail_before_silent_socket_returns(self):
        def body(handler):
            handler.wfile.write(_sse({"choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}]}))
            handler.wfile.flush()
            time.sleep(0.25)
            handler.wfile.write(_sse({"choices": [], "usage": {"total_tokens": 7}}))
            handler.wfile.flush()
            time.sleep(0.7)  # provider keeps socket open after usage

        response, elapsed = self._run_stream(body, timeout=1.5)
        self.assertEqual(response.content, "done")
        self.assertEqual(response.usage, {"total_tokens": 7})
        self.assertLess(elapsed, 0.6)

    def test_chat_stream_rechecks_cancellation_after_parser_returns(self):
        class Response:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

        class Client:
            def stream(self, *_args, **_kwargs):
                return Response()

        client = LLMClient(LLMConfig(api_key="local", base_url="http://localhost",
                                     model="local", model_coding="local", timeout_sec=1.0,
                                     context_limit_override=None))
        cancelled = threading.Event()
        client.set_cancel_event(cancelled)

        def complete_then_cancel(*_args, **_kwargs):
            cancelled.set()
            return LLMResponse(model="local", content="complete", tool_calls=[],
                               finish_reason="stop", usage=None, raw={})

        with patch("llm_client._consume_sse_stream", side_effect=complete_then_cancel):
            with self.assertRaises(LLMCancelledError):
                client._chat_stream(Client(), "http://localhost/chat", {}, {}, StreamHandlers(), "local", 1.0)

    def test_eof_after_visible_content_raises_dedicated_incomplete_error(self):
        def body(handler):
            handler.wfile.write(_sse({"choices": [{"delta": {"content": "partial"}, "finish_reason": None}]}))
            handler.wfile.flush()

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            self._run_stream(body)
        self.assertEqual(caught.exception.reason, "eof")

    def test_timeout_before_any_visible_output_remains_transport_timeout(self):
        def body(handler):
            time.sleep(0.7)

        with self.assertRaises(httpx.TimeoutException):
            self._run_stream(body, timeout=0.2)

    def test_eof_with_partial_tool_call_is_protocol_failure(self):
        class Lines:
            def iter_lines(self):
                event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0, "id": "call-1",
                    "function": {"name": "run", "arguments": "{\"x\":"},
                }]}}]}
                yield "data: " + json.dumps(event)

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(caught.exception.reason, "protocol")

    def test_timeout_after_visible_content_raises_dedicated_incomplete_error(self):
        def body(handler):
            handler.wfile.write(_sse({"choices": [{"delta": {"content": "partial"}, "finish_reason": None}]}))
            handler.wfile.flush()
            time.sleep(0.7)

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            self._run_stream(body, timeout=0.2)
        self.assertEqual(caught.exception.reason, "timeout")

    def test_completed_choice_rejects_malformed_tool_arguments(self):
        class Lines:
            def iter_lines(self):
                event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0, "id": "call-1",
                    "function": {"name": "run", "arguments": "{} trailing"},
                }]}, "finish_reason": "tool_calls"}]}
                yield "data: " + json.dumps(event)
                yield "data: [DONE]"

        with self.assertRaises(LLMIncompleteStreamError):
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")

    def test_only_index_zero_can_finish_the_selected_choice(self):
        class Lines:
            def iter_lines(self):
                yield "data: " + json.dumps({"choices": [
                    {"index": 1, "delta": {"content": "other"}, "finish_reason": "stop"},
                    {"index": 0, "delta": {"content": "selected"}, "finish_reason": None},
                ]})
                yield "data: [DONE]"

        response = _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(response.content, "selected")
        self.assertIsNone(response.finish_reason)

    def test_unknown_finish_reason_does_not_start_terminal_tail(self):
        class Lines:
            def iter_lines(self):
                yield 'data: {"choices":[{"index":0,"delta":{"content":"partial"},"finish_reason":"mystery"}]}'
                yield "data: [DONE]"

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(caught.exception.reason, "protocol")

    def test_non_tool_terminal_reasons_never_dispatch_partial_tool_calls(self):
        for reason in ("length", "content_filter"):
            with self.subTest(reason=reason):
                class Lines:
                    def iter_lines(self):
                        event = {"choices": [{"index": 0, "delta": {"tool_calls": [{
                            "index": 0, "id": "c1", "type": "function",
                            "function": {"name": "run", "arguments": "{}"},
                        }]}, "finish_reason": reason}]}
                        yield "data: " + json.dumps(event)
                        yield "data: [DONE]"

                with self.assertRaises(LLMIncompleteStreamError):
                    _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")

    def test_tool_calls_need_tool_terminal_and_complete_identity(self):
        for finish_reason, call in (
            ("stop", {"id": "c1", "type": "function", "function": {"name": "run", "arguments": "{}"}}),
            ("tool_calls", {"id": "", "type": "function", "function": {"name": "run", "arguments": "{}"}}),
            ("tool_calls", {"id": "c1", "type": "custom", "function": {"name": "run", "arguments": "{}"}}),
            ("tool_calls", {"id": "c1", "type": "function", "function": {"name": "", "arguments": "{}"}}),
        ):
            with self.subTest(finish_reason=finish_reason, call=call):
                class Lines:
                    def iter_lines(self):
                        event = {"choices": [{"index": 0, "delta": {"tool_calls": [
                            {"index": 0, **call},
                        ]}, "finish_reason": finish_reason}]}
                        yield "data: " + json.dumps(event)
                        yield "data: [DONE]"

                with self.assertRaises(LLMIncompleteStreamError):
                    _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")

    def test_tool_call_after_selected_terminal_is_rejected(self):
        class Lines:
            def iter_lines(self):
                yield 'data: {"choices":[{"index":0,"delta":{"content":"done"},"finish_reason":"stop"}]}'
                yield 'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"run","arguments":"{}"}}]}}]}'

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(caught.exception.reason, "protocol")

    def test_message_tool_call_after_selected_terminal_is_rejected(self):
        class Lines:
            def iter_lines(self):
                yield 'data: {"choices":[{"index":0,"delta":{"content":"done"},"finish_reason":"stop"}]}'
                yield 'data: {"choices":[{"index":0,"message":{"tool_calls":[{"id":"c1","type":"function","function":{"name":"run","arguments":"{}"}}]}}]}'

        with self.assertRaises(LLMIncompleteStreamError):
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")

    def test_consistency_error_after_visible_text_is_not_retryable_api_error(self):
        class Lines:
            def iter_lines(self):
                yield 'data: {"choices":[{"index":0,"delta":{"content":"already shown","tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"run","arguments":"{\"a\":1}"}}]}}]}'
                yield 'data: {"choices":[{"index":0,"message":{"tool_calls":[{"id":"other","type":"function","function":{"name":"run","arguments":"{\"a\":1}"}}]},"finish_reason":"tool_calls"}]}'

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(caught.exception.reason, "protocol")

    def test_provider_error_echo_after_visible_text_is_not_retryable_api_error(self):
        class Lines:
            def iter_lines(self):
                yield 'data: {"choices":[{"index":0,"delta":{"content":"Expecting value: invalid payload"},"finish_reason":"stop"}]}'

        with self.assertRaises(LLMIncompleteStreamError) as caught:
            _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(caught.exception.reason, "protocol")

    def test_reader_queue_is_bounded_and_stopped_when_terminal_returns(self):
        queue_type = queue_module.Queue

        class TrackingQueue(queue_type):
            last_instance = None

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.maximum_size = 0
                type(self).last_instance = self

            def put(self, item, *args, **kwargs):
                result = super().put(item, *args, **kwargs)
                self.maximum_size = max(self.maximum_size, self.qsize())
                return result

        class Endless:
            closed = False
            emitted = 0

            def iter_lines(self):
                while not self.closed:
                    self.emitted += 1
                    yield 'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}' if self.emitted == 1 else ": keepalive"

            def close(self):
                self.closed = True

        response = Endless()
        started = time.monotonic()
        with patch("llm_client.queue.Queue", TrackingQueue):
            result = _consume_sse_stream(
                response,
                handlers=StreamHandlers(on_content_delta=lambda _text: time.sleep(0.05)),
                fallback_model="local",
            )
        elapsed = time.monotonic() - started
        self.assertEqual(result.content, "ok")
        self.assertTrue(response.closed)
        self.assertLess(elapsed, 0.8)
        self.assertLessEqual(TrackingQueue.last_instance.maximum_size, _SSE_READER_QUEUE_SIZE)

    def test_cancellation_is_checked_while_reader_is_idle(self):
        cancel = threading.Event()
        release = threading.Event()

        class Blocked:
            closed = False

            def iter_lines(self):
                release.wait(1.0)
                if False:
                    yield ""

            def close(self):
                self.closed = True
                release.set()

        response = Blocked()
        threading.Timer(0.08, cancel.set).start()
        started = time.monotonic()
        from llm_client import LLMCancelledError
        with self.assertRaises(LLMCancelledError):
            _consume_sse_stream(response, handlers=StreamHandlers(), fallback_model="local", cancel_event=cancel)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(response.closed)

    def test_postterminal_malformed_usage_tail_is_ignored(self):
        class Lines:
            def iter_lines(self):
                yield 'data: {"choices":[{"index":0,"delta":{"content":"completed"},"finish_reason":"stop"}]}'
                yield "data: {malformed terminal tail"

        response = _consume_sse_stream(Lines(), handlers=StreamHandlers(), fallback_model="local")
        self.assertEqual(response.content, "completed")
        self.assertEqual(response.finish_reason, "stop")

    def test_finished_choice_returns_without_done_when_tail_is_silent(self):
        def body(handler):
            handler.wfile.write(_sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}))
            handler.wfile.flush()
            time.sleep(0.7)

        response, elapsed = self._run_stream(body, timeout=1.5)
        self.assertEqual(response.content, "ok")
        self.assertLess(elapsed, 0.6)


if __name__ == "__main__":
    unittest.main()
