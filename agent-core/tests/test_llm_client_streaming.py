from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import httpx
import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from llm_client import LLMApiError, LLMCancelledError, StreamHandlers, _consume_sse_stream


def _sse_response(*events: dict) -> httpx.Response:
    lines = [f"data: {json.dumps(event)}" for event in events]
    lines.append("data: [DONE]")
    return httpx.Response(200, text="\n\n".join(lines) + "\n\n")


def test_message_only_sse_returns_content_and_tool_calls_and_notifies_content() -> None:
    content_deltas: list[str] = []
    call = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "lookup", "arguments": '{"query":"weather"}'},
    }
    response = _consume_sse_stream(
        _sse_response({"choices": [{"message": {
            "role": "assistant", "content": "The forecast is sunny.", "tool_calls": [call],
        }, "finish_reason": "tool_calls"}]}),
        handlers=StreamHandlers(on_content_delta=content_deltas.append),
        fallback_model="test-model",
    )

    assert response.content == "The forecast is sunny."
    assert response.tool_calls == [call]
    assert content_deltas == ["The forecast is sunny."]
    assert response.finish_reason == "tool_calls"


def test_delta_then_full_message_only_emits_missing_content_tail_and_one_tool_call() -> None:
    content_deltas: list[str] = []
    call_prefix = {
        "index": 0,
        "id": "call-1",
        "type": "function",
        "function": {"name": "lookup", "arguments": '{"query":'},
    }
    call_suffix = {
        "index": 0,
        "function": {"arguments": '"weather"}'},
    }
    full_call = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "lookup", "arguments": '{"query":"weather"}'},
    }
    response = _consume_sse_stream(
        _sse_response(
            {"choices": [{"delta": {"content": "The forecast ", "tool_calls": [call_prefix]}}]},
            {"choices": [{
                "delta": {"content": "is sunny.", "tool_calls": [call_suffix]},
                "message": {
                    "role": "assistant", "content": "The forecast is sunny.", "tool_calls": [full_call],
                },
                "finish_reason": "tool_calls",
            }]},
        ),
        handlers=StreamHandlers(on_content_delta=content_deltas.append),
        fallback_model="test-model",
    )

    assert response.content == "The forecast is sunny."
    assert content_deltas == ["The forecast ", "is sunny."]
    assert response.tool_calls == [
        {"id": "call-1", "type": "function",
         "function": {"name": "lookup", "arguments": '{"query":"weather"}'}}
    ]


def test_fragmented_delta_content_and_tool_arguments_remain_assembled() -> None:
    content_deltas: list[str] = []
    response = _consume_sse_stream(
        _sse_response(
            {"choices": [{"delta": {"content": "hel", "tool_calls": [
                {"index": 0, "id": "call-2", "function": {"name": "run", "arguments": '{"x":'}},
            ]}}]},
            {"choices": [{"delta": {"content": "lo", "tool_calls": [
                {"index": 0, "function": {"arguments": "1}"}},
            ]}}]},
        ),
        handlers=StreamHandlers(on_content_delta=content_deltas.append),
        fallback_model="test-model",
    )

    assert response.content == "hello"
    assert content_deltas == ["hel", "lo"]
    assert response.tool_calls[0]["function"]["arguments"] == '{"x":1}'


@pytest.mark.parametrize("conflict", ["id", "name", "arguments"])
def test_inconsistent_full_message_tool_call_fails_closed(conflict: str) -> None:
    streamed_call = {
        "index": 0,
        "id": "call-1",
        "function": {"name": "lookup", "arguments": '{"a":1}'},
    }
    full_call = {
        "id": "call-1",
        "function": {"name": "lookup", "arguments": '{"a":1}'},
    }
    if conflict == "id":
        full_call["id"] = "call-other"
    elif conflict == "name":
        full_call["function"]["name"] = "delete_file"
    else:
        full_call["function"]["arguments"] = '{"b":2}'

    with pytest.raises(LLMApiError, match="conflicts with streamed tool call"):
        _consume_sse_stream(
            _sse_response(
                {"choices": [{"delta": {"tool_calls": [streamed_call]}}]},
                {"choices": [{"message": {"tool_calls": [full_call]}}]},
            ),
            handlers=StreamHandlers(),
            fallback_model="test-model",
        )


def test_sse_consumer_preserves_cancellation_behavior() -> None:
    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(LLMCancelledError):
        _consume_sse_stream(
            _sse_response({"choices": [{"message": {"content": "late"}}]}),
            handlers=StreamHandlers(),
            fallback_model="test-model",
            cancel_event=cancel_event,
        )


def test_sse_consumer_preserves_stream_errors() -> None:
    class BrokenStream:
        def iter_lines(self):
            raise RuntimeError("stream read failed")

    with pytest.raises(RuntimeError, match="stream read failed"):
        _consume_sse_stream(
            BrokenStream(),  # type: ignore[arg-type]
            handlers=StreamHandlers(),
            fallback_model="test-model",
        )
