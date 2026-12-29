from __future__ import annotations

import json
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from llm_client import LLMResponse, StreamHandlers
from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tools.schema import tool_fail, tool_ok
from server import WsBridge, _build_repl
import pytest


def _call(name: str, args: dict, call_id: str) -> dict:
    return {"id": call_id, "type": "function", "function": {
        "name": name, "arguments": json.dumps(args),
    }}


def _response(content=None, calls=None, reason="stop"):
    return LLMResponse("fixture", content, calls or [], reason, None, {})


def _tool(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def test_recovery_replaces_provisional_reply_and_accepts_same_scope_validation_once():
    """A斗地主-sized task can settle from later evidence without replaying old prose."""
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        streamed: list[str] = []
        agent.stream_handlers = StreamHandlers(on_content_delta=streamed.append)
        responses = [
            _response(None, [_call("patch_file", {"path": "game.py"}, "patch-fail")], "tool_calls"),
            _response(None, [_call("read_file", {"path": "unrelated.txt"}, "read-unrelated")], "tool_calls"),
            _response("斗地主核心逻辑已写完，但还没有验证。"),
            _response(None, [_call("patch_file", {"path": "game.py", "replacement": "complete"}, "patch-ok")], "tool_calls"),
            _response(None, [_call("structured_test", {"scope": "game.py"}, "test-ok")], "tool_calls"),
            _response("斗地主实现已完成；同范围定向测试通过。"),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                response = responses.pop(0)
                # Simulate provider deltas; the provisional reply must remain buffered.
                if response.content:
                    _kwargs["stream"].on_content_delta(response.content)
                return response

        agent.llm = ScriptedLLM()
        invocations: list[tuple[str, dict]] = []

        def run(name, args):
            invocations.append((name, args))
            if name == "patch_file" and len(invocations) == 1:
                return tool_fail(name, "validation_error", "bad patch", details={"retry": True})
            if name == "read_file":
                return tool_ok(name, {"path": "unrelated.txt", "content": "unrelated"})
            if name == "patch_file":
                return tool_ok(name, {"path": "game.py", "written": True})
            if name == "structured_test":
                return tool_ok(name, {"status": "passed", "scope": "game.py"})
            raise AssertionError(name)

        agent.executor.run = run
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_tool(name) for name in ("patch_file", "read_file", "structured_test")],
            model=session.meta.llm_model,
            segment_start_index=0,
        )

        assert result.final_text == "斗地主实现已完成；同范围定向测试通过。"
        assert streamed == [result.final_text]
        assert invocations == [
            ("patch_file", {"path": "game.py"}),
            ("read_file", {"path": "unrelated.txt"}),
            ("patch_file", {"path": "game.py", "replacement": "complete"}),
            ("structured_test", {"scope": "game.py"}),
        ]
        assert [row.get("content") for row in session.messages if row.get("role") == "assistant" and row.get("content")] == [result.final_text]
        assert session.messages[-1]["content"] == result.final_text

@pytest.mark.parametrize('mode', ['same', 'different', 'other_dir', 'unknown', 'skipped', 'retry'])
def test_command_settlement(mode):
    cwd = 'host:desktop/示例'
    inline = "@'\nt.goto(Path('index.html').resolve().as_uri())\nprint(t.evaluate(\"()=>{const x=value(2);if(x<=value(1)||bad(x).some(m=>m.type===1))throw Error('order')}\"))\n'@ | python -"
    source = "page.goto(Path(__file__).with_name('index.html').resolve().as_uri())\nassert page.evaluate('()=>{const x=value(2);return x>value(1)&&!bad(x).some(m=>m.type===1)}')"
    if mode == 'different':
        source = source.replace('value(1)', 'value(0)')
    details = {'exit_code': 1, 'stderr': 'Page.evaluate: Error: order'}
    if mode == 'unknown':
        details['side_effects'] = 'unknown'
    file = cwd + '/test_page.py'
    calls = [
        ('run_command', {'command': inline, 'working_dir': cwd}, tool_fail('run_command', 'validation_error', 'exit_code=1', details=details)),
        ('run_evolved', {'tool_name': 'create_file', 'arguments': {'path': file, 'content': source}}, tool_ok('run_evolved', {'created': True, 'path': file})),
        ('run_command', {'command': inline if mode == 'retry' else 'python test_page.py', 'working_dir': cwd + ('2' if mode == 'other_dir' else '')}, tool_ok('run_command', {'exit_code': 0, 'skipped': mode == 'skipped'})),
    ]
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        streamed = []
        agent.stream_handlers = StreamHandlers(on_content_delta=streamed.append)
        responses = [_response(None, [_call(n, a, str(i))], 'tool_calls') for i, (n,a,_) in enumerate(calls)]
        responses.extend([_response('复测结束。'), _response('尚需核查。')])
        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass
            def chat(self, messages, **kwargs):
                reply = responses.pop(0)
                if reply.content:
                    kwargs['stream'].on_content_delta(reply.content)
                return reply
        agent.llm = ScriptedLLM()
        agent.executor.run = lambda name, args: calls.pop(0)[2]
        result = agent._run_parent_tool_loop(max_rounds=7, tools=[_tool(n) for n in ('run_command','run_evolved','read_file')], model=session.meta.llm_model, segment_start_index=0)
        assert result.final_text == ('复测结束。' if mode in ('same','retry') else '尚需核查。')
        assert streamed == [result.final_text]
