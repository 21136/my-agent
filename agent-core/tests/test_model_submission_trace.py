"""Content-free (real loopback HTTP) provider request tracing and cancellation."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import llm_client
from llm_client import LLMCancelledError, LLMClient
from llm_request_trace import model_request_scope
from llm_models import ModelEntry


@pytest.fixture
def provider(monkeypatch):
    calls = []
    release_stream = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(self.path)
            if request.get('stream'):
                last_message = request['messages'][-1]['content']
                partial = 'stream fixture fragment'
                frames = [{'choices': [{'index': 0, 'delta': {'content': partial}}]}]
                if last_message == 'fixture clean next turn':
                    frames.append({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})
                body = b''.join(('data: ' + json.dumps(frame) + '\n\n').encode() for frame in frames)
                waiting_for_stop = last_message == 'fixture stop this turn'
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(body) + (15 if waiting_for_stop else 0)))
                self.send_header('X-Request-Id', 'req_fixture-345')
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                if waiting_for_stop:
                    release_stream.wait(5)
                return
            body = json.dumps({'choices': [{'message': {'content': 'secret output'},
                                            'finish_reason': 'stop'}]}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Request-Id', 'req_fixture-345')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        entry = ModelEntry(id='fixture', name='Fixture', vendor='0x567', provider_model='fixture-terra',
                           api_key='secret-api-key', base_url=f'http://127.0.0.1:{server.server_port}/secret-url')
        monkeypatch.setattr(llm_client, 'get_registry', lambda *_args: SimpleNamespace(
            default_flash_id='fixture', resolve=lambda _: entry))
        monkeypatch.setattr(logging.getLogger('my_agent.sidecar'), 'propagate', True)
        yield calls, LLMClient()
        release_stream.set()
        server.shutdown()
        thread.join()


def test_actual_http_submissions_are_correlated_and_do_not_log_payload(provider, caplog):
    calls, client = provider
    run_id = '3c45ee8a-4c19-438a-a287-87dab817ae31'
    messages = [{'role': 'user', 'content': 'secret input'}]
    with caplog.at_level('INFO', logger='my_agent.sidecar'):
        with model_request_scope('main', run_id):
            client.chat(messages, reasoning_effort='medium')
            with model_request_scope('explore'):
                client.chat(messages)
        client.chat(messages)

    assert len(calls) == 3
    trace = [rec.getMessage() for rec in caplog.records if 'event=llm_submission' in rec.getMessage()]
    assert len([line for line in trace if 'phase=started' in line]) == 3
    assert len([line for line in trace if ('phase=finished' in line and 'http_status=200' in line
                                           and 'upstream_request_id=req_fixture-345' in line)]) == 3
    tag = hashlib.sha256(run_id.encode()).hexdigest()[:12]
    assert any('role=main' in line and f'correlation={tag}' in line and 'effort=medium' in line for line in trace)
    assert any('role=explore' in line and f'correlation={tag}' in line for line in trace)
    assert any('role=background' in line and 'correlation=-' in line for line in trace)
    assert not any(token in caplog.text for token in ('secret', run_id))


def test_cancel_during_connection_preparation_prevents_wire_submit(provider, monkeypatch, caplog):
    calls, client = provider
    cancel = threading.Event()
    client.set_cancel_event(cancel)
    real_factory = llm_client.make_httpx_client

    def cancel_during_setup(**kwargs):
        result = real_factory(**kwargs)
        cancel.set()
        return result

    monkeypatch.setattr(llm_client, 'make_httpx_client', cancel_during_setup)
    with caplog.at_level('INFO', logger='my_agent.sidecar'), model_request_scope('main'):
        with pytest.raises(LLMCancelledError):
            client.chat([{'role': 'user', 'content': 'not sent'}])
    assert calls == []
    assert 'phase=started' not in caplog.text


def test_ws_stop_and_stream_failure_have_one_real_provider_submit_each(provider, tmp_path, monkeypatch, caplog):
    import asyncio
    from pathlib import Path
    import uuid

    import websockets
    from websockets.asyncio.server import serve

    import server
    from paths import AgentPaths

    calls, client = provider
    monkeypatch.setattr(server.WsBridge, 'schedule_diagnostic', lambda *_a, **_k: False)
    (tmp_path / 'evolve').mkdir()
    (tmp_path / 'evolve' / '_index.toml').write_text('# isolated fixture\n', encoding='utf-8')
    (tmp_path / 'workspace').mkdir()
    monkeypatch.setenv('MY_AGENT_ROOT', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    original_build_repl = server._build_repl

    def build_repl(*args, **kwargs):
        repl = original_build_repl(*args, **kwargs)
        client.set_cancel_event(repl.agent.cancel_event)
        repl.agent.llm = client
        return repl

    monkeypatch.setattr(server, '_build_repl', build_repl)
    paths = AgentPaths.discover()

    async def exercise():
        async with serve(server.WsSessionHandler(paths).handle, '127.0.0.1', 0) as endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            async with websockets.connect(f'ws://127.0.0.1:{port}') as ws:
                async def recv():
                    return json.loads(await asyncio.wait_for(ws.recv(), 5))

                while (event := await recv()).get('type') != 'session.banner':
                    pass
                session_id = event['session_id']
                expected = [('fixture eof this turn', 'stream_incomplete'),
                            ('fixture stop this turn', 'cancelled'),
                            ('fixture clean next turn', 'stop')]
                terminal_run = None
                for index, (text, reason) in enumerate(expected, 1):
                    await ws.send(json.dumps({'type': 'user.message', 'text': text,
                                               'request_id': str(uuid.uuid4()), 'session_id': session_id}))
                    partial = []
                    while True:
                        event = await recv()
                        if event.get('type') == 'assistant.delta':
                            partial.append(event['text'])
                            if reason == 'cancelled' and terminal_run is None:
                                terminal_run = event['run_id']
                                await ws.send(json.dumps({'type': 'execution.stop', 'run_id': terminal_run}))
                        if event.get('type') == 'turn.end':
                            assert event['finish_reason'] == reason
                            assert event['ok'] is (reason == 'stop')
                            break
                    assert ''.join(partial) == 'stream fixture fragment'
                    assert len(calls) == index  # no automatic send after EOF or stop
        return terminal_run, Path(paths.data) / 'sessions' / session_id / 'messages.jsonl'

    with caplog.at_level('INFO', logger='my_agent.sidecar'):
        stopped_run, history = asyncio.run(exercise())
    rows = [json.loads(line) for line in history.read_text(encoding='utf-8').splitlines()]
    reasons = [row.get('_host_internal', {}).get('stream_finish_reason') for row in rows]
    assert 'stream_incomplete' in reasons and 'cancelled' in reasons
    stop_tag = hashlib.sha256(str(uuid.UUID(stopped_run)).encode()).hexdigest()[:12]
    trace = [rec.getMessage() for rec in caplog.records if f'run={stop_tag}' in rec.getMessage()]
    assert sum('phase=started' in line for line in trace) == 1
    assert any('event=llm_stop_requested' in line for line in trace)
    assert any('outcome=cancelled_in_flight' in line and 'upstream_request_id=req_fixture-345' in line
               for line in trace)


def test_stop_while_tcp_connecting_cannot_send_headers_after_connect(provider, monkeypatch, caplog):
    import httpx

    calls, client = provider
    stop = threading.Event()
    client.set_cancel_event(stop)
    transport = httpx.HTTPTransport()
    backend = transport._pool._network_backend
    connect = backend.connect_tcp

    def cancel_while_connecting(*args, **kwargs):
        stream = connect(*args, **kwargs)
        stop.set()  # after HTTPX's request hook, but before writing HTTP headers
        return stream

    monkeypatch.setattr(backend, 'connect_tcp', cancel_while_connecting)
    monkeypatch.setattr(llm_client, 'make_httpx_client', lambda **kw: httpx.Client(transport=transport, **kw))
    with caplog.at_level('INFO', logger='my_agent.sidecar'), model_request_scope('main'):
        with pytest.raises(LLMCancelledError):
            client.chat([{'role': 'user', 'content': 'not sent'}])
    assert calls == []
    assert 'phase=wire_started' not in caplog.text
    assert 'outcome=cancelled_before_send' in caplog.text
