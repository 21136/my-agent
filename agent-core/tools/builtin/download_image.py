"""Confirmed, scope-limited public image discovery and download evolved-tool core."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import os
import socket
import ssl
import stat
import tempfile
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlparse

from host_scope import load_host_scope, parse_host_uri, resolve_host_path
from paths import AgentPaths
from tools.schema import ToolResult, tool_fail, tool_ok

TOOL_NAME = "download_image"
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PAGE_BYTES = 4 * 1024 * 1024
MAX_CANDIDATES = 40
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT = 15.0
_BLOCKED_NAMES = {"localhost", "metadata.google.internal", "metadata.google"}
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class DownloadImageError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class DestinationBinding:
    host_uri: str
    host_id: str
    root: Path
    destination: Path
    ancestors: tuple[tuple[str, tuple[int, int] | None], ...]

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": 1,
            "host_uri": self.host_uri,
            "host_id": self.host_id,
            "root": str(self.root),
            "destination": str(self.destination),
            "ancestors": [[path, list(identity) if identity is not None else None] for path, identity in self.ancestors],
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "DestinationBinding":
        if type(payload) is not dict or payload.get("version") != 1:
            raise ValueError("missing or invalid executor confirmation binding")
        raw_ancestors = payload.get("ancestors")
        if type(raw_ancestors) is not list or len(raw_ancestors) > 128:
            raise ValueError("invalid executor confirmation ancestors")
        ancestors: list[tuple[str, tuple[int, int] | None]] = []
        for item in raw_ancestors:
            if type(item) is not list or len(item) != 2 or type(item[0]) is not str:
                raise ValueError("invalid executor confirmation ancestor")
            identity = item[1]
            if identity is not None and (type(identity) is not list or len(identity) != 2 or any(type(value) is not int for value in identity)):
                raise ValueError("invalid executor confirmation identity")
            ancestors.append((item[0], tuple(identity) if identity is not None else None))
        if any(type(payload.get(key)) is not str or not payload[key] for key in ("host_uri", "host_id", "root", "destination")):
            raise ValueError("invalid executor confirmation path")
        return cls(payload["host_uri"], payload["host_id"], Path(payload["root"]), Path(payload["destination"]), tuple(ancestors))


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, hostname: str, port: int, pinned_ip: str, timeout: float) -> None:
        super().__init__(hostname, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(_PinnedHTTPConnection):
    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def run(arguments: dict[str, Any], *, paths: AgentPaths, expected_binding: dict[str, Any] | None = None) -> ToolResult:
    started = time.perf_counter()
    try:
        action = arguments.get("action")
        if action == "discover_candidates":
            page_url = _validated_url(arguments.get("page_url"))
            final_url, headers, body = _request_public(page_url, max_bytes=MAX_PAGE_BYTES)
            media = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media not in {"text/html", "application/xhtml+xml"}:
                raise DownloadImageError("unsupported_content_type", "candidate discovery requires an HTML page")
            candidates = _extract_candidates(body, final_url)
            public: list[dict[str, str]] = []
            for candidate in candidates:
                try:
                    _resolve_public(candidate)
                except DownloadImageError:
                    continue
                public.append({"url": candidate})
                if len(public) >= MAX_CANDIDATES:
                    break
            return tool_ok(TOOL_NAME, {"action": action, "page_url": page_url, "final_url": final_url, "candidates": public}, duration_ms=_elapsed(started))
        if action != "download":
            raise DownloadImageError("validation_error", "action must be discover_candidates or download")
        destination = arguments.get("destination")
        if not isinstance(destination, str) or not destination.strip():
            raise DownloadImageError("validation_error", "destination host:<id>/relative/file is required")
        binding = prepare_destination(paths, destination)
        if expected_binding is not None:
            try:
                confirmed = DestinationBinding.from_payload(expected_binding)
                _assert_same_binding(confirmed, binding)
            except Exception as exc:
                raise DownloadImageError("host_confirmation_stale", f"executor-confirmed host destination changed before tool start ({type(exc).__name__})") from exc
            binding = confirmed
        url = _validated_url(arguments.get("url"))
        final_url, headers, body = _request_public(url, max_bytes=MAX_IMAGE_BYTES)
        media, extension = _identify_image(body, headers.get("content-type", ""))
        # Re-authorize immediately before touching host storage, not only at pre-confirm.
        assert_destination_binding(paths, binding)
        _create_parent_directories(paths, binding)
        assert_destination_binding(paths, binding, allow_new_parents=True)
        _commit_no_replace(binding.destination, body, paths=paths, binding=binding)
        digest = hashlib.sha256(body).hexdigest()
        return tool_ok(TOOL_NAME, {
            "action": action, "url": url, "final_url": final_url,
            "destination": destination, "bytes": len(body), "content_type": media,
            "sha256": digest, "format": extension,
        }, duration_ms=_elapsed(started))
    except DownloadImageError as exc:
        return tool_fail(TOOL_NAME, exc.code, str(exc), duration_ms=_elapsed(started))
    except Exception as exc:
        return tool_fail(TOOL_NAME, "download_failed", f"operation failed safely ({type(exc).__name__})", duration_ms=_elapsed(started))


def prepare_destination(paths: AgentPaths, raw: str) -> DestinationBinding:
    try:
        host_id, relative = parse_host_uri(raw)
        pure = PurePosixPath(relative)
        if relative == "." or pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
            raise ValueError("destination must be a file path beneath the host root")
        if any(":" in part or "\x00" in part for part in pure.parts):
            raise ValueError("destination contains an invalid path component")
        config = load_host_scope(paths)
        resolved = resolve_host_path(raw, config=config, write=True, must_exist=False)
        root = resolved.host_root
        destination = root.joinpath(*pure.parts)
        if resolved.absolute != destination.resolve(strict=False):
            raise ValueError("destination path changed during resolution")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("destination already exists; refusing to overwrite")
        ancestors = _snapshot_ancestors(root, destination.parent)
        return DestinationBinding(raw, host_id, root, destination, ancestors)
    except Exception as exc:
        raise DownloadImageError("destination_denied", f"destination is not safely authorized ({type(exc).__name__})") from exc



def _assert_same_binding(expected: DestinationBinding, current: DestinationBinding) -> None:
    if (expected.host_uri != current.host_uri or expected.host_id != current.host_id
            or expected.root != current.root or expected.destination != current.destination
            or expected.ancestors != current.ancestors):
        raise PermissionError("destination does not match executor-confirmed host binding")

def assert_destination_binding(paths: AgentPaths, binding: DestinationBinding, *, allow_new_parents: bool = False) -> None:
    try:
        current = prepare_destination(paths, binding.host_uri)
        if current.host_id != binding.host_id or current.root != binding.root or current.destination != binding.destination:
            raise PermissionError("host scope destination changed")
        old = dict(binding.ancestors)
        now = dict(current.ancestors)
        for key, identity in old.items():
            if identity is not None and (key not in now or now[key] != identity):
                raise PermissionError("host directory identity changed")
        if not allow_new_parents and current.ancestors != binding.ancestors:
            raise PermissionError("host directory chain changed")
        if binding.destination.exists() or binding.destination.is_symlink():
            raise FileExistsError("destination appeared while confirmation was pending")
        _reject_reparse_chain(binding.root, binding.destination.parent)
    except Exception as exc:
        raise DownloadImageError("host_confirmation_stale", f"host authorization or destination changed; no file written ({type(exc).__name__})") from exc


def _snapshot_ancestors(root: Path, parent: Path) -> tuple[tuple[str, tuple[int, int] | None], ...]:
    _reject_reparse_chain(root, parent)
    items: list[tuple[str, tuple[int, int] | None]] = []
    current = root
    chain = [root]
    for part in parent.relative_to(root).parts:
        current = current / part
        chain.append(current)
    for path in chain:
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & _REPARSE):
                raise PermissionError("symlink/reparse point in host path")
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError("host destination parent is not a directory")
            identity = (info.st_dev, info.st_ino)
        except FileNotFoundError:
            identity = None
        items.append((str(path), identity))
    return tuple(items)


def _reject_reparse_chain(root: Path, parent: Path) -> None:
    root_abs = Path(os.path.abspath(root))
    parent_abs = Path(os.path.abspath(parent))
    parent_abs.relative_to(root_abs)
    chain = (root_abs, *[root_abs.joinpath(*parent_abs.relative_to(root_abs).parts[:i]) for i in range(1, len(parent_abs.relative_to(root_abs).parts) + 1)])
    for path in chain:
        try:
            info = path.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & _REPARSE):
            raise PermissionError("symlink/reparse point in host path")


def _create_parent_directories(paths: AgentPaths, binding: DestinationBinding) -> None:
    current = binding.root
    for part in binding.destination.parent.relative_to(binding.root).parts:
        current = current / part
        assert_destination_binding(paths, binding, allow_new_parents=True)
        try:
            current.mkdir()
        except FileExistsError:
            pass
        _reject_reparse_chain(binding.root, current)
        refreshed = _snapshot_ancestors(binding.root, binding.destination.parent)
        previous = dict(binding.ancestors)
        current_ids = dict(refreshed)
        for path_text, identity in previous.items():
            if identity is not None and current_ids.get(path_text) != identity:
                raise DownloadImageError("host_confirmation_stale", "host directory identity changed while creating destination")
        binding.ancestors = refreshed


def _commit_no_replace(target: Path, body: bytes, *, paths: AgentPaths, binding: DestinationBinding) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".download-image-", suffix=".part", dir=target.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        assert_destination_binding(paths, binding, allow_new_parents=True)
        # Hard-link publication is atomic and fails if target exists; no replace fallback.
        try:
            os.link(temp, target)
        except OSError as exc:
            raise DownloadImageError("atomic_publish_failed", "filesystem cannot atomically publish without overwrite (hard links may be unsupported); no destination was replaced") from exc
        try:
            temp.unlink()
        except OSError:
            # The destination is already fully published; a leftover private temp hardlink is harmless.
            pass
        try:
            directory_fd = os.open(target.parent, getattr(os, "O_DIRECTORY", 0) | os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except (AttributeError, OSError):
            pass
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validated_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise DownloadImageError("invalid_url", "a URL is required")
    try:
        parsed = urlparse(value.strip())
    except ValueError as exc:
        raise DownloadImageError("invalid_url", "URL is malformed") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise DownloadImageError("invalid_url", "only credential-free HTTP(S) URLs are allowed")
    try:
        port = parsed.port
    except ValueError as exc:
        raise DownloadImageError("invalid_url", "URL port is invalid") from exc
    if port is not None and not (1 <= port <= 65535):
        raise DownloadImageError("invalid_url", "URL port is invalid")
    _resolve_public(value.strip())
    return value.strip()


def _resolve_public(url: str) -> tuple[str, int, str]:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host in _BLOCKED_NAMES or host.endswith(".localhost"):
        raise DownloadImageError("blocked_host", "localhost and metadata hosts are blocked")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        try:
            addresses = list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
        except OSError as exc:
            raise DownloadImageError("blocked_host", "host could not be safely resolved") from exc
    if not addresses:
        raise DownloadImageError("blocked_host", "host has no usable address")
    normalized = [str(ipaddress.ip_address(address.split("%", 1)[0])) for address in addresses]
    for address in normalized:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or ip.is_unspecified:
            raise DownloadImageError("blocked_host", "host resolves to a non-public address")
    # The chosen address is from the validated answer set and is used directly by the socket.
    return host, port, normalized[0]


def _request_public(url: str, *, max_bytes: int) -> tuple[str, dict[str, str], bytes]:
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        host, port, address = _resolve_public(current)
        parsed = urlparse(current)
        # Pin the socket to the exact validated public IP. Ignore proxy environment variables.
        cls = _PinnedHTTPSConnection if parsed.scheme == "https" else _PinnedHTTPConnection
        connection = cls(host, port, address, DEFAULT_TIMEOUT)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        default_port = 443 if parsed.scheme == "https" else 80
        host_for_header = f"[{host}]" if ":" in host else host
        host_header = host_for_header if port == default_port else f"{host_for_header}:{port}"
        try:
            connection.request("GET", path, headers={"Host": host_header, "User-Agent": "my-agent/1.0", "Accept": "image/*,text/html;q=0.8", "Connection": "close"})
            response = connection.getresponse()
            headers = {key.lower(): value for key, value in response.getheaders()}
            if response.status in {301, 302, 303, 307, 308}:
                location = headers.get("location")
                if not location or hop >= MAX_REDIRECTS:
                    raise DownloadImageError("redirect_error", "redirect is missing Location or exceeded the hop limit")
                current = urljoin(current, location)
                _validated_url(current)
                continue
            if response.status < 200 or response.status >= 300:
                raise DownloadImageError("http_error", f"HTTP {response.status}")
            length = headers.get("content-length")
            if length:
                try:
                    if int(length) > max_bytes:
                        raise DownloadImageError("too_large", "response exceeds the configured byte limit")
                except ValueError as exc:
                    raise DownloadImageError("http_error", "invalid Content-Length") from exc
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(min(64 * 1024, max_bytes + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > max_bytes:
                    raise DownloadImageError("too_large", "response exceeds the configured byte limit")
            return current, headers, b"".join(chunks)
        except DownloadImageError:
            raise
        except TimeoutError as exc:
            raise DownloadImageError("timeout", "public request timed out") from exc
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise DownloadImageError("network_error", f"public request failed ({type(exc).__name__})") from exc
        finally:
            connection.close()
    raise DownloadImageError("redirect_error", "too many redirects")


def _identify_image(body: bytes, content_type: str) -> tuple[str, str]:
    if not body:
        raise DownloadImageError("invalid_image", "empty image response")
    actual = ""
    extension = ""
    if len(body) >= 24 and body.startswith(b"\x89PNG\r\n\x1a\n") and body[12:16] == b"IHDR": actual, extension = "image/png", "png"
    elif len(body) >= 4 and body.startswith(b"\xff\xd8\xff") and body.endswith(b"\xff\xd9"): actual, extension = "image/jpeg", "jpg"
    elif body.startswith((b"GIF87a", b"GIF89a")): actual, extension = "image/gif", "gif"
    elif len(body) >= 12 and body.startswith(b"RIFF") and body[8:12] == b"WEBP": actual, extension = "image/webp", "webp"
    elif len(body) >= 2 and body.startswith(b"BM"): actual, extension = "image/bmp", "bmp"
    if not actual:
        raise DownloadImageError("invalid_image", "response bytes do not match a supported raster image format")
    declared = content_type.split(";", 1)[0].strip().lower()
    if declared != actual:
        raise DownloadImageError("content_type_mismatch", "image bytes and Content-Type do not agree")
    return actual, extension


class _ImageCandidateParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value for key, value in attrs}
        tag = tag.lower()
        if tag in {"img", "source"}:
            for key in ("src", "data-src", "data-original", "data-lazy-src"):
                if values.get(key):
                    self.values.append(values[key] or "")
            self.values.extend(_srcset_urls(values.get("srcset") or values.get("data-srcset") or ""))
        if tag == "meta" and (values.get("property", "").lower() in {"og:image", "og:image:url", "twitter:image"} or values.get("name", "").lower() == "twitter:image"):
            if values.get("content"):
                self.values.append(values["content"] or "")
        if tag == "link" and "image_src" in (values.get("rel") or "").lower().split() and values.get("href"):
            self.values.append(values["href"] or "")


def _srcset_urls(value: str) -> list[str]:
    return [item.strip().split()[0] for item in value.split(",") if item.strip()]


def _extract_candidates(body: bytes, base_url: str) -> list[str]:
    parser = _ImageCandidateParser()
    parser.feed(body.decode("utf-8", errors="replace"))
    results: list[str] = []
    seen: set[str] = set()
    for value in parser.values:
        url = urljoin(base_url, value.strip())
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or url in seen:
            continue
        seen.add(url)
        results.append(url)
        if len(results) >= MAX_CANDIDATES * 4:
            break
    return results


def _elapsed(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))
