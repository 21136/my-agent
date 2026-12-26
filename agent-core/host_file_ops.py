"""Safe create/append operations for checked, registered host paths."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from contextlib import contextmanager
from typing import Any, Iterator

from host_file_path import checked_path
from host_tools import _error_dict

MAX_FILE_BYTES = 512 * 1024
_VALID_OPERATIONS = frozenset({"create_file", "append_file"})


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int, int, int]:
    return (
        int(info.st_dev), int(info.st_ino), int(info.st_mode), int(getattr(info, "st_nlink", 1)),
        int(info.st_size), int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000))),
        int(getattr(info, "st_ctime_ns", int(info.st_ctime * 1_000_000_000))),
    )


def _same_open_file(left: tuple[int, int, int, int, int, int, int],
                    right: tuple[int, int, int, int, int, int, int]) -> bool:
    # Windows may expose creation-time semantics for st_ctime and update it
    # around link operations. The content digest plus stable handle fields are
    # authoritative while an fd is open; full timestamps remain in bindings.
    return left[:6] == right[:6]


def _require_payload(operation: str, payload: dict[str, Any]) -> tuple[str, str, bytes, bool]:
    if not isinstance(operation, str) or operation not in _VALID_OPERATIONS:
        raise ValueError(f"operation must be one of {sorted(_VALID_OPERATIONS)}")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    raw_path = payload.get("path")
    if not isinstance(raw_path, str) or not raw_path or raw_path != raw_path.strip():
        raise ValueError("path must be a non-empty, trimmed string")
    if raw_path.lower().endswith((".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf")):
        raise ValueError("此格式需要专用文档工具，不能直接写入纯文本")
    if operation == "append_file" and "content" not in payload:
        raise ValueError("append_file requires content")
    content = payload.get("content", "")
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    try:
        encoded = content.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise ValueError("content must be valid UTF-8 text") from exc
    if b"\0" in encoded:
        raise ValueError("content contains a NUL byte")
    dry_run = payload.get("dry_run", False)
    if type(dry_run) is not bool:
        raise ValueError("dry_run must be a boolean")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError(f"content exceeds limit of {MAX_FILE_BYTES} bytes")
    return raw_path, content, encoded, dry_run


def _checked_target(raw_path: str, paths: Any):
    target = checked_path(raw_path, paths=paths, write=True)
    if not hasattr(target, "parent"):
        raise ValueError("checked_path did not return a filesystem path")
    return target


def _parent_identity(target) -> tuple[int, int, int, int, int, int, int]:
    parent_info = target.parent.lstat()
    if stat.S_ISLNK(parent_info.st_mode) or not stat.S_ISDIR(parent_info.st_mode):
        raise ValueError("target parent must be an existing real directory")
    return _identity(parent_info)


def _read_regular_file(target) -> tuple[bytes, tuple[int, int, int, int, int, int, int]]:
    before = target.lstat()
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise ValueError("append target must be a regular, non-linked file")
    if getattr(before, "st_nlink", 1) != 1:
        raise ValueError("append target has multiple hard links; refusing to modify it")
    if before.st_size > MAX_FILE_BYTES:
        raise ValueError(f"file exceeds limit of {MAX_FILE_BYTES} bytes")
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    try:
        opened = os.fstat(fd)
        current = target.lstat()
        if (stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode)
                or not stat.S_ISREG(opened.st_mode)
                or not _same_open_file(_identity(opened), _identity(before))
                or not _same_open_file(_identity(opened), _identity(current))):
            raise RuntimeError("append target changed or became a link while it was being opened")
        chunks: list[bytes] = []
        remaining = MAX_FILE_BYTES + 1
        os.lseek(fd, 0, os.SEEK_SET)
        while remaining > 0:
            part = os.read(fd, min(64 * 1024, remaining))
            if not part:
                break
            chunks.append(part)
            remaining -= len(part)
        raw = b"".join(chunks)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError(f"file exceeds limit of {MAX_FILE_BYTES} bytes")
        if b"\0" in raw:
            raise ValueError("append target is binary, not UTF-8 text")
        try:
            raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("append target is not valid UTF-8 text") from exc
        after = os.fstat(fd)
        if not _same_open_file(_identity(after), _identity(opened)):
            raise RuntimeError("append target changed while it was being read")
        return raw, _identity(after)
    finally:
        os.close(fd)


def _snapshot(operation: str, payload: dict[str, Any], *, paths: Any) -> tuple[Any, ...]:
    raw_path, _content, encoded, dry_run = _require_payload(operation, payload)
    target = _checked_target(raw_path, paths)
    parent_id = _parent_identity(target)
    try:
        target_info = target.lstat()
    except FileNotFoundError:
        target_info = None

    content_digest = hashlib.sha256(encoded).hexdigest()
    if operation == "create_file":
        if target_info is not None:
            raise FileExistsError("target already exists; create_file never overwrites")
        return (operation, raw_path, os.fspath(target), parent_id, None, content_digest, dry_run)

    if target_info is None:
        raise FileNotFoundError("append_file requires an existing file")
    existing, file_id = _read_regular_file(target)
    if len(existing) + len(encoded) > MAX_FILE_BYTES:
        raise ValueError(f"resulting file exceeds limit of {MAX_FILE_BYTES} bytes")
    return (
        operation, raw_path, os.fspath(target), parent_id, file_id,
        hashlib.sha256(existing).hexdigest(), content_digest, dry_run,
    )


def binding(operation: str, payload: dict[str, Any], *, paths: Any) -> tuple[Any, ...]:
    """Return a deterministic pre-confirmation binding for path and file state.

    Call again after confirmation and compare the tuple for exact equality. File
    content itself is represented only by SHA-256; no content is returned here.
    """
    return _snapshot(operation, payload, paths=paths)


@contextmanager
def _exclusive_lock(fd: int) -> Iterator[None]:
    """Best-effort cross-process advisory lock on the opened file."""
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def _create(target, expected_parent: tuple[int, int, int, int, int, int, int], data: bytes) -> None:
    if _parent_identity(target) != expected_parent:
        raise RuntimeError("target parent changed after confirmation")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o666)
    created_id: tuple[int, int, int, int, int, int, int] | None = None
    try:
        created_id = _identity(os.fstat(fd))
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.EIO, "short write while creating file")
            view = view[written:]
        os.fsync(fd)
    except Exception:
        # Roll back only the inode created by this call; never unlink a replacement.
        try:
            current = target.lstat()
            if created_id is not None and _identity(current)[:2] == created_id[:2]:
                target.unlink()
        except OSError:
            pass
        raise
    finally:
        os.close(fd)


def _append(target, expected_parent: tuple[int, int, int, int, int, int, int],
            expected_file: tuple[int, int, int, int, int, int, int],
            expected_digest: str, data: bytes) -> int:
    if _parent_identity(target) != expected_parent:
        raise RuntimeError("target parent changed after confirmation")
    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    try:
        with _exclusive_lock(fd):
            opened = os.fstat(fd)
            current = target.lstat()
            if (stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode)
                    or not stat.S_ISREG(opened.st_mode)
                    or not _same_open_file(_identity(opened), expected_file)
                    or not _same_open_file(_identity(opened), _identity(current))):
                raise RuntimeError("append target identity changed or became a link after confirmation")
            if getattr(opened, "st_nlink", 1) != 1:
                raise ValueError("append target has multiple hard links; refusing to modify it")
            os.lseek(fd, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            while True:
                part = os.read(fd, 64 * 1024)
                if not part:
                    break
                chunks.append(part)
            existing = b"".join(chunks)
            if hashlib.sha256(existing).hexdigest() != expected_digest:
                raise RuntimeError("append target content changed after confirmation")
            if b"\0" in existing:
                raise ValueError("append target is binary, not UTF-8 text")
            try:
                existing.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise ValueError("append target is not valid UTF-8 text") from exc
            if len(existing) + len(data) > MAX_FILE_BYTES:
                raise ValueError(f"resulting file exceeds limit of {MAX_FILE_BYTES} bytes")
            if not data:
                return 0
            start_size = len(existing)
            view = memoryview(data)
            try:
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError(errno.EIO, "short write while appending file")
                    view = view[written:]
                os.fsync(fd)
            except Exception:
                # Best-effort atomic rollback for partial writes, under the same lock.
                try:
                    if os.fstat(fd).st_size >= start_size:
                        os.ftruncate(fd, start_size)
                        os.fsync(fd)
                except OSError:
                    pass
                raise
            return len(data)
    finally:
        os.close(fd)


def run(operation: str, payload: dict[str, Any], *, paths: Any) -> dict[str, Any]:
    raw = payload.get("path") if isinstance(payload, dict) else None
    try:
        before = binding(operation, payload, paths=paths)
        raw_path, _content, encoded, dry_run = _require_payload(operation, payload)
        if dry_run:
            return {
                "ok": True, "operation": operation, "path": raw_path,
                "dry_run": True, "would_create": operation == "create_file",
                "would_append_bytes": len(encoded) if operation == "append_file" else 0,
            }

        # Re-resolve and compare immediately before the write. For append, the
        # second locked read below closes the remaining check-to-write window.
        after = binding(operation, payload, paths=paths)
        if before != after:
            raise RuntimeError("host path or file changed before the operation; no changes made")
        target = _checked_target(raw_path, paths)
        parent_id = before[3]
        if operation == "create_file":
            _create(target, parent_id, encoded)
            return {"ok": True, "operation": operation, "path": raw_path, "created": True, "bytes_written": len(encoded), "dry_run": False}
        bytes_appended = _append(target, parent_id, before[4], before[5], encoded)
        return {"ok": True, "operation": operation, "path": raw_path, "appended": True, "bytes_appended": bytes_appended, "dry_run": False}
    except Exception as exc:
        return _error_dict(exc, path=raw if isinstance(raw, str) else None)
