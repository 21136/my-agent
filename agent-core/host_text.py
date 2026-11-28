from __future__ import annotations

import hashlib
import os
import tempfile
import base64
from pathlib import Path
from typing import Any

from host_scope import HostPathDeniedError, load_host_scope, resolve_host_path

MAX_TEXT_BYTES = 512 * 1024
_SUPPORTED_ENCODINGS = {"utf-8", "utf-8-sig", "gb18030", "gbk", "utf-16-le", "utf-16-be"}


def normalize_host_path_arg(paths, raw: str, *, write: bool) -> str:
    """Map an absolute path to exactly one registered host root, else reject."""
    text = raw.strip()
    if text.lower().startswith("host:"):
        return text
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        return text
    from approval_preferences import load_approval_preferences
    # Preserve every absolute-path interpretation already authorized by AgentPaths
    # (agent root, mapped external project, and fixed-layout evolve) before host
    # scope mapping. This is classification only: the original agent write policy
    # and confirmation path still run later on the canonical absolute path.
    from paths import PathOutOfBoundsError
    try:
        agent_resolved = paths.resolve_under_agent(text, must_exist=False)
    except PathOutOfBoundsError:
        agent_resolved = None
    if agent_resolved is not None:
        return str(agent_resolved)

    if load_approval_preferences(paths) == "unrestricted":
        token = base64.urlsafe_b64encode(str(candidate).encode("utf-8")).decode("ascii").rstrip("=")
        return f"host:unrestricted/{token}"

    # Only paths outside AgentPaths' existing legal scope may map to host roots.
    # Reject symlink/reparse aliases before canonicalizing the host candidate.
    chain = list(reversed(candidate.parents)) + [candidate]
    for item in chain:
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if item.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise PermissionError("absolute path traverses a symlink or reparse point")
    resolved = candidate.resolve(strict=False)
    config = load_host_scope(paths)
    matches = []
    for root in config.host_roots:
        try:
            rel = resolved.relative_to(root.path.resolve())
        except ValueError:
            continue
        if root.write if write else root.read:
            matches.append((root, rel))
    if len(matches) != 1:
        raise PermissionError("absolute host path does not map to exactly one authorized registered root")
    root, rel = matches[0]
    return f"host:{root.id}/{rel.as_posix()}"


def resolve_host_text_path(paths, raw: str, *, write: bool, must_exist: bool = True):
    """Resolve only a registered host URI (never let an absolute path bypass scope)."""
    text = raw.strip()
    if not text.lower().startswith("host:"):
        raise ValueError("host text paths must use host:<id>/<relative-path>")
    config = load_host_scope(paths)
    from host_scope import parse_host_uri
    host_id, requested_relative = parse_host_uri(text)
    entry = config.host_by_id(host_id)
    if host_id == "unrestricted":
        candidate = Path(requested_relative).expanduser()
        if not candidate.is_absolute():
            raise PermissionError("unrestricted host target must be absolute")
        chain = list(reversed(candidate.parents)) + [candidate]
        for item in chain:
            try:
                info = item.lstat()
            except FileNotFoundError:
                continue
            if item.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                raise PermissionError("host text target traverses a symlink or reparse point")
    elif entry is None:
        raise PermissionError("host root is no longer registered")
    else:
        # Inspect the original lexical components before resolve_host_path canonicalizes them.
        candidate = entry.path.resolve()
        relparts = Path(requested_relative).parts
        for part in relparts:
            if part in ("", "."):
                continue
            candidate = candidate / part
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                continue
            if candidate.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                raise PermissionError("host text target traverses a symlink or reparse point")
    resolved = resolve_host_path(text, config=config, write=write, must_exist=must_exist)
    root = resolved.host_root
    candidate = root
    relparts = Path(resolved.relative).parts
    for part in relparts:
        if part in ("", "."):
            continue
        candidate = candidate / part
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate.is_symlink() or getattr(info, "st_file_attributes", 0) & getattr(__import__('stat'), "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise PermissionError("host text target traverses a symlink or reparse point")
    if resolved.absolute.exists():
        info = resolved.absolute.stat()
        if not resolved.absolute.is_file():
            raise ValueError("host text target is not a regular file")
        if getattr(info, "st_nlink", 1) != 1:
            raise PermissionError("host text target has multiple hard links")
    return resolved


def decode_host_text(raw: bytes, encoding: str | None = None) -> tuple[str, str, bytes]:
    if len(raw) > MAX_TEXT_BYTES:
        raise ValueError(f"file exceeds limit of {MAX_TEXT_BYTES} bytes")
    bom = b""
    if raw.startswith(b"\xef\xbb\xbf"):
        bom, detected = b"\xef\xbb\xbf", "utf-8"
    elif raw.startswith(b"\xff\xfe"):
        bom, detected = b"\xff\xfe", "utf-16-le"
    elif raw.startswith(b"\xfe\xff"):
        bom, detected = b"\xfe\xff", "utf-16-be"
    else:
        detected = "utf-8"
    codec = (encoding or detected).strip().lower().replace("_", "-")
    if codec not in _SUPPORTED_ENCODINGS:
        raise ValueError("unsupported encoding; use utf-8, gb18030, gbk, utf-16-le, or utf-16-be")
    effective_codec = "utf-8" if codec == "utf-8-sig" else codec
    if encoding and bom and effective_codec != detected:
        raise ValueError("explicit encoding conflicts with the file BOM")
    payload = raw[len(bom):] if bom else raw
    try:
        text = payload.decode(effective_codec, errors="strict")
    except UnicodeError as exc:
        raise ValueError(f"file is not valid {codec} text") from exc
    if "\ufffd" in text or "\0" in text:
        raise ValueError("binary or invalid text rejected")
    import unicodedata
    if any(unicodedata.category(ch) == "Cc" and ch not in "\t\n\r\f" for ch in text):
        raise ValueError("text contains disallowed control characters")
    if not encoding and not bom and codec == "utf-8" and text.encode("utf-8") != raw:
        raise ValueError("text encoding is ambiguous; specify encoding explicitly")
    if not encoding and not bom and codec == "utf-8":
        # UTF-8 is the sole implicit no-BOM encoding. Legacy encodings require explicit consent.
        pass
    encode_codec = "utf-8" if codec == "utf-8-sig" else codec
    try:
        roundtrip = bom + text.encode(encode_codec, errors="strict")
    except UnicodeError as exc:
        raise ValueError(f"text is not reversibly representable in {codec}") from exc
    if roundtrip != raw:
        raise ValueError("encoding is not byte-reversible; refusing to risk changing untouched data")
    reported = ("utf-8-sig" if bom == b"\xef\xbb\xbf" else codec)
    return text, reported, bom


def _newline_kinds(text: str) -> list[str]:
    import re
    return re.findall(r"\r\n|\r|\n", text)


def encode_host_text(text: str, encoding: str, bom: bytes, newline: str) -> bytes:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if newline != "\n":
        normalized = normalized.replace("\n", newline)
    codec = "utf-8" if encoding == "utf-8-sig" else encoding
    return bom + normalized.encode(codec, errors="strict")


def _normalize_newlines_with_map(text: str) -> tuple[str, list[int], list[int]]:
    normalized: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    i = 0
    while i < len(text):
        starts.append(i)
        if text[i] == "\r":
            if i + 1 < len(text) and text[i + 1] == "\n":
                normalized.append("\n")
                i += 2
            else:
                normalized.append("\n")
                i += 1
        else:
            normalized.append(text[i])
            i += 1
        ends.append(i)
    return "".join(normalized), starts, ends


def find_host_text_span(text: str, anchor: str) -> tuple[int, int]:
    """Find one unique anchor independent of CRLF/LF spelling; return raw text offsets."""
    normalized, starts, ends = _normalize_newlines_with_map(text)
    needle = anchor.replace("\r\n", "\n").replace("\r", "\n")
    first = normalized.find(needle)
    if first < 0:
        raise ValueError("host patch anchor not found (host edits require exact text; no fuzzy match)")
    if normalized.find(needle, first + 1) >= 0:
        raise ValueError("host patch anchor is ambiguous; refusing to edit")
    raw_start = starts[first]
    raw_end = ends[first + len(needle) - 1]
    return raw_start, raw_end


def _replacement_newlines(original: str, start: int, end: int, replacement: str) -> str:
    local = _newline_kinds(original[start:end])
    if not local:
        left = _newline_kinds(original[:start])
        right = _newline_kinds(original[end:])
        local = [left[-1] if left else (right[0] if right else "\n")]
    newline = local[0]
    return replacement.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)


def encode_host_patch(original: str, edits: list[tuple[int, int, str]], encoding: str, bom: bytes) -> bytes:
    """Serialize explicit non-overlapping edits, preserving untouched spans verbatim."""
    ordered = sorted(edits, key=lambda item: item[0])
    chunks: list[str] = []
    cursor = 0
    for start, end, replacement in ordered:
        if start < cursor or end < start or end > len(original):
            raise ValueError("host patch spans overlap or are invalid")
        chunks.append(original[cursor:start])
        chunks.append(_replacement_newlines(original, start, end, replacement))
        cursor = end
    chunks.append(original[cursor:])
    codec = "utf-8" if encoding == "utf-8-sig" else encoding
    return bom + "".join(chunks).encode(codec, errors="strict")


def apply_host_hunks(text: str, hunks: list[dict[str, Any]]) -> tuple[str, list[tuple[int, int, str]]]:
    if not isinstance(hunks, list) or not hunks or len(hunks) > 128:
        raise ValueError("hunks must be a non-empty array of at most 128 items")
    edits: list[tuple[int, int, str]] = []
    for index, hunk in enumerate(hunks, 1):
        if not isinstance(hunk, dict) or not isinstance(hunk.get("find"), str) or not hunk["find"] or not isinstance(hunk.get("replacement"), str):
            raise ValueError(f"hunks[{index - 1}] requires string find and replacement")
        start, end = find_host_text_span(text, hunk["find"])
        if any(start < other_end and end > other_start for other_start, other_end, _ in edits):
            raise ValueError("host hunk spans overlap")
        edits.append((start, end, hunk["replacement"]))
    updated = text
    for start, end, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
        updated = updated[:start] + replacement + updated[end:]
    return updated, edits


def atomic_replace_bytes(target: Path, data: bytes) -> None:
    """Same-directory replacement; preserve basic mode/times, not a filesystem CAS."""
    st = target.stat()
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, st.st_mode)
        # Do not restore mtime: downstream watchers must observe the edit.
        if os.name == "nt":
            # ReplaceFileW is used instead of MoveFileEx/os.replace so the
            # destination's security descriptor/ACL is retained by Windows.
            import ctypes
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(target))
            if attrs == 0xFFFFFFFF:
                raise ctypes.WinError()
            unsupported = attrs & (0x1 | 0x2 | 0x4 | 0x200 | 0x400 | 0x800 | 0x1000 | 0x4000)
            if unsupported:
                raise PermissionError("host write refused: target has special Windows attributes that cannot be safely retained")
            if _has_ads(target):
                raise PermissionError("host write refused: target has alternate data streams")
            if not ctypes.windll.kernel32.SetFileAttributesW(str(temp), attrs):
                raise ctypes.WinError()
            ok = ctypes.windll.kernel32.ReplaceFileW(str(target), str(temp), None, 0, None, None)
            if not ok:
                raise ctypes.WinError()
        else:
            if hasattr(os, "listxattr"):
                try:
                    if os.listxattr(target):
                        raise PermissionError("host write refused: extended attributes/ACL metadata cannot be preserved")
                except OSError as exc:
                    raise PermissionError("host write refused: could not verify extended metadata") from exc
            os.replace(temp, target)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _has_ads(path: Path) -> bool:
    """Return whether an NTFS target has named streams; fail closed on API errors."""
    import ctypes
    from ctypes import wintypes
    class STREAM_INFO(ctypes.Structure):
        _fields_ = [("StreamSize", ctypes.c_longlong), ("cStreamName", wintypes.WCHAR * 296)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    first = kernel.FindFirstStreamW
    first.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(STREAM_INFO), wintypes.DWORD]
    first.restype = wintypes.HANDLE
    nxt = kernel.FindNextStreamW
    nxt.argtypes = [wintypes.HANDLE, ctypes.POINTER(STREAM_INFO)]
    nxt.restype = wintypes.BOOL
    close = kernel.FindClose
    close.argtypes = [wintypes.HANDLE]
    info = STREAM_INFO()
    handle = first(str(path), 0, ctypes.byref(info), 0)
    if handle == wintypes.HANDLE(-1).value:
        error = ctypes.get_last_error()
        if error == 38:
            return False
        raise ctypes.WinError(error)
    try:
        while True:
            if info.cStreamName not in (":$DATA", "::$DATA"):
                return True
            if not nxt(handle, ctypes.byref(info)):
                error = ctypes.get_last_error()
                if error == 38:
                    return False
                raise ctypes.WinError(error)
    finally:
        close(handle)


def host_path_identity(resolved) -> tuple[Any, ...]:
    st = resolved.absolute.stat()
    return (resolved.host_id, str(resolved.host_root), str(resolved.absolute), st.st_dev, st.st_ino, st.st_nlink)


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()
