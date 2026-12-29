"""Approved, loopback-only browser verification for local development pages."""
from __future__ import annotations

import hashlib
import ipaddress
import mimetypes
import re
import stat
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

_AGENT_CORE = __import__("pathlib").Path(__file__).resolve().parents[2]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from tools.schema import ToolResult, tool_fail, tool_ok

TOOL_NAME = "verify_local_web"
_ALLOWED_PORTS = frozenset({3000, 4173, 4200, 5000, 5173, 5174, 5500, 8000, 8080, 8888})
_MAX_ACTIONS = 12
_MAX_SCREENSHOT_BYTES = 1_500_000
_MAX_DOM_CHARS = 24_000
_MAX_ERRORS = 40
_MAX_NETWORK = 80
_MAX_STATIC_RESOURCE_BYTES = 4_000_000
_STATIC_EXTENSIONS = frozenset({".html", ".htm", ".css", ".js", ".mjs", ".json", ".svg",
                                ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
                                ".woff", ".woff2", ".ttf", ".otf"})
_SENSITIVE_COMPONENT = re.compile(
    r"^(?:\.env(?:\..*)?|\.git|\.hg|\.svn|\.ssh|\.aws|\.azure|\.config|\.docker|\.kube|credentials?|secrets?|private|tokens?)$", re.I,
)
_SENSITIVE_FILE = re.compile(r"(?:secret|credential|password|token|private[_-]?key|id_rsa|id_ed25519|\.(?:pem|key|p12|pfx))", re.I)
_STATIC_ORIGIN = ("http", "127.0.0.1", 5173)
_STATIC_URL = "http://127.0.0.1:5173/"


def _validated_origin(url: Any) -> tuple[str, tuple[str, str, int]]:
    if not isinstance(url, str) or not url.strip() or len(url) > 2048:
        raise ValueError("url must be a non-empty local development URL")
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port or (80 if parsed.scheme == "http" else 443)
    except ValueError as exc:
        raise ValueError("url is malformed") from exc
    host = (parsed.hostname or "").casefold().rstrip(".")
    if parsed.scheme != "http" or parsed.username is not None or parsed.password is not None:
        raise ValueError("only plain HTTP loopback development URLs are allowed")
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("destination must use a literal loopback IP address") from exc
    if not address.is_loopback:
        raise ValueError("only loopback IP destinations are allowed")
    if port not in _ALLOWED_PORTS:
        raise ValueError("destination port is not on the local development allowlist")
    if parsed.netloc.endswith(":") or parsed.fragment:
        raise ValueError("url must not contain an empty port or fragment")
    netloc = f"[{host}]" if ":" in host else host
    normalized = urlunsplit(("http", f"{netloc}:{port}", parsed.path or "/", parsed.query, ""))
    return normalized, ("http", host, port)


def _sensitive_static_path(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return True
    return any(_SENSITIVE_COMPONENT.fullmatch(part) or _SENSITIVE_FILE.search(part)
               for part in relative.parts)


def _resolve_static_entry(raw: Any, paths: Any) -> tuple[Path, Path, str]:
    """Resolve one authorized HTML entry; workspace project binding is enforced by the executor."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        raise ValueError("path must name one local HTML file")
    text = raw.strip()
    if "\\" in text or "\x00" in text:
        raise ValueError("static path must use safe forward-slash components")
    if text.casefold().startswith("workspace/"):
        parts = text.split("/")
        if (len(parts) < 3 or parts[0].casefold() != "workspace"
                or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", parts[1], re.I) is None
                or any(part in {"", ".", ".."} for part in parts[2:])):
            raise ValueError("workspace path must be workspace/<id>/... without traversal")
        if any(_SENSITIVE_COMPONENT.fullmatch(part) or _SENSITIVE_FILE.search(part) for part in parts[2:]):
            raise ValueError("sensitive workspace paths cannot be rendered in a browser")
        from paths import PathError
        try:
            workspace_root = paths.workspace.resolve(strict=True)
            lexical = workspace_root.joinpath(*parts[1:])
            cursor = workspace_root
            for component in parts[1:]:
                cursor = cursor / component
                try:
                    item = cursor.lstat()
                except FileNotFoundError:
                    continue
                if cursor.is_symlink() or getattr(item, "st_file_attributes", 0) & 0x400:
                    raise ValueError("workspace static path traverses a link or reparse point")
            entry = paths.resolve_under_workspace("/".join(parts[1:]), must_exist=True)
        except (PathError, OSError, ValueError) as exc:
            raise ValueError("workspace static file is not readable under its project root") from exc
        logical_prefix = "/".join(parts)
    elif text.casefold().startswith("host:"):
        host_relative = text.split("/", 1)[1] if "/" in text else ""
        if any(_SENSITIVE_COMPONENT.fullmatch(part) or _SENSITIVE_FILE.search(part)
               for part in host_relative.split("/") if part):
            raise ValueError("sensitive host paths cannot be rendered in a browser")
        from host_text import resolve_host_text_path
        try:
            resolved = resolve_host_text_path(paths, text, write=False, must_exist=True)
        except Exception as exc:
            raise ValueError("host static path is not authorized for reading") from exc
        entry = resolved.absolute
        logical_prefix = text
    else:
        raise ValueError("path must use workspace/<id>/... or host:<id>/... form")
    if entry.suffix.casefold() not in {".html", ".htm"}:
        raise ValueError("static entry path must be an .html or .htm file")
    info = entry.lstat()
    if (not stat.S_ISREG(info.st_mode) or entry.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_nlink != 1
            or info.st_size > _MAX_STATIC_RESOURCE_BYTES):
        raise ValueError("static entry must be a small regular file without links")
    root = entry.parent.resolve(strict=True)
    canonical_entry = entry.resolve(strict=True)
    if canonical_entry.parent != root or _sensitive_static_path(canonical_entry, root):
        raise ValueError("static entry is outside its authorized directory or is sensitive")
    return canonical_entry, root, logical_prefix


def _read_static_resource(root: Path, request_url: str, entry: Path) -> tuple[bytes, str] | None:
    """Read one nonsymlink static file directly beside the selected HTML file."""
    try:
        parsed = urlsplit(request_url)
        host = (parsed.hostname or "").casefold()
        port = parsed.port or (80 if parsed.scheme == "http" else 443)
        if (parsed.scheme, host, port) != _STATIC_ORIGIN or parsed.username or parsed.password:
            return None
        decoded = unquote(parsed.path, errors="strict")
    except (ValueError, UnicodeError):
        return None
    if "\\" in decoded or "\x00" in decoded:
        return None
    if decoded in {"", "/"}:
        target = entry
    else:
        parts = decoded.lstrip("/").split("/")
        if len(parts) != 1 or any(part in {"", ".", ".."} for part in parts):
            return None
        target = root / parts[0]
    try:
        if target.suffix.casefold() not in _STATIC_EXTENSIONS or _sensitive_static_path(target, root):
            return None
        info = target.lstat()
        if (not stat.S_ISREG(info.st_mode) or target.is_symlink()
                or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_nlink != 1
                or info.st_size > _MAX_STATIC_RESOURCE_BYTES or target.resolve(strict=True).parent != root):
            return None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(target), flags)
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            body = stream.read(_MAX_STATIC_RESOURCE_BYTES + 1)
        if ((opened.st_dev, opened.st_ino, opened.st_size) != (info.st_dev, info.st_ino, info.st_size)
                or len(body) != info.st_size or target.lstat().st_ino != info.st_ino):
            return None
    except OSError:
        return None
    content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if content_type.startswith("text/") or content_type in {"application/javascript", "application/json", "image/svg+xml"}:
        content_type += "; charset=utf-8"
    return body, content_type


def _network_label(url: str) -> str:
    try:
        p = urlsplit(url)
        host = (p.hostname or "")[:200]
        port = p.port
        path = p.path[:300]
        return f"{p.scheme}://{host}{':' + str(port) if port else ''}{path}"
    except Exception:
        return "<unavailable>"


def _fail(message: str, code: str, started: float) -> ToolResult:
    return tool_fail(TOOL_NAME, code, message, duration_ms=int((time.perf_counter() - started) * 1000))


def run(arguments: dict[str, Any], *, cancel_event: Any | None = None, paths: Any | None = None, session_dir: Path | None = None) -> ToolResult:
    started = time.perf_counter()
    has_url = isinstance(arguments.get("url"), str) and bool(arguments.get("url", "").strip())
    has_path = isinstance(arguments.get("path"), str) and bool(arguments.get("path", "").strip())
    if has_url == has_path:
        return _fail("provide exactly one of url or path", "validation_error", started)
    static_entry = static_root = None
    source_path = None
    try:
        if has_path:
            if paths is None:
                raise ValueError("static path requires an authorized workspace/host path context")
            static_entry, static_root, source_path = _resolve_static_entry(arguments.get("path"), paths)
            url, origin = _STATIC_URL, _STATIC_ORIGIN
        else:
            url, origin = _validated_origin(arguments.get("url"))
    except (ValueError, OSError, PermissionError) as exc:
        return _fail(str(exc), "blocked_host" if has_url else "permission_denied", started)

    actions = arguments.get("actions", [])
    if not isinstance(actions, list) or len(actions) > _MAX_ACTIONS:
        return _fail("actions must be an array with at most 12 entries", "validation_error", started)
    viewport = arguments.get("viewport", {})
    if not isinstance(viewport, dict):
        return _fail("viewport must be an object", "validation_error", started)
    width, height = viewport.get("width", 1280), viewport.get("height", 800)
    if (not isinstance(width, int) or isinstance(width, bool) or not 320 <= width <= 1920
            or not isinstance(height, int) or isinstance(height, bool) or not 240 <= height <= 1200):
        return _fail("viewport dimensions are outside the supported range", "validation_error", started)
    take_screenshot = arguments.get("screenshot", True)
    if not isinstance(take_screenshot, bool):
        return _fail("screenshot must be boolean", "validation_error", started)
    validated_actions: list[tuple[str, str, str | None]] = []
    for action in actions:
        if not isinstance(action, dict) or set(action) - {"type", "selector", "value"}:
            return _fail("each action must contain only type, selector, and optional value", "validation_error", started)
        kind, selector, value = action.get("type"), action.get("selector"), action.get("value")
        if kind not in {"click", "fill", "select", "check", "uncheck"}:
            return _fail("unsupported interaction type", "validation_error", started)
        if not isinstance(selector, str) or not selector.strip() or len(selector) > 300:
            return _fail("action selector is missing or too long", "validation_error", started)
        if kind in {"fill", "select"} and (not isinstance(value, str) or len(value) > 2000):
            return _fail(f"{kind} requires a string value up to 2000 characters", "validation_error", started)
        if kind not in {"fill", "select"} and value is not None:
            return _fail(f"{kind} does not accept a value", "validation_error", started)
        validated_actions.append((kind, selector, value))

    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception:
        return _fail("Playwright is unavailable; install scripts/requirements-optional.txt in the agent .venv", "dependency_unavailable", started)

    errors: list[str] = []
    network: list[dict[str, Any]] = []
    blocked: list[str] = []
    blocked_websockets: list[str] = []
    final_url = url
    title = ""
    dom_excerpt = ""
    screenshot = None
    screenshot_digest = None
    page_errors = errors
    def add_error(text: str) -> None:
        if len(errors) < _MAX_ERRORS:
            errors.append(str(text)[:1000])

    try:
        with sync_playwright() as p:
            # A new browser and context per call: no persistent profile, cookies, or shared state.
            chromium_path = Path(p.chromium.executable_path)
            try:
                if chromium_path.is_file():
                    browser = p.chromium.launch(headless=True, timeout=10_000)
                else:
                    browser = p.chromium.launch(channel="msedge", headless=True, timeout=10_000)
            except Exception as chromium_error:
                try:
                    browser = p.chromium.launch(channel="msedge", headless=True, timeout=10_000)
                except Exception as edge_error:
                    raise RuntimeError(f"Playwright Chromium and system Edge unavailable ({type(chromium_error).__name__}; {type(edge_error).__name__})") from edge_error
            try:
                context = browser.new_context(viewport={"width": width, "height": height},
                                              accept_downloads=False, service_workers="block")
                page = context.new_page()
                page.on("pageerror", lambda exc: add_error(f"pageerror: {exc}"))
                page.on("console", lambda msg: add_error(f"console.error: {msg.text}") if msg.type == "error" else None)
                page.on("requestfailed", lambda req: add_error(f"requestfailed: {_network_label(req.url)} ({req.failure or 'failed'})"))
                page.on("response", lambda res: network.append({"url": _network_label(res.url), "status": res.status}) if len(network) < _MAX_NETWORK else None)

                def guard(route: Any) -> None:
                    req_url = route.request.url
                    try:
                        purl = urlsplit(req_url)
                        host = (purl.hostname or "").casefold().rstrip(".")
                        req_port = purl.port or (80 if purl.scheme == "http" else 443)
                        allowed = purl.scheme == "http" and (purl.scheme, host, req_port) == origin
                    except ValueError:
                        allowed = False
                    if static_entry is not None:
                        resource = (_read_static_resource(static_root, req_url, static_entry)
                                    if allowed and route.request.method in {"GET", "HEAD"} else None)
                        if resource is None:
                            blocked.append(_network_label(req_url))
                            route.abort("blockedbyclient")
                        else:
                            body, content_type = resource
                            route.fulfill(status=200, content_type=content_type,
                                          body=b"" if route.request.method == "HEAD" else body)
                    elif allowed and route.request.method in {"GET", "HEAD"}:
                        headers = {key: value for key, value in route.request.headers.items()
                                   if key.casefold() not in {"cookie", "authorization", "proxy-authorization"}}
                        # Do not let Playwright's browser-side continue follow a 30x
                        # before our origin check sees the redirected request.
                        response = route.fetch(headers=headers, max_redirects=0, timeout=10_000)
                        location = response.headers.get("location", "") if 300 <= response.status < 400 else ""
                        if location:
                            redirected = urlsplit(urljoin(req_url, location))
                            redirected_port = redirected.port or (80 if redirected.scheme == "http" else 443)
                            redirected_origin = (redirected.scheme, (redirected.hostname or "").casefold().rstrip("."), redirected_port)
                            if redirected_origin != origin:
                                blocked.append(_network_label(urljoin(req_url, location)))
                                route.fulfill(status=502, content_type="text/plain", body="cross-origin redirect blocked")
                                return
                        route.fulfill(response=response)
                    else:
                        blocked.append(_network_label(req_url))
                        route.abort("blockedbyclient")
                context.route("**/*", guard)
                def block_websocket(ws_route: Any) -> None:
                    blocked_websockets.append(_network_label(ws_route.url))
                    ws_route.close(code=1008, reason="websocket traffic is blocked")
                context.route_web_socket("**/*", block_websocket)
                page.on("popup", lambda popup: popup.close())
                try:
                    response = page.goto(url, wait_until="domcontentloaded", timeout=15_000)
                except Exception as exc:
                    if not blocked:
                        raise
                    response = None
                    add_error(f"navigation stopped by network policy: {type(exc).__name__}")
                if cancel_event is not None and cancel_event.is_set():
                    return _fail("browser verification was cancelled", "cancelled", started)
                if response is None:
                    add_error("navigation completed without an HTTP response")
                for kind, selector, value in validated_actions:
                    if cancel_event is not None and cancel_event.is_set():
                        return _fail("browser verification was cancelled", "cancelled", started)
                    locator = page.locator(selector).first
                    if kind == "click":
                        locator.click(timeout=3000)
                    elif kind == "fill":
                        locator.fill(value, timeout=3000)
                    elif kind == "select":
                        locator.select_option(value, timeout=3000)
                    elif kind == "check":
                        locator.check(timeout=3000)
                    else:
                        locator.uncheck(timeout=3000)
                final_url = page.url
                title = page.title()[:500]
                dom_excerpt = page.content()[:_MAX_DOM_CHARS]
                if take_screenshot:
                    image = page.screenshot(type="png", full_page=False, animations="disabled", timeout=5000)
                    if len(image) <= _MAX_SCREENSHOT_BYTES:
                        if paths is None or session_dir is None:
                            add_error("screenshot was captured but no trusted session output directory was bound")
                        else:
                            output_dir = (session_dir / "tool_outputs").resolve()
                            session_root = session_dir.resolve(strict=True)
                            sessions_root = (paths.data / "sessions").resolve(strict=True)
                            session_root.relative_to(sessions_root)
                            output_dir.relative_to(session_root)
                            if session_dir.is_symlink() or (session_dir / "tool_outputs").is_symlink():
                                raise ValueError("session screenshot output path contains a symlink")
                            output_dir.mkdir(parents=True, exist_ok=True)
                            filename = f"web-verification-{secrets.token_hex(8)}.png"
                            image_path = output_dir / filename
                            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                            fd = os.open(str(image_path), flags, 0o600)
                            with os.fdopen(fd, "wb") as stream:
                                stream.write(image)
                            screenshot = paths.to_agent_relative(image_path)
                        screenshot_digest = hashlib.sha256(image).hexdigest()
                    else:
                        add_error("screenshot exceeded evidence size limit")
                data = {"url": _network_label(final_url), "source_path": source_path,
                        "title": title, "viewport": {"width": width, "height": height},
                        "dom_html_excerpt": dom_excerpt, "page_errors": page_errors,
                        "network": network, "blocked_requests": blocked[:_MAX_NETWORK],
                        "blocked_websockets": blocked_websockets[:_MAX_NETWORK], "screenshot_path": screenshot,
                        "screenshot_sha256": screenshot_digest,
                        "screenshot_bytes": len(image) if screenshot and take_screenshot else None,
                        "display_paths": [screenshot] if screenshot else [],
                        "actions_completed": len(validated_actions), "isolated_browser": True,
                        "request_policy": "same-origin GET only; non-GET and external requests blocked"}
                return tool_ok(TOOL_NAME, data=data,
                               duration_ms=int((time.perf_counter() - started) * 1000), output_path=screenshot)
            finally:
                browser.close()
    except PlaywrightTimeoutError:
        return _fail("local page navigation or bounded interaction timed out", "timeout", started)
    except Exception as exc:
        return _fail(f"local page verification failed: {type(exc).__name__}: {str(exc)[:500]}", "browser_error", started)
