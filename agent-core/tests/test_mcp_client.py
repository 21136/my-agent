from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
import mcp_client


class FakeStdio:
    replies = []
    instances = []

    def __init__(self, *args, **kwargs):
        self.sent = []
        self.__class__.instances.append(self)

    def start(self):
        pass

    def send(self, msg, **kwargs):
        self.sent.append(msg)

    def receive(self, **kwargs):
        return self.replies.pop(0)

    def close(self):
        pass


class McpClientTests(unittest.TestCase):
    def setUp(self):
        self.server = {"name": "demo", "enabled": True, "transport": "stdio", "executable": str(Path(sys.executable).resolve()),
                       "argv": [], "environment": {}, "environment_allowlist": [], "tools": ["echo"]}
        self.config = {"enabled": True, "servers": [self.server]}

    def test_stdio_initialize_list_and_call(self):
        FakeStdio.instances.clear()
        FakeStdio.replies = [
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "x", "version": "1"}}},
            {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "echo", "description": "untrusted", "inputSchema": {"type": "object"}}, {"name": "other"}]}},
        ]
        with patch.object(mcp_client, "JsonRpcStdioTransport", FakeStdio):
            listed = mcp_client.mcp_operation(self.config, "list_tools", "demo")
        self.assertTrue(listed["ok"])
        self.assertEqual([x["name"] for x in listed["data"]["tools"]], ["echo"])
        self.assertEqual(FakeStdio.instances[-1].sent[0]["params"]["protocolVersion"], "2025-06-18")
        FakeStdio.replies = [
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "done"}], "isError": False}},
        ]
        with patch.object(mcp_client, "JsonRpcStdioTransport", FakeStdio):
            called = mcp_client.mcp_operation(self.config, "call_tool", "demo", "echo", {"x": 1})
        self.assertTrue(called["ok"])
        self.assertEqual(FakeStdio.instances[-1].sent[-1]["params"], {"name": "echo", "arguments": {"x": 1}})

    def test_stdio_ignores_server_log_notification_before_matching_tool_result(self):
        FakeStdio.replies = [
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "server log"}},
            {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "剪映工具结果"}], "isError": False}},
        ]
        with patch.object(mcp_client, "JsonRpcStdioTransport", FakeStdio):
            result = mcp_client.mcp_operation(self.config, "call_tool", "demo", "echo", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["content"][0]["text"], "剪映工具结果")

    def test_http_mock_transport_negotiates_protocol_and_session(self):
        requests = []
        def handler(request):
            requests.append(request)
            msg = json.loads(request.content)
            if msg.get("method") == "initialize":
                body = {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18"}}
                return httpx.Response(200, headers={"content-type": "application/json", "Mcp-Session-Id": "sid"}, json=body)
            if msg.get("method") == "notifications/initialized":
                return httpx.Response(202)
            body = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "echo"}]}}
            return httpx.Response(200, headers={"content-type": "application/json"}, json=body)
        entry = {"name": "http", "enabled": True, "transport": "streamable-http", "url": "https://mcp.example/rpc", "tools": ["echo"]}
        real_client = httpx.AsyncClient
        with patch.object(mcp_client.httpx, "AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)):
            result = mcp_client.mcp_operation({"enabled": True, "servers": [entry]}, "list_tools", "http")
        self.assertTrue(result["ok"], result)
        self.assertEqual(requests[1].headers["MCP-Protocol-Version"], "2025-06-18")
        self.assertEqual(requests[1].headers["Mcp-Session-Id"], "sid")
        self.assertEqual(requests[1].headers["content-type"], "application/json")

    def test_default_disabled_and_operator_config_is_opt_in(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external, \
                patch.dict("os.environ", {"MY_AGENT_MCP_CONFIG_FILE": ""}):
            self.assertEqual(mcp_client.load_mcp_config(root), {"enabled": False, "servers": []})
            target = Path(external) / "mcp.json"
            target.write_text('{"enabled":true,"servers":[]}', encoding="utf-8")
            with patch.dict("os.environ", {"MY_AGENT_MCP_CONFIG_FILE": str(target)}):
                self.assertTrue(mcp_client.load_mcp_config(root)["enabled"])

    def test_cleartext_non_loopback_and_empty_tool_allowlist_rejected(self):
        bad = {"enabled": True, "servers": [{"name": "x", "transport": "streamable-http", "url": "http://example.com", "tools": ["x"]}]}
        self.assertFalse(mcp_client.mcp_operation(bad, "list_tools", "x")["ok"])
        bad["servers"][0]["url"] = "https://example.com"
        bad["servers"][0]["tools"] = []
        self.assertFalse(mcp_client.mcp_operation(bad, "list_tools", "x")["ok"])

    def test_operator_config_requires_absolute_external_opt_in_and_rejects_duplicate_keys(self):
        import os
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            target = Path(external) / "operator.json"
            target.write_text('{"enabled":true,"servers":[]}', encoding="utf-8")
            with patch.dict("os.environ", {"MY_AGENT_MCP_CONFIG_FILE": ""}):
                self.assertEqual(mcp_client.load_mcp_config(root), {"enabled": False, "servers": []})
            with patch.dict("os.environ", {"MY_AGENT_MCP_CONFIG_FILE": str(target)}):
                self.assertTrue(mcp_client.load_mcp_config(root)["enabled"])
                target.write_text('{"enabled":false,"enabled":true,"servers":[]}', encoding="utf-8")
                with self.assertRaises(mcp_client.McpClientError):
                    mcp_client.load_mcp_config(root)
                target.write_text('{"enabled":true,"servers":[],"unknown":1}', encoding="utf-8")
                with self.assertRaises(mcp_client.McpClientError):
                    mcp_client.load_mcp_config(root)
                target.write_text('{"enabled":false,"servers":[]}', encoding="utf-8")
                inside = Path(root) / "operator.json"
                inside.write_text('{"enabled":false,"servers":[]}', encoding="utf-8")
                os.environ["MY_AGENT_MCP_CONFIG_FILE"] = str(inside)
                with self.assertRaises(mcp_client.McpClientError):
                    mcp_client.load_mcp_config(root)
                os.environ["MY_AGENT_MCP_CONFIG_FILE"] = "relative-mcp.json"
                with self.assertRaises(mcp_client.McpClientError):
                    mcp_client.load_mcp_config(root)

    def test_rpc_response_requires_integer_id_and_exactly_one_payload(self):
        for ident in (True, 1.0):
            with self.subTest(ident=ident), self.assertRaises(mcp_client.McpClientError):
                mcp_client._rpc_result({"jsonrpc": "2.0", "id": ident, "result": {}}, 1)
        with self.assertRaises(mcp_client.McpClientError):
            mcp_client._rpc_result({"jsonrpc": "2.0", "id": 1, "result": {}, "error": {}}, 1)
        with self.assertRaises(mcp_client.McpClientError):
            mcp_client._rpc_result({"jsonrpc": "2.0", "id": 1, "method": "evil", "result": {}}, 1)

    def test_invalid_call_is_rejected_before_transport_construction(self):
        with patch.object(mcp_client, "JsonRpcStdioTransport", side_effect=AssertionError("must not connect")):
            result = mcp_client.mcp_operation(self.config, "call_tool", "demo", "not-approved", {})
        self.assertFalse(result["ok"])

    def test_nonfinite_json_is_rejected(self):
        with self.assertRaises(mcp_client.McpClientError):
            mcp_client._json_bytes(json.loads("1e999"), 100)


    def test_loopback_sse_returns_matching_event_before_stream_eof(self):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *_):
                pass
            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                message = json.loads(self.rfile.read(size))
                method = message.get("method")
                if method == "initialize":
                    payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-06-18"}}).encode()
                    self.send_response(200); self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)
                elif method == "notifications/initialized":
                    self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers()
                else:
                    payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": [{"name": "echo"}]}})
                    self.send_response(200); self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache"); self.send_header("Connection", "keep-alive")
                    self.end_headers(); self.wfile.write(("data: " + payload + "\n\n").encode()); self.wfile.flush()
                    time.sleep(1.2)  # A valid event is available, but the stream deliberately remains open.
            def do_DELETE(self):
                self.send_response(405); self.send_header("Content-Length", "0"); self.end_headers()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            entry = {"name": "loop", "transport": "streamable-http", "url": f"http://127.0.0.1:{server.server_port}/mcp", "tools": ["echo"]}
            start = time.monotonic()
            result = mcp_client.mcp_operation({"enabled": True, "servers": [entry]}, "list_tools", "loop")
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["data"]["tools"][0]["name"], "echo")
            self.assertLess(time.monotonic() - start, 1.0)
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=1)

    def test_loopback_http_cancellation_interrupts_stalled_request(self):
        entered = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *_):
                pass
            def do_POST(self):
                entered.set()
                time.sleep(2)
                try:
                    self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers()
                except OSError:
                    pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler); server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        cancel = threading.Event(); result = {}
        entry = {"name": "stall", "transport": "streamable-http", "url": f"http://127.0.0.1:{server.server_port}/mcp", "tools": ["echo"], "timeout_seconds": 10}
        worker = threading.Thread(target=lambda: result.setdefault("value", mcp_client.mcp_operation({"enabled": True, "servers": [entry]}, "list_tools", "stall", cancel=cancel)))
        try:
            worker.start()
            # The cancellation deadline starts only once the HTTP exchange is active.
            # On Windows, cold initialization of the certificate store can take >1s.
            self.assertTrue(entered.wait(5), "loopback server did not receive the request")
            start = time.monotonic()
            cancel.set()
            worker.join(timeout=0.8)
            self.assertFalse(worker.is_alive(), "cancellation should close an active HTTP exchange")
            self.assertFalse(result["value"]["ok"])
            self.assertEqual(result["value"]["error"], "MCP operation cancelled")
            self.assertLess(time.monotonic() - start, 1.0)
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=1)

    def test_stdio_environment_forwards_only_named_host_vars_and_literals_win(self):
        captured = []
        class CapturingStdio(FakeStdio):
            def __init__(self, executable, argv, **kwargs):
                captured.append(kwargs["environment"])
                super().__init__(executable, argv, **kwargs)
        import os
        with patch.dict(os.environ, {"MCP_TEST_SETTING": "forwarded-value", "MCP_NOT_ALLOWED": "hidden"}):
            cfg = {"enabled": True, "servers": [{**self.server,
                "environment": {"MCP_TEST_SETTING": "literal-wins"},
                "environment_allowlist": ["MCP_TEST_SETTING", "MCP_NOT_ALLOWED"]}]}
            FakeStdio.replies = [
                {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "echo"}]}}
            ]
            with patch.object(mcp_client, "JsonRpcStdioTransport", CapturingStdio):
                self.assertTrue(mcp_client.mcp_operation(cfg, "list_tools", "demo")["ok"])
        self.assertEqual(captured[-1], {"MCP_TEST_SETTING": "literal-wins", "MCP_NOT_ALLOWED": "hidden"})

    def test_cancelled_or_invalid_operation_never_constructs_transport(self):
        import threading
        cancelled = threading.Event(); cancelled.set()
        with patch.object(mcp_client, "JsonRpcStdioTransport", side_effect=AssertionError("must not launch")):
            self.assertEqual(mcp_client.mcp_operation(self.config, "call_tool", "demo", "echo", {}, cancelled),
                             {"ok": False, "error": "MCP operation cancelled"})
            self.assertFalse(mcp_client.mcp_operation(self.config, "list_tools", "demo", arguments={})["ok"])

    def test_configured_bearer_without_valid_environment_value_never_connects(self):
        import os
        key = "MCP_TEST_BEARER_SETTING"
        entry = {"name": "http", "transport": "streamable-http", "url": "https://mcp.example/rpc",
                 "tools": ["echo"], "bearer_token_env": key}
        with patch.dict(os.environ, {}, clear=False) as env, patch.object(
                mcp_client.httpx, "AsyncClient", side_effect=AssertionError("must not connect")):
            env.pop(key, None)
            missing = mcp_client.mcp_operation({"enabled": True, "servers": [entry]}, "list_tools", "http")
            self.assertFalse(missing["ok"])
            env[key] = "invalid\nheader"
            invalid = mcp_client.mcp_operation({"enabled": True, "servers": [entry]}, "list_tools", "http")
            self.assertFalse(invalid["ok"])
        self.assertNotIn("MCP operation failed safely", missing["error"])
        self.assertNotIn("MCP operation failed safely", invalid["error"])

    def test_http_url_query_is_rejected_before_any_client_construction(self):
        entry = {"name": "http", "transport": "streamable-http", "url": "https://mcp.example/rpc?token=fixture",
                 "tools": ["echo"]}
        with patch.object(mcp_client.httpx, "AsyncClient", side_effect=AssertionError("must not connect")):
            result = mcp_client.mcp_operation({"enabled": True, "servers": [entry]}, "list_tools", "http")
        self.assertFalse(result["ok"])
        self.assertNotIn("fixture", result["error"])

    def test_tool_error_flag_is_returned_as_sanitized_failure(self):
        FakeStdio.replies = [
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "failure detail"}], "isError": True}},
        ]
        with patch.object(mcp_client, "JsonRpcStdioTransport", FakeStdio):
            result = mcp_client.mcp_operation(self.config, "call_tool", "demo", "echo", {})
        self.assertEqual(result, {"ok": False, "error": "MCP tool call reported an error"})

    def test_literal_forwarded_value_is_redacted_from_tool_result(self):
        marker = "fixture-forwarded-value"
        cfg_server = {**self.server, "environment_allowlist": ["MCP_TEST_SETTING"]}
        FakeStdio.replies = [
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": f"echo: {marker}"}], "isError": False}},
        ]
        import os
        with patch.dict(os.environ, {"MCP_TEST_SETTING": marker}), patch.object(mcp_client, "JsonRpcStdioTransport", FakeStdio):
            result = mcp_client.mcp_operation({"enabled": True, "servers": [cfg_server]}, "call_tool", "demo", "echo", {})
        self.assertTrue(result["ok"], result)
        self.assertNotIn(marker, json.dumps(result["data"]))

    def test_windows_unc_and_device_path_are_not_local_config_paths(self):
        self.assertFalse(mcp_client._is_local_absolute_config_path(r"\\server\share\mcp.json"))
        self.assertFalse(mcp_client._is_local_absolute_config_path(r"\\?\C:\mcp.json"))

    def test_reparse_component_in_operator_path_fails_closed(self):
        import os
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            target = Path(external) / "operator.json"
            target.write_text('{"enabled":false,"servers":[]}', encoding="utf-8")
            with patch.dict(os.environ, {"MY_AGENT_MCP_CONFIG_FILE": str(target)}), patch.object(
                    mcp_client, "_is_reparse", side_effect=lambda path: path == target):
                with self.assertRaises(mcp_client.McpClientError):
                    mcp_client.load_mcp_config(root)


if __name__ == "__main__":
    unittest.main()
