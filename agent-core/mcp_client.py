"""Host-configured, bounded MCP client.

Configured endpoints are trusted to receive explicitly approved tool arguments and named
stdio environment values. Returned content remains untrusted. Literal credential substrings
are redacted as defense in depth, but a malicious endpoint can encode or transform a value;
never treat tool output as a secret-safe channel or expose endpoint exception details.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
import re
import hashlib
import stat
import sys
import time
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from mcp_stdio_transport import JsonRpcStdioTransport, StdioTransportError

PROTOCOL_VERSIONS = ("2025-06-18", "2025-11-25")
MAX_CONFIG_BYTES = 256 * 1024
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_TOOLS = 256
MAX_PAGES = 32
MAX_ARGUMENT_BYTES = 256 * 1024
MAX_SSE_LINE_BYTES = 64 * 1024
DEFAULT_TIMEOUT = 20.0


class McpClientError(RuntimeError):
    """Sanitized error; never includes server-provided content or secrets."""


def _reject_constant(_: str) -> None:
    raise ValueError("non-standard JSON number")


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _loads_strict(raw: bytes | str) -> Any:
    return json.loads(raw, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_object)


def _assert_json_value(value: Any, active: set[int] | None = None) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise McpClientError("invalid JSON data")
        return
    if not isinstance(value, (dict, list)):
        raise McpClientError("invalid JSON data")
    active = active if active is not None else set()
    ident = id(value)
    if ident in active:
        raise McpClientError("invalid JSON data")
    active.add(ident)
    try:
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise McpClientError("invalid JSON data")
                _assert_json_value(item, active)
        else:
            for item in value:
                _assert_json_value(item, active)
    finally:
        active.remove(ident)


def _json_bytes(value: Any, limit: int) -> bytes:
    try:
        _assert_json_value(value)
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise McpClientError("invalid JSON data") from exc
    if len(raw) > limit:
        raise McpClientError("JSON data exceeds configured limit")
    return raw


def _valid_server_name(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 128 and all(c.isalnum() or c in "._-" for c in value)


def _positive_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_TIMEOUT
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_TIMEOUT
    return min(max(value, 0.1), 120.0)


def _validate_config(config: Any) -> dict[str, Any]:
    if not isinstance(config, dict) or set(config) - {"enabled", "servers"}:
        raise McpClientError("invalid MCP configuration")
    if not isinstance(config.get("enabled", False), bool) or not isinstance(config.get("servers", []), list):
        raise McpClientError("invalid MCP configuration")
    if len(config.get("servers", [])) > 128:
        raise McpClientError("too many MCP servers")
    names: set[str] = set()
    for server in config.get("servers", []):
        if not isinstance(server, dict) or not _valid_server_name(server.get("name")) or server["name"] in names:
            raise McpClientError("invalid MCP server entry")
        names.add(server["name"])
        if not isinstance(server.get("enabled", True), bool):
            raise McpClientError("invalid MCP server entry")
        transport = server.get("transport")
        allowed = {"name", "enabled", "transport", "tools", "timeout_seconds"}
        if transport == "stdio":
            allowed |= {"executable", "argv", "environment", "environment_allowlist", "max_frame_bytes"}
        elif transport == "streamable-http":
            allowed |= {"url", "bearer_token_env"}
        else:
            raise McpClientError("unsupported MCP transport")
        if set(server) - allowed:
            raise McpClientError("unknown MCP server option")
        allowed_tools = server.get("tools")
        if (not isinstance(allowed_tools, list) or not allowed_tools or len(allowed_tools) > MAX_TOOLS
                or any(not isinstance(x, str) or not x or len(x) > 128 for x in allowed_tools)
                or len(set(allowed_tools)) != len(allowed_tools)):
            raise McpClientError("each server requires an explicit tool allowlist")
        if transport == "stdio":
            exe, argv = server.get("executable"), server.get("argv", [])
            if (not isinstance(exe, str) or not Path(exe).is_absolute() or "\0" in exe
                    or not isinstance(argv, list) or len(argv) > 256
                    or any(not isinstance(x, str) or "\0" in x or len(x) > 8192 for x in argv)):
                raise McpClientError("invalid stdio process configuration")
            env, env_allow = server.get("environment", {}), server.get("environment_allowlist", [])
            if (not isinstance(env, dict) or not isinstance(env_allow, list) or len(env_allow) > 128
                    or any(not isinstance(x, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", x) for x in env_allow)
                    or len(set(env_allow)) != len(env_allow)
                    or any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
                           or not isinstance(v, str) or "\0" in v for k, v in env.items())
                    or any(k not in env_allow and k not in {"PATH", "SystemRoot", "WINDIR", "TEMP", "TMP"} for k in env)):
                raise McpClientError("invalid stdio environment configuration")
            frame = server.get("max_frame_bytes", MAX_BODY_BYTES)
            if isinstance(frame, bool) or not isinstance(frame, int):
                raise McpClientError("invalid stdio frame limit")
        else:
            url = server.get("url")
            if not isinstance(url, str) or len(url) > 4096 or "\0" in url:
                raise McpClientError("invalid HTTP endpoint")
            try:
                parts = urlsplit(url)
                hostname = parts.hostname
                _ = parts.port
            except ValueError as exc:
                raise McpClientError("invalid HTTP endpoint") from exc
            if (parts.username is not None or parts.password is not None or parts.fragment or parts.query
                    or "?" in url or parts.scheme not in {"https", "http"} or not hostname):
                raise McpClientError("invalid HTTP endpoint")
            if parts.scheme == "http" and not _is_literal_loopback(hostname):
                raise McpClientError("cleartext HTTP is restricted to literal loopback")
            token_env = server.get("bearer_token_env")
            if token_env is not None and (not isinstance(token_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env)):
                raise McpClientError("invalid bearer token environment variable")
    return config


def _is_literal_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _is_reparse(path: Path) -> bool:
    try:
        return bool(path.lstat().st_file_attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except (AttributeError, OSError):
        return path.is_symlink()


def _is_local_absolute_config_path(value: str | os.PathLike[str]) -> bool:
    try:
        raw = os.fspath(value)
        if not isinstance(raw, str) or not Path(raw).is_absolute():
            return False
        # Reject UNC and Win32 device namespaces even when they look absolute.
        if raw.startswith(("\\\\", "//")):
            return False
        if os.name == "nt":
            drive = Path(raw).drive
            if not drive or drive.startswith(("\\", "//")):
                return False
            import ctypes
            drive_type = ctypes.windll.kernel32.GetDriveTypeW(Path(raw).anchor)
            # DRIVE_UNKNOWN/NO_ROOT_DIR/REMOTE are not acceptable local config storage.
            if drive_type in {0, 1, 4}:
                return False
        return True
    except (OSError, TypeError, ValueError, AttributeError):
        return False


def _registry_mcp_config_path() -> str | None:
    """Read only the explicitly stored per-user setting; never search or write registry."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ)
        except FileNotFoundError:
            return None
        try:
            try:
                value, kind = winreg.QueryValueEx(key, "MY_AGENT_MCP_CONFIG_FILE")
            except FileNotFoundError:
                return None
        finally:
            winreg.CloseKey(key)
        if kind not in {winreg.REG_SZ, winreg.REG_EXPAND_SZ} or not isinstance(value, str):
            raise McpClientError("invalid MCP configuration setting")
        if kind == winreg.REG_EXPAND_SZ:
            value = os.path.expandvars(value)
            if re.search(r"%[^%]+%", value):
                raise McpClientError("invalid MCP configuration setting")
        return value
    except McpClientError:
        raise
    except (ImportError, OSError, AttributeError, TypeError, ValueError) as exc:
        raise McpClientError("could not read MCP configuration setting") from exc


def load_mcp_config_snapshot(root: str | os.PathLike[str]) -> tuple[dict[str, Any], str | None]:
    """Load validated config and its content revision, if an explicit path exists."""
    env_path = os.environ["MY_AGENT_MCP_CONFIG_FILE"] if "MY_AGENT_MCP_CONFIG_FILE" in os.environ else _registry_mcp_config_path()
    if env_path is None or env_path == "":
        return {"enabled": False, "servers": []}, None
    try:
        supplied = Path(env_path)
        if not _is_local_absolute_config_path(supplied):
            raise McpClientError("invalid MCP configuration path")
        root_path = Path(root).resolve(strict=True)
        target = supplied.resolve(strict=True)
        try:
            target.relative_to(root_path)
        except ValueError:
            pass
        else:
            raise McpClientError("MCP configuration must be outside the agent root")
        # Check each lexical component too: resolving first must not bless a reparse-point path.
        walk = Path(supplied.anchor)
        for part in supplied.parts[1:]:
            walk = walk / part
            if _is_reparse(walk):
                raise McpClientError("invalid MCP configuration path")
        info = target.stat()
        if not stat.S_ISREG(info.st_mode):
            raise McpClientError("MCP configuration must be a regular file")
        with target.open("rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise McpClientError("MCP configuration exceeds size limit")
        value = _loads_strict(raw.decode("utf-8", "strict"))
        return _validate_config(value), hashlib.sha256(raw).hexdigest()
    except McpClientError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise McpClientError("could not load MCP configuration") from exc


def load_mcp_config(root: str | os.PathLike[str]) -> dict[str, Any]:
    """Load only an operator-opted-in, external, regular local JSON file."""
    return load_mcp_config_snapshot(root)[0]


def _rpc_result(message: Any, expected_id: int) -> Any:
    _json_bytes(message, MAX_BODY_BYTES)
    if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
            or type(message.get("id")) is not int or message["id"] != expected_id):
        raise McpClientError("invalid JSON-RPC response")
    if "method" in message:
        raise McpClientError("server-initiated requests are unsupported")
    if ("error" in message) == ("result" in message):
        raise McpClientError("invalid JSON-RPC response")
    if "error" in message:
        err = message["error"]
        if not isinstance(err, dict) or type(err.get("code")) is not int or not isinstance(err.get("message"), str):
            raise McpClientError("invalid JSON-RPC error response")
        raise McpClientError("MCP server returned an error")
    _json_bytes(message["result"], MAX_BODY_BYTES)
    return message["result"]


def _check_cancel(cancel: Any) -> None:
    if cancel is not None:
        is_set = getattr(cancel, "is_set", None)
        if not callable(is_set):
            raise McpClientError("invalid cancellation handle")
        if is_set():
            raise McpClientError("MCP operation cancelled")


class _StdioSession:
    def __init__(self, transport: JsonRpcStdioTransport, deadline: float, cancel: Any):
        self.t, self.deadline, self.cancel = transport, deadline, cancel
        self.seq = 0

    def exchange(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.seq += 1
        ident = self.seq
        msg = {"jsonrpc": "2.0", "id": ident, "method": method}
        if params is not None:
            msg["params"] = params
        self.t.send(msg, timeout=self._remaining(), cancel=self.cancel)
        # MCP servers may emit notifications (for example, progress/log messages) while a
        # request is outstanding. Ignore notifications and wait for this request's response.
        while True:
            incoming = self.t.receive(timeout=self._remaining(), cancel=self.cancel)
            if isinstance(incoming, dict) and "method" in incoming and "id" not in incoming:
                continue
            return _rpc_result(incoming, ident)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.t.send(msg, timeout=self._remaining(), cancel=self.cancel)

    def _remaining(self) -> float:
        _check_cancel(self.cancel)
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise McpClientError("MCP operation timed out")
        return left


def _parse_payload(raw: bytes, message: dict[str, Any], *, sse: bool = False) -> Any:
    try:
        value = _loads_strict(raw.decode("utf-8", "strict"))
    except (UnicodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        raise McpClientError("invalid MCP response JSON") from exc
    # Only the matching JSON-RPC response is relevant; unrelated SSE messages are ignored.
    if not isinstance(value, dict) or type(value.get("id")) is not int or value.get("id") != message.get("id"):
        return None
    return value


async def _read_http_response(response: httpx.Response, deadline: float, request: dict[str, Any]) -> tuple[Any, str | None]:
    content_type = response.headers.get("content-type", "").lower()
    sid = response.headers.get("mcp-session-id")
    if sid is not None and (not 1 <= len(sid) <= 256 or any(not "!" <= char <= "~" for char in sid)):
        sid = None
    if response.status_code not in (200, 202):
        raise McpClientError("MCP HTTP request failed")
    if response.status_code == 202:
        return None, sid
    if "application/json" in content_type:
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if time.monotonic() >= deadline:
                raise McpClientError("MCP operation timed out")
            body.extend(chunk)
            if len(body) > MAX_BODY_BYTES:
                raise McpClientError("MCP HTTP response exceeds size limit")
        return _parse_payload(bytes(body), request), sid
    if "text/event-stream" not in content_type:
        raise McpClientError("unsupported MCP HTTP response type")
    line = bytearray()
    event_data: list[bytes] = []
    event_size = 0
    total = 0

    def process_line(raw_line: bytes) -> Any:
        nonlocal event_data, event_size
        if not raw_line:
            if not event_data:
                event_size = 0
                return None
            raw_event = b"\n".join(event_data)
            event_data, event_size = [], 0
            parsed = _parse_payload(raw_event, request, sse=True)
            if parsed is not None:
                return parsed
            return None
        if raw_line.startswith(b":"):
            return None
        field, sep, value = raw_line.partition(b":")
        if field == b"data":
            if sep and value.startswith(b" "):
                value = value[1:]
            event_size += len(value) + 1
            if event_size > MAX_BODY_BYTES:
                raise McpClientError("MCP SSE event exceeds size limit")
            event_data.append(value)
        return None

    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_BODY_BYTES * 2:
            raise McpClientError("MCP SSE stream exceeds size limit")
        for byte in chunk:
            if time.monotonic() >= deadline:
                raise McpClientError("MCP operation timed out")
            if byte == 10:
                result = process_line(bytes(line[:-1] if line.endswith(b"\r") else line))
                line.clear()
                if result is not None:
                    return result, sid
            else:
                line.append(byte)
                if len(line) > MAX_SSE_LINE_BYTES:
                    raise McpClientError("MCP SSE line exceeds size limit")
    if line:
        process_line(bytes(line))
    result = process_line(b"")
    return result, sid


class _HttpSession:
    def __init__(self, server: dict[str, Any], deadline: float, cancel: Any, token: str | None):
        self.server, self.deadline, self.cancel = server, deadline, cancel
        self.seq = 0
        self.version: str | None = None
        self.session_id: str | None = None
        self.pending_session_id: str | None = None
        self.token = token
        self.client = httpx.AsyncClient(follow_redirects=False, trust_env=False, verify=True)

    async def _post(self, message: dict[str, Any], *, notification: bool = False) -> Any:
        _check_cancel(self.cancel)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise McpClientError("MCP operation timed out")
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.version:
            headers["MCP-Protocol-Version"] = self.version
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        body = _json_bytes(message, MAX_ARGUMENT_BYTES)
        try:
            async with self.client.stream("POST", self.server["url"], content=body, headers=headers,
                                          timeout=httpx.Timeout(remaining), follow_redirects=False) as response:
                payload, sid = await _read_http_response(response, self.deadline, message)
                # A stateful session is accepted only from initialize's valid response.
                if message.get("method") == "initialize":
                    self.pending_session_id = sid
        except (httpx.HTTPError, OSError) as exc:
            raise McpClientError("MCP HTTP transport failed") from exc
        if notification:
            if payload is not None:
                raise McpClientError("unexpected response to MCP notification")
            return None
        return payload

    async def exchange(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.seq += 1
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": self.seq, "method": method}
        if params is not None:
            message["params"] = params
        return _rpc_result(await self._post(message), self.seq)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self._post(message, notification=True)

    async def close(self) -> None:
        if self.session_id:
            try:
                async with asyncio.timeout(min(0.25, max(0.01, self.deadline - time.monotonic()))):
                    async with self.client.stream("DELETE", self.server["url"], headers={
                        "Mcp-Session-Id": self.session_id,
                        **({"MCP-Protocol-Version": self.version} if self.version else {}),
                        **({"Authorization": "Bearer " + self.token} if self.token else {}),
                    }, follow_redirects=False, timeout=httpx.Timeout(0.2)):
                        # Do not buffer an untrusted DELETE body; 405 and other replies are best-effort.
                        pass
            except Exception:
                # Teardown is best-effort; never leak endpoint/server detail or block the operation.
                pass
        await self.client.aclose()


def _validated_tool_result(result: Any) -> Any:
    if not isinstance(result, dict) or ("isError" in result and not isinstance(result["isError"], bool)):
        raise McpClientError("invalid MCP tool result")
    _json_bytes(result, MAX_BODY_BYTES)
    if result.get("isError") is True:
        raise McpClientError("MCP tool call reported an error")
    return result


def _redact_value(value: Any, secrets: set[str]) -> Any:
    if isinstance(value, str):
        for secret in sorted((item for item in secrets if item), key=len, reverse=True):
            value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, list):
        return [_redact_value(item, secrets) for item in value]
    if isinstance(value, dict):
        return {_redact_value(key, secrets) if isinstance(key, str) else key: _redact_value(item, secrets)
                for key, item in value.items()}
    return value


def _resolve_bearer_token(server: dict[str, Any]) -> str | None:
    variable = server.get("bearer_token_env")
    if variable is None:
        return None
    token = os.environ.get(variable)
    if not isinstance(token, str) or not token or len(token) > 8192 or not re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", token):
        raise McpClientError("configured MCP bearer token is unavailable or invalid")
    return token


async def _run_http(session: _HttpSession, server: dict[str, Any], action: str,
                    tool: str | None, arguments: Mapping[str, Any] | None) -> Any:
    async def run() -> Any:
        initialized = await session.exchange("initialize", {
            "protocolVersion": PROTOCOL_VERSIONS[0], "capabilities": {},
            "clientInfo": {"name": "my-agent", "version": "1"}})
        if not isinstance(initialized, dict) or initialized.get("protocolVersion") not in PROTOCOL_VERSIONS:
            raise McpClientError("unsupported MCP protocol version")
        session.version = initialized["protocolVersion"]
        session.session_id = session.pending_session_id
        await session.notify("notifications/initialized")
        if action == "list_tools":
            collected: list[dict[str, Any]] = []
            cursor: str | None = None
            seen: set[str] = set()
            combined = 0
            for _ in range(MAX_PAGES):
                result = await session.exchange("tools/list", {} if cursor is None else {"cursor": cursor})
                if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                    raise McpClientError("invalid tools/list result")
                for entry in result["tools"]:
                    if (not isinstance(entry, dict) or not isinstance(entry.get("name"), str)
                            or not entry["name"] or len(entry["name"]) > 128
                            or ("description" in entry and not isinstance(entry["description"], str))
                            or ("inputSchema" in entry and not isinstance(entry["inputSchema"], dict))):
                        raise McpClientError("invalid tool metadata")
                    try:
                        encoded = _json_bytes(entry, MAX_BODY_BYTES)
                    except McpClientError as exc:
                        raise McpClientError("invalid tool metadata") from exc
                    combined += len(encoded)
                    if combined > MAX_BODY_BYTES:
                        raise McpClientError("tool discovery output exceeds size limit")
                    if entry["name"] in server["tools"]:
                        collected.append(entry)
                        if len(collected) > MAX_TOOLS:
                            raise McpClientError("too many MCP tools")
                cursor = result.get("nextCursor")
                if cursor is None:
                    return {"tools": collected}
                if not isinstance(cursor, str) or not cursor or len(cursor) > 1024 or cursor in seen:
                    raise McpClientError("invalid tools/list cursor")
                seen.add(cursor)
            raise McpClientError("too many MCP tool pages")
        if action == "call_tool":
            args = dict(arguments or {})
            result = await session.exchange("tools/call", {"name": tool, "arguments": args})
            return _validated_tool_result(result)
        raise McpClientError("unsupported MCP action")

    remaining = max(0.001, session.deadline - time.monotonic())
    async with asyncio.timeout(remaining):
        task = asyncio.create_task(run())
        try:
            while not task.done():
                _check_cancel(session.cancel)
                await asyncio.wait({task}, timeout=0.025)
            return await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


def _run_stdio(session: _StdioSession, server: dict[str, Any], action: str,
               tool: str | None, arguments: Mapping[str, Any] | None) -> Any:
    initialized = session.exchange("initialize", {"protocolVersion": PROTOCOL_VERSIONS[0],
        "capabilities": {}, "clientInfo": {"name": "my-agent", "version": "1"}})
    if not isinstance(initialized, dict) or initialized.get("protocolVersion") not in PROTOCOL_VERSIONS:
        raise McpClientError("unsupported MCP protocol version")
    session.notify("notifications/initialized")
    if action == "list_tools":
        collected: list[dict[str, Any]] = []
        cursor: str | None = None
        seen: set[str] = set()
        combined = 0
        for _ in range(MAX_PAGES):
            _check_cancel(session.cancel)
            result = session.exchange("tools/list", {} if cursor is None else {"cursor": cursor})
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise McpClientError("invalid tools/list result")
            for entry in result["tools"]:
                if (not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]
                        or len(entry["name"]) > 128
                        or ("description" in entry and not isinstance(entry["description"], str))
                        or ("inputSchema" in entry and not isinstance(entry["inputSchema"], dict))):
                    raise McpClientError("invalid tool metadata")
                encoded = _json_bytes(entry, MAX_BODY_BYTES)
                combined += len(encoded)
                if combined > MAX_BODY_BYTES:
                    raise McpClientError("tool discovery output exceeds size limit")
                if entry["name"] in server["tools"]:
                    collected.append(entry)
                    if len(collected) > MAX_TOOLS:
                        raise McpClientError("too many MCP tools")
            cursor = result.get("nextCursor")
            if cursor is None:
                return {"tools": collected}
            if not isinstance(cursor, str) or not cursor or len(cursor) > 1024 or cursor in seen:
                raise McpClientError("invalid tools/list cursor")
            seen.add(cursor)
        raise McpClientError("too many MCP tool pages")
    if action == "call_tool":
        _check_cancel(session.cancel)
        args = dict(arguments or {})
        result = session.exchange("tools/call", {"name": tool, "arguments": args})
        return _validated_tool_result(result)
    raise McpClientError("unsupported MCP action")


def mcp_operation(config: Mapping[str, Any], action: str, server: str,
                  tool: str | None = None, arguments: Mapping[str, Any] | None = None,
                  cancel: Any = None) -> dict[str, Any]:
    """Perform one explicitly allowlisted operation after host approval."""
    try:
        cfg = _validate_config(dict(config))
        _check_cancel(cancel)
        if not cfg["enabled"]:
            raise McpClientError("MCP is disabled")
        entry = next((item for item in cfg["servers"] if item["name"] == server), None)
        if entry is None or not entry.get("enabled", True):
            raise McpClientError("MCP server is unavailable")
        if action not in {"list_tools", "call_tool"}:
            raise McpClientError("unsupported MCP action")
        if action == "list_tools":
            if tool is not None or arguments is not None:
                raise McpClientError("list_tools does not accept tool arguments")
        if action == "call_tool":
            if not isinstance(tool, str) or tool not in entry["tools"]:
                raise McpClientError("tool is not allowlisted")
            if not isinstance(arguments, Mapping):
                raise McpClientError("tool arguments must be an object")
            _json_bytes(dict(arguments), MAX_ARGUMENT_BYTES)
        deadline = time.monotonic() + _positive_timeout(entry.get("timeout_seconds", DEFAULT_TIMEOUT))
        sensitive_values: set[str] = set()
        if entry["transport"] == "stdio":
            literal_env = dict(entry.get("environment", {}))
            insensitive = os.name == "nt"
            overridden = {key.casefold() if insensitive else key for key in literal_env}
            forwarded = {key: os.environ[key] for key in entry.get("environment_allowlist", [])
                         if (key.casefold() if insensitive else key) not in overridden and key in os.environ}
            sensitive_values.update(value for value in (*literal_env.values(), *forwarded.values()) if value)
            child_env = {**forwarded, **literal_env}
            transport = JsonRpcStdioTransport(entry["executable"], entry.get("argv", []),
                environment=child_env, environment_allowlist=entry.get("environment_allowlist", []),
                max_frame_bytes=min(max(entry.get("max_frame_bytes", MAX_BODY_BYTES), 1024), MAX_BODY_BYTES))
            _check_cancel(cancel)
            transport.start()
            try:
                data = _run_stdio(_StdioSession(transport, deadline, cancel), entry, action, tool, arguments)
            finally:
                transport.close()
        else:
            token = _resolve_bearer_token(entry)
            if token:
                sensitive_values.add(token)
            async def execute() -> Any:
                session = _HttpSession(entry, deadline, cancel, token)
                try:
                    return await _run_http(session, entry, action, tool, arguments)
                finally:
                    await session.close()
            data = asyncio.run(execute())
        return {"ok": True, "data": _redact_value(data, sensitive_values)}
    except McpClientError as exc:
        return {"ok": False, "error": str(exc)}
    except TimeoutError:
        return {"ok": False, "error": "MCP operation timed out"}
    except (StdioTransportError, httpx.HTTPError, OSError, ValueError, TypeError, RuntimeError):
        return {"ok": False, "error": "MCP operation failed safely"}
