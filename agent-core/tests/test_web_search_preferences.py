import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import WsSessionHandler
from tests.isolation_helpers import temporary_agent_paths
from tools.builtin import web_search
import web_search_preferences as prefs


def dispatch(paths, provider=None, **extra):
    events = []
    message = {'type': 'web_search_preferences.get'}
    if provider is not None:
        message = {'type': 'web_search_preferences.set', 'provider': provider, **extra}
    asyncio.run(WsSessionHandler(paths)._dispatch(message, object(), SimpleNamespace(emit=events.append)))
    assert len(events) == 1
    return events[0]


def test_switch_provider_on_next_call_and_after_reopen(monkeypatch):
    monkeypatch.setenv('WEB_SEARCH_PROVIDER', 'deepseek')
    monkeypatch.setenv('LLM_API_KEY', 'test-deepseek')
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', 'test-brave')
    monkeypatch.setenv('OX567_API_KEY', 'test-ox')
    monkeypatch.setenv('OX567_BASE_URL', 'https://ox.example')
    monkeypatch.setenv('OX567_MODEL_FLASH', 'fixture-luna')
    monkeypatch.setenv('WEB_SEARCH_ANTHROPIC_BASE_URL', 'https://ds.example')
    requests = []

    def serve(request):
        requests.append(request.url.host)
        if request.url.host == 'ds.example':
            assert request.headers['x-api-key'] == 'test-deepseek'
            return httpx.Response(200, json={'content': []})
        if request.url.host == 'api.search.brave.com':
            assert request.headers['x-subscription-token'] == 'test-brave'
            return httpx.Response(200, json={'web': {'results': []}})
        assert str(request.url) == 'https://ox.example/v1/responses'
        assert request.headers['authorization'] == 'Bearer test-ox'
        body = json.loads(request.content)
        assert body['model'] == 'fixture-luna' and body['tools'] == [{'type': 'web_search'}]
        assert body['tool_choice'] == 'required' and body['store'] is False
        source = {'url': 'https://docs.example/entry'}
        items = [{'type': 'web_search_call', 'status': 'completed', 'action': {'sources': [source, {'url': 'file:///private'}, {'url': 'https://other.example/'}]}},
                 {'type': 'message', 'content': [{'annotations': [dict(source, type='url_citation', title='Docs')]}]}]
        frames = [{'type': 'response.output_item.done', 'item': item} for item in items]
        frames.append({'type': 'response.completed', 'response': {'output': []}})
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              text=''.join('data: ' + json.dumps(frame) + '\n\n' for frame in frames))

    monkeypatch.setattr(web_search, 'make_httpx_client', lambda **kw: httpx.Client(transport=httpx.MockTransport(serve)))
    with temporary_agent_paths() as paths:
        assert dispatch(paths)['provider'] == 'deepseek'
        for provider in ('brave', '0x567', 'deepseek'):
            saved = dispatch(paths, provider)
            assert saved['type'] == 'web_search_preferences.done' and saved['status'] == 'ok'
            assert dispatch(paths)['provider'] == provider
            result = web_search.run({'query': 'docs', 'provider': 'deepseek'}, paths=paths)
            assert result.ok and result.data['provider'] == provider
            if provider == '0x567':
                assert [r['title'] for r in result.data['results']] == ['Docs', 'other.example']
        assert requests == ['api.search.brave.com', 'ox.example', 'ds.example']
        assert 'test-' not in prefs._file(paths).read_text()


def test_invalid_or_unsaved_selection_does_not_change_previous_provider(monkeypatch):
    with temporary_agent_paths() as paths:
        assert dispatch(paths, 'brave')['status'] == 'ok'
        for event in (dispatch(paths, 'unknown'), dispatch(paths, 'deepseek', api_key='not allowed')):
            assert event['status'] == 'rejected' and event['provider'] == 'brave'
        def cannot_write(*args):
            raise OSError('private path')
        monkeypatch.setattr(prefs.os, 'replace', cannot_write)
        response = dispatch(paths, 'deepseek')
        assert response['status'] == 'rejected' and response['provider'] == 'brave'
        assert 'private path' not in str(response)


def test_no_fallback_or_outbound_request_on_corrupt_settings_or_missing_key(monkeypatch):
    with temporary_agent_paths() as paths:
        monkeypatch.setattr(web_search, 'make_httpx_client', lambda **kw: pytest.fail('unexpected network'))
        monkeypatch.setattr('llm_models.ModelEntry.resolve_api_key', lambda *_: None)
        dispatch(paths, '0x567')
        prefs._file(paths).write_text('{')
        assert not dispatch(paths)['state_known']
        assert not web_search.run({'query': 'docs'}, paths=paths).ok
        assert dispatch(paths, '0x567')['status'] == 'ok'
        result = web_search.run({'query': 'docs'}, paths=paths)
        assert not result.ok and '0x567' in result.error.message


def test_stream_requires_completion_and_actual_search():
    with pytest.raises(web_search._WebSearchApiError):
        web_search._response_items(httpx.Response(200, headers={'content-type': 'text/event-stream'}, text='data: [DONE]'))
    with pytest.raises(web_search._WebSearchApiError):
        web_search._ox567_results([{'type': 'message', 'content': []}], 2)


def test_websocket_save_and_reconnect(tmp_path, monkeypatch):
    from tests.test_user_message_persisted import _connect, _loopback
    paths, handler = _loopback(tmp_path, monkeypatch)

    async def request(handler, message, expected):
        listener, ws, _ = await _connect(handler)
        try:
            await ws.send(json.dumps(message))
            async with asyncio.timeout(5):
                while True:
                    event = json.loads(await ws.recv())
                    if event.get('type') == expected:
                        assert event['status'] == 'ok' and event['state_known']
                        assert event['provider'] == '0x567'
                        return
        finally:
            await ws.close()
            listener.close()
            await listener.wait_closed()

    async def exercise():
        await request(handler, {'type': 'web_search_preferences.set', 'provider': '0x567'},
                      'web_search_preferences.done')
        await request(WsSessionHandler(paths), {'type': 'web_search_preferences.get'},
                      'web_search_preferences.state')
    asyncio.run(exercise())
