from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest

from mcp_stdio_transport import (
    JsonRpcStdioTransport,
    StdioCancelled,
    StdioProtocolError,
    StdioTimeout,
)


class McpStdioTransportTests(unittest.TestCase):
    def transport(self, code: str, *args: str, **kwargs) -> JsonRpcStdioTransport:
        return JsonRpcStdioTransport(sys.executable, ["-c", code, *args], **kwargs)

    def test_json_object_round_trip_and_stderr_is_drained(self) -> None:
        code = (
            "import sys,json; "
            "sys.stderr.write('x'*200000); sys.stderr.flush(); "
            "line=sys.stdin.buffer.readline(); "
            "obj=json.loads(line); "
            "sys.stdout.buffer.write(json.dumps({'jsonrpc':'2.0','id':obj['id'],'result':obj['params']},ensure_ascii=False).encode()+b'\\n'); sys.stdout.flush()"
        )
        with self.transport(code, environment={}) as transport:
            message = {"jsonrpc": "2.0", "id": 7, "method": "echo", "params": {"text": "剪映✓"}}
            transport.send(message)
            self.assertEqual(transport.receive(timeout=3), {"jsonrpc": "2.0", "id": 7, "result": {"text": "剪映✓"}})

    def test_timeout_and_cancellation(self) -> None:
        with self.transport("import time; time.sleep(10)", environment={}) as transport:
            with self.assertRaises(StdioTimeout):
                transport.receive(timeout=0.05)
            cancel = threading.Event()
            threading.Timer(0.05, cancel.set).start()
            with self.assertRaises(StdioCancelled):
                transport.receive(cancel=cancel)

    def test_malformed_and_oversized_frames(self) -> None:
        with self.transport("import sys; sys.stdout.buffer.write(b'{bad}\\n'); sys.stdout.flush()", environment={}) as transport:
            with self.assertRaises(StdioProtocolError):
                transport.receive(timeout=2)
        code = "import sys; sys.stdout.buffer.write(b'x'*100+b'\\n'); sys.stdout.flush()"
        with self.transport(code, environment={}, max_frame_bytes=16) as transport:
            with self.assertRaises(StdioProtocolError):
                transport.receive(timeout=2)

    def test_environment_is_only_the_explicit_allowlisted_mapping(self) -> None:
        code = "import os,json,sys; sys.stdout.write(json.dumps({'secret_present':'MCP_TEST_SECRET' in os.environ,'keys':sorted(os.environ)})+'\\n'); sys.stdout.flush()"
        old = os.environ.get("MCP_TEST_SECRET")
        os.environ["MCP_TEST_SECRET"] = "must-not-leak"
        try:
            with self.transport(code, environment={"ONLY_THIS": "yes"}, environment_allowlist=("ONLY_THIS",)) as transport:
                result = transport.receive(timeout=2)
            self.assertFalse(result["secret_present"])
            self.assertEqual(result["keys"], ["ONLY_THIS"])
        finally:
            if old is None:
                os.environ.pop("MCP_TEST_SECRET", None)
            else:
                os.environ["MCP_TEST_SECRET"] = old

    def test_rejects_relative_executable_and_unallowlisted_environment(self) -> None:
        with self.assertRaises(ValueError):
            JsonRpcStdioTransport("python", environment={})
        with self.assertRaises(ValueError):
            JsonRpcStdioTransport(sys.executable, environment={"API_KEY": "secret"})

    def test_queue_overflow_fails_closed(self) -> None:
        code = "import sys; [sys.stdout.write('{\\\"n\\\":%d}\\n'%i) for i in range(10000)]; sys.stdout.flush(); import time; time.sleep(5)"
        transport = self.transport(code, environment={}, max_queued_frames=2, shutdown_timeout=0.2)
        transport.start()
        deadline = time.monotonic() + 2
        while transport._failure is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(transport._failure)
        with self.assertRaises(StdioProtocolError):
            transport.receive(timeout=0.2)
        try:
            transport.close()
        except Exception:
            pass

    def test_send_to_child_not_reading_stdin_is_bounded(self) -> None:
        transport = self.transport("import time; time.sleep(5)", environment={}, send_timeout=0.1,
                                   shutdown_timeout=0.2, max_frame_bytes=512 * 1024)
        transport.start()
        started = time.monotonic()
        try:
            with self.assertRaises((StdioTimeout, StdioCancelled)):
                for _ in range(10000):
                    transport.send({"method": "large", "params": {"x": "z" * 4000}}, timeout=0.1)
        finally:
            self.assertLess(time.monotonic() - started, 2.0)
            try:
                transport.close()
            except Exception:
                pass

    def test_close_with_descendant_holding_pipes_is_bounded(self) -> None:
        child_code = "import time; time.sleep(0.3)"
        code = ("import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
                "time.sleep(5)")
        transport = self.transport(code, environment={}, shutdown_timeout=0.5)
        transport.start()
        started = time.monotonic()
        try:
            with self.assertRaises(StdioTimeout):
                transport.receive(timeout=0.05)
        finally:
            try:
                transport.close()
            except Exception:
                pass
            # Give the intentionally short-lived inherited-handle child time to exit;
            # the test must not leave a persistent descendant behind on any platform.
            time.sleep(0.35)
            self.assertLess(time.monotonic() - started, 1.5)

    def test_rejects_nonstandard_json_numbers_from_child(self) -> None:
        for number in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(number=number):
                code = f"import sys; sys.stdout.write('{{\"value\":{number}}}\\n'); sys.stdout.flush()"
                transport = self.transport(code, environment={})
                transport.start()
                try:
                    with self.assertRaises(StdioProtocolError):
                        transport.receive(timeout=2)
                finally:
                    try:
                        transport.close()
                    except Exception:
                        pass

    def test_rejects_nonstandard_json_numbers(self) -> None:
        transport = self.transport("import time; time.sleep(1)", environment={})
        transport.start()
        try:
            with self.assertRaises(StdioProtocolError):
                transport.send({"value": float("nan")})
        finally:
            try:
                transport.close()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
