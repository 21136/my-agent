from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.builtin.verify_local_web import _validated_origin, run
from tools.registry import BUILTIN_TOOLS


def test_origin_allowlist_rejects_nonlocal_and_sensitive_ports() -> None:
    assert _validated_origin("http://127.0.0.1:5173/")[1] == ("http", "127.0.0.1", 5173)
    for url in ("https://localhost:5173", "http://example.com:5173", "http://127.0.0.1:22",
                "http://127.0.0.1:5432", "http://127.0.0.1:5173.evil.example",
                "http://user@127.0.0.1:5173", "http://localhost:5173"):
        try:
            _validated_origin(url)
        except ValueError:
            pass
        else:
            raise AssertionError(f"unsafe URL accepted: {url}")


def test_action_schema_and_normal_tool_approval_registration() -> None:
    tool = next(item for item in BUILTIN_TOOLS if item.name == "verify_local_web")
    assert tool.confirm is True
    from agent import builtin_parameters, build_builtin_tool_definition
    schema = builtin_parameters("verify_local_web")
    assert schema["additionalProperties"] is False
    assert {"url", "path"} <= schema["properties"].keys()
    assert "url" not in schema.get("required", [])
    assert {"click", "fill", "select", "check", "uncheck"} == set(
        schema["properties"]["actions"]["items"]["properties"]["type"]["enum"]
    )
    assert build_builtin_tool_definition("verify_local_web")["function"]["name"] == "verify_local_web"



def test_ask_turn_does_not_expose_browser_tool() -> None:
    from types import SimpleNamespace
    from agent import build_llm_tools

    ask = build_llm_tools(SimpleNamespace(meta=SimpleNamespace(turn_mode="ask")))
    agent = build_llm_tools(SimpleNamespace(meta=SimpleNamespace(turn_mode="agent")))
    ask_names = {item["function"]["name"] for item in ask}
    agent_names = {item["function"]["name"] for item in agent}
    assert "verify_local_web" not in ask_names
    assert "verify_local_web" in agent_names

def test_unsafe_url_and_actions_fail_closed_before_browser() -> None:
    result = run({"url": "http://127.0.0.1:5432/"})
    assert not result.ok and result.error.code == "blocked_host"
    result = run({"url": "http://127.0.0.1:5173/", "actions": [{"type": "evaluate", "selector": "body"}]})
    assert not result.ok and result.error.code == "validation_error"


def test_real_local_fixture_browser_and_controlled_screenshot(tmp_path) -> None:
    import http.server
    import threading
    from types import SimpleNamespace

    html = b"""<!doctype html><title>fixture-title</title><input id='name'><button id='save' onclick=\"fetch('/write',{method:'POST'}).catch(()=>{}); new Image().src='http://example.com/blocked.png';\">Save</button><p id='status'>ready</p>"""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/external-redirect":
                self.send_response(302); self.send_header("Location", "http://example.com/should-be-blocked"); self.end_headers(); return
            if self.path == "/same-redirect":
                self.send_response(302); self.send_header("Location", "/"); self.end_headers(); return
            self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(html))); self.end_headers(); self.wfile.write(html)
        def do_POST(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"must-not-be-reached")
        def log_message(self, *args):
            pass

    server = None
    for port in sorted({3000, 4173, 4200, 5000, 5173, 5174, 5500, 8000, 8080, 8888}):
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        import pytest
        pytest.skip("no allowed loopback fixture port is available")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        sessions = tmp_path / "data" / "sessions"
        session_dir = sessions / "fixture-session"
        session_dir.mkdir(parents=True)
        fake_paths = SimpleNamespace(data=tmp_path / "data", to_agent_relative=lambda p: p.relative_to(tmp_path).as_posix())
        result = run({"url": f"http://127.0.0.1:{server.server_port}/", "actions": [
            {"type": "fill", "selector": "#name", "value": "evidence"},
            {"type": "click", "selector": "#save"}], "screenshot": True}, paths=fake_paths, session_dir=session_dir)
        assert result.ok, result.error
        assert result.data["title"] == "fixture-title"
        assert result.data["viewport"] == {"width": 1280, "height": 800}
        assert result.data["actions_completed"] == 2
        assert "screenshot_data_url" not in result.data
        shot = tmp_path / result.data["screenshot_path"]
        assert shot.is_file() and shot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert result.data["display_paths"] == [result.data["screenshot_path"]]
        assert any("example.com" in item for item in result.data["blocked_requests"])
        assert all(row["status"] < 400 for row in result.data["network"])
        same_origin = run({"url": f"http://127.0.0.1:{server.server_port}/same-redirect", "screenshot": False})
        assert same_origin.ok, same_origin.error
        assert same_origin.data["title"] == "fixture-title"
        cross_origin = run({"url": f"http://127.0.0.1:{server.server_port}/external-redirect", "screenshot": False})
        assert cross_origin.ok, cross_origin.error
        assert any("example.com" in item for item in cross_origin.data["blocked_requests"])
        assert all("example.com" not in row["url"] for row in cross_origin.data["network"])
        assert any(row["status"] == 502 for row in cross_origin.data["network"])
    finally:
        server.shutdown(); server.server_close()



class TestLocalWebVisionAuthorization:
    def test_screenshot_is_sent_once_only_after_exact_approval_and_live_file_check(self, tmp_path):
        import base64
        import hashlib
        import threading
        from types import SimpleNamespace
        from unittest.mock import Mock
        from tools.schema import tool_ok
        from agent import _analyze_local_web_screenshot_once

        session_dir = tmp_path / "data" / "sessions" / "web-session"
        output = session_dir / "tool_outputs"
        output.mkdir(parents=True)
        screenshot = b"\x89PNG\r\n\x1a\n" + b"fixture-pixels"
        path = output / ("web-verification-" + "a" * 16 + ".png")
        path.write_bytes(screenshot)
        paths = SimpleNamespace(resolve_under_agent=lambda ref, must_exist=False: tmp_path / ref)
        relative = path.relative_to(tmp_path).as_posix()
        result = tool_ok("verify_local_web", {"isolated_browser": True, "screenshot_path": relative,
            "screenshot_sha256": hashlib.sha256(screenshot).hexdigest(), "screenshot_bytes": len(screenshot),
            "display_paths": [relative], "url": "http://127.0.0.1:5173/"})
        model = SimpleNamespace(id="vision-1", supports_image_input=True, vendor="test-provider",
            provider_model="vision-test", base_url="https://vision.invalid/v1",
            chat_completions_url=lambda: "https://vision.invalid/v1/chat/completions")
        confirm = Mock(return_value=("y", "one-shot-receipt"))
        sent = []
        def chat(messages, *, model_id, session_id, expected_preview_json, confirm_fn, before_send_fn):
            assert confirm_fn(expected_preview_json, False) == "y"
            assert before_send_fn()
            sent.append(messages)
            return SimpleNamespace(content='{"verdict":"页面可读"}', tool_calls=[], finish_reason="stop")
        result_summary = _analyze_local_web_screenshot_once(result, paths, session_dir=session_dir,
            model=model.id, model_entry=model, confirm=confirm, live=lambda: True,
            cancel_event=threading.Event(), chat=chat, session_id="web-session")
        assert result_summary["status"] == "analyzed"
        assert len(sent) == 1 and confirm.call_count == 1
        assert confirm.call_args.args[1] is False
        assert "1 张 PNG 截图" in confirm.call_args.args[0]
        assert base64.b64decode(sent[0][0]["content"][1]["image_url"]["url"].split(",", 1)[1]) == screenshot

    def test_rejected_or_tampered_screenshot_never_reaches_model(self, tmp_path):
        import hashlib
        import threading
        from types import SimpleNamespace
        from unittest.mock import Mock
        from tools.schema import tool_ok
        from agent import _analyze_local_web_screenshot_once

        session_dir = tmp_path / "data" / "sessions" / "web-session"
        output = session_dir / "tool_outputs"
        output.mkdir(parents=True)
        screenshot = b"\x89PNG\r\n\x1a\nfixture"
        path = output / ("web-verification-" + "b" * 16 + ".png")
        path.write_bytes(screenshot)
        relative = path.relative_to(tmp_path).as_posix()
        paths = SimpleNamespace(resolve_under_agent=lambda ref, must_exist=False: tmp_path / ref)
        result = tool_ok("verify_local_web", {"isolated_browser": True, "screenshot_path": relative,
            "screenshot_sha256": hashlib.sha256(screenshot).hexdigest(), "screenshot_bytes": len(screenshot),
            "display_paths": [relative], "url": "http://127.0.0.1:5173/"})
        model = SimpleNamespace(id="vision-1", supports_image_input=True, vendor="v", provider_model="m",
            base_url="https://vision.invalid/v1", chat_completions_url=lambda: "https://vision.invalid/v1/chat/completions")
        sent = []
        def chat(messages, *, expected_preview_json, confirm_fn, before_send_fn, **_):
            if confirm_fn(expected_preview_json, False) != "y" or not before_send_fn():
                raise PermissionError("exact screenshot approval denied or stale")
            sent.append(messages)
            return SimpleNamespace(content='{"verdict":"ok"}', tool_calls=[], finish_reason="stop")
        for choice in ("n", "a"):
            confirm = Mock(return_value=(choice, "receipt"))
            summary = _analyze_local_web_screenshot_once(result, paths, session_dir=session_dir, model=model.id,
                model_entry=model, confirm=confirm, live=lambda: True, cancel_event=threading.Event(),
                chat=chat, session_id="web-session")
            assert summary["status"] == "not_analyzed"
        def tamper(*_):
            path.write_bytes(b"\x89PNG\r\n\x1a\nchanged")
            return "y", "receipt"
        confirm = Mock(side_effect=tamper)
        summary = _analyze_local_web_screenshot_once(result, paths, session_dir=session_dir, model=model.id,
            model_entry=model, confirm=confirm, live=lambda: True, cancel_event=threading.Event(),
            chat=chat, session_id="web-session")
        assert summary["status"] == "not_analyzed"
        assert sent == []



import pytest


@pytest.mark.parametrize("static", [False, True])
def test_parent_tool_loop_analyzes_browser_screenshot_in_nonworker_turn(tmp_path, monkeypatch, static):
    import base64
    import hashlib
    import json
    import threading
    from types import SimpleNamespace
    from llm_client import LLMResponse
    from llm_models import ModelRegistry
    from session import Session, SessionMeta, utc_now_iso
    from tests.isolation_helpers import temporary_agent_paths
    from tools.schema import tool_ok
    from tools.registry import ToolRegistry
    import tools.executor as executor_module
    from agent import Agent, build_builtin_tool_definition

    with temporary_agent_paths() as paths:
        entry = ModelRegistry.load(paths).resolve("0x567-pro")
        session_dir = paths.data / "sessions" / "ordinary-web-vision"
        session = Session(conversation_id="ordinary-web-vision", session_dir=session_dir,
            goal="verify local page", meta=SessionMeta(topics=[], llm_model=entry.id,
            updated_at=utc_now_iso(), phase="S4", turn_mode="agent"), messages=[], paths=paths)
        screenshot = b"\x89PNG\r\n\x1a\nmock-browser-pixels"
        screenshot_path = session_dir / "tool_outputs" / ("web-verification-" + "c" * 16 + ".png")
        screenshot_path.parent.mkdir(parents=True)
        screenshot_path.write_bytes(screenshot)
        ref = paths.to_agent_relative(screenshot_path)
        def browser_runner(arguments, *, paths, session_dir, cancel_event=None):
            return tool_ok("verify_local_web", {"url": "http://127.0.0.1:5173/", "isolated_browser": True,
                "screenshot_path": ref, "screenshot_sha256": hashlib.sha256(screenshot).hexdigest(),
                "screenshot_bytes": len(screenshot), "display_paths": [ref], "page_errors": []})
        if static:
            from host_scope import add_host_root, load_host_scope, save_host_scope
            site = tmp_path / 'site'
            site.mkdir()
            (site / 'index.html').write_text('<h1>Static page fixture</h1>', encoding='utf8')
            cfg = load_host_scope(paths)
            add_host_root(paths, cfg, host_id='fixture', directory=site, label='test', write=False)
            save_host_scope(paths, cfg)
        else:
            monkeypatch.setitem(executor_module._BUILTIN_RUNNERS, "verify_local_web", browser_runner)
        confirmations = []
        def outbound(messages, *, model_id, session_id, expected_preview_json, confirm_fn, before_send_fn):
            assert model_id == entry.id
            confirmations.append(expected_preview_json)
            assert confirm_fn(expected_preview_json, False) == "y"
            assert before_send_fn()
            data_url = messages[0]["content"][1]["image_url"]["url"]
            image = base64.b64decode(data_url.split(",", 1)[1])
            if static:
                assert image.startswith(b'\x89PNG') and len(image) > 1000
            else:
                assert image == screenshot
            return SimpleNamespace(content='{"verdict":"layout checked"}', tool_calls=[], finish_reason="stop")
        class MainModel:
            def __init__(self): self.calls = []
            def chat_confirmed_json(self, messages, **kwargs): return outbound(messages, **kwargs)
            def chat(self, messages, **kwargs):
                self.calls.append(messages)
                if len(self.calls) == 1:
                    return LLMResponse(model=entry.id, content=None, tool_calls=[{"id":"web-1", "type":"function",
                        "function":{"name":"verify_local_web", "arguments":'{"path":"host:fixture/index.html"}' if static else '{"url":"http://127.0.0.1:5173/"}'}}],
                        finish_reason="tool_calls", usage=None, raw={})
                tool_rows = [row for row in messages if row.get("role") == "tool"]
                payload = json.loads(tool_rows[-1]["content"])
                assert payload["data"]["visual_analysis"] == {"status":"analyzed", "summary":"{\"verdict\":\"layout checked\"}", "image_count":1, "model_id":entry.id}
                return LLMResponse(model=entry.id, content="截图视觉检查已完成。", tool_calls=[], finish_reason="stop", usage=None, raw={})
        llm = MainModel()
        confirmations_by_tool = []
        from tools.executor import ExecutorSession, ToolExecutor
        executor = ToolExecutor(registry=ToolRegistry.load(paths),
            session=ExecutorSession(session_dir=session_dir),
            confirm_fn=lambda preview, allow: confirmations_by_tool.append((preview, allow)) or "y")
        executor.session.evolution_confirm_with_receipt = lambda preview, allow: (confirmations.append(preview) or ("y", "receipt"))
        agent = Agent(session=session, executor=executor, llm=llm)
        assert agent._project_worker_live_binding is None
        segment = agent._run_parent_tool_loop(max_rounds=2, tools=[build_builtin_tool_definition("verify_local_web")],
            model=entry.id, segment_start_index=0)
        assert segment.final_text == "截图视觉检查已完成。"
        assert agent._project_worker_live_binding is None
        assert len(llm.calls) == 2
        assert len(confirmations_by_tool) == 1
        assert len(confirmations) == 2  # one local-browser approval and one exact outbound-image approval
        assert any("visual_analysis" in row["content"] for row in llm.calls[1] if row.get("role") == "tool")


def test_static_site_guidance_tracks_current_edits_and_user_choices():
    from turn_evidence import ExecutionEvidence
    from tools.schema import tool_ok
    for request in ('做个网页', '做个网页，不要截图', '做个网页，不要运行'):
        evidence = ExecutionEvidence(request)
        evidence.observe('run_evolved', {'tool_name': 'create_file', 'arguments': {'path': 'host:desktop/项目/index.html'}}, tool_ok('run_evolved', {'created': True}))
        evidence.observe('run_command', {'command': 'python check.py'}, tool_ok('run_command', {'exit_code': 0}))
        assert 'verify_local_web' not in evidence.summary()
        assert ('verify_local_web' in evidence.summary(web_available=True)) == (request == '做个网页')
        evidence.observe_visual({'status':'analyzed'})
        assert 'verify_local_web' not in evidence.summary(web_available=True)
        evidence.observe('patch_file', {'path':'host:desktop/项目/table.js'}, tool_ok('patch_file', {}))
        assert ('verify_local_web' in evidence.summary(web_available=True)) == (request == '做个网页')
        evidence.observe_visual({'status':'not_analyzed'})
        evidence.observe('patch_file', {'path':'host:desktop/项目/style.css'}, tool_ok('patch_file', {}))
        assert 'verify_local_web' not in evidence.summary(web_available=True)


def test_static_web_executor_checks_active_workspace_before_browser(tmp_path, monkeypatch):
    from tests.test_turn_file_history import make_agent
    from tools import executor as executor_module
    from tools.schema import tool_ok
    paths, session, _, executor = make_agent(tmp_path)
    calls = []
    def runner(args, **kwargs):
        calls.append(args['path'])
        return tool_ok('verify_local_web', {})
    monkeypatch.setitem(executor_module._BUILTIN_RUNNERS, 'verify_local_web', runner)
    for ref in ('workspace/other/index.html', 'workspace/demo/../other/index.html', 'data/index.html'):
        assert not executor.run('verify_local_web', {'path':ref}).ok
    assert executor.run('verify_local_web', {'path':'workspace/demo/index.html'}).ok
    assert calls == ['workspace/demo/index.html']
