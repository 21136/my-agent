from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

MAX_CHANGES = 1000
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_STORE_BYTES = 96 * 1024 * 1024
_STORE_NAME = "self-evolution-preview-receipts.json"
_LOCK_NAME = "self-evolution-preview-receipts.lock"
_PROCESS_LOCK = threading.RLock()
_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


class PreviewReceiptError(RuntimeError):
    """A preview receipt is invalid, stale, unsafe, or cannot be persisted safely."""


@dataclass(frozen=True, slots=True)
class PreviewReceipt:
    receipt_id: str
    session_id: str
    title: str
    changes: dict[str, tuple[bytes | None, bytes | None]]
    stable_commit: str | None = None
    isolated: bool = False


class _ReceiptWindowsMetadataProvider:
    """Receipt-only exFAT-compatible handle identity and attribute fallback.

    Other manifest users keep the strict 128-bit FileIdInfo path unless they
    explicitly pass this provider through the trusted-root/open helpers.
    """

    def __init__(self) -> None:
        self._filesystem_name: str | None = None
        self._validated_volume_serial: int | None = None

    @property
    def legacy_compatible(self) -> bool:
        return self._filesystem_name is not None and self._filesystem_name.casefold() == "exfat"

    def configure_for_validated_volume(self, volume_guid: str) -> None:
        """Enable compatibility only after querying the already-held volume GUID."""
        if not re.fullmatch(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", volume_guid):
            raise PreviewReceiptError("validated volume GUID is malformed")
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.GetVolumeInformationW
        query.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                          ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
        query.restype = wintypes.BOOL
        volume_name = ctypes.create_unicode_buffer(261)
        filesystem_name = ctypes.create_unicode_buffer(64)
        serial = wintypes.DWORD()
        max_component = wintypes.DWORD()
        flags = wintypes.DWORD()
        volume_root = "\\\\?\\Volume{" + volume_guid + "}\\"
        if not query(volume_root, volume_name, len(volume_name), ctypes.byref(serial),
                     ctypes.byref(max_component), ctypes.byref(flags),
                     filesystem_name, len(filesystem_name)):
            self._filesystem_name = None
            self._validated_volume_serial = None
            return
        self._filesystem_name = filesystem_name.value
        self._validated_volume_serial = int(serial.value)

    def identity(self, handle: int, *, volume_anchor: bool = False) -> tuple[int, bytes]:
        if not self.legacy_compatible:
            raise PreviewReceiptError("legacy identity is not enabled for this filesystem")
        import ctypes
        from ctypes import wintypes

        class ByHandleFileInformation(ctypes.Structure):
            _fields_ = [
                ("FileAttributes", wintypes.DWORD),
                ("CreationTime", wintypes.FILETIME),
                ("LastAccessTime", wintypes.FILETIME),
                ("LastWriteTime", wintypes.FILETIME),
                ("VolumeSerialNumber", wintypes.DWORD),
                ("FileSizeHigh", wintypes.DWORD),
                ("FileSizeLow", wintypes.DWORD),
                ("NumberOfLinks", wintypes.DWORD),
                ("FileIndexHigh", wintypes.DWORD),
                ("FileIndexLow", wintypes.DWORD),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.GetFileInformationByHandle
        query.argtypes = [wintypes.HANDLE, ctypes.POINTER(ByHandleFileInformation)]
        query.restype = wintypes.BOOL
        info = ByHandleFileInformation()
        if not query(handle, ctypes.byref(info)):
            raise PreviewReceiptError("legacy Windows handle identity unavailable")
        volume_serial = int(info.VolumeSerialNumber)
        file_index = (int(info.FileIndexHigh) << 32) | int(info.FileIndexLow)
        if (volume_serial == 0 or volume_serial != self._validated_volume_serial or
                (file_index == 0 and not volume_anchor)):
            raise PreviewReceiptError("file identity is unreliable")
        return volume_serial, file_index.to_bytes(16, "little")

    def attributes(self, handle: int) -> int:
        """Use FileBasicInfo attributes only after positive exFAT identification."""
        if not self.legacy_compatible:
            raise PreviewReceiptError("attribute fallback is not enabled for this filesystem")
        import ctypes
        from ctypes import wintypes

        class BasicInfo(ctypes.Structure):
            _fields_ = [("CreationTime", ctypes.c_longlong), ("LastAccessTime", ctypes.c_longlong),
                        ("LastWriteTime", ctypes.c_longlong), ("ChangeTime", ctypes.c_longlong),
                        ("FileAttributes", wintypes.DWORD)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.GetFileInformationByHandleEx
        query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        query.restype = wintypes.BOOL
        info = BasicInfo()
        if not query(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
            raise PreviewReceiptError("FileBasicInfo attributes unavailable")
        return int(info.FileAttributes)


class PreviewReceiptStore:
    """Durable host-side attribution for writes made to one sandbox.

    ``storage`` must be the host-selected ``AgentPaths.data_dir`` (or data path)
    and ``sandbox`` the host-selected sandbox root. Neither is accepted from
    conversational input. This ledger records claims, not permission to adopt.
    """

    def __init__(self, storage: Path, sandbox: Path):
        self.storage = Path(storage).expanduser()
        self.sandbox = Path(sandbox).expanduser()
        if not self.storage.is_absolute() or not self.sandbox.is_absolute():
            raise PreviewReceiptError("storage and sandbox roots must be absolute")
        self._assert_safe_root(self.sandbox)
        if os.name == "nt":
            self._sandbox_identity = self._capture_windows_sandbox_identity()
        else:
            self._sandbox_identity = _identity(self.sandbox.lstat())
        self._storage_path = self.storage / _STORE_NAME
        self._lock_path = self.storage / _LOCK_NAME
        self._validate_storage(create=True)

    def _capture_windows_sandbox_identity(self) -> tuple[int, bytes]:
        from self_evolution_manifest import ManifestError, _windows_open_trusted_root
        provider = _ReceiptWindowsMetadataProvider()
        try:
            with _windows_open_trusted_root(self.sandbox, metadata_provider=provider) as (
                    _root_path, _root_handle, identity, _stack):
                return identity
        except (ManifestError, PreviewReceiptError) as exc:
            raise PreviewReceiptError("cannot bind sandbox root identity") from exc

    @staticmethod
    def _assert_safe_root(root: Path) -> None:
        current = Path(root.anchor)
        for part in root.parts[1:]:
            current = current / part
            try:
                info = current.lstat()
            except OSError as exc:
                raise PreviewReceiptError("trusted root is unavailable") from exc
            if _is_link(info):
                raise PreviewReceiptError("trusted root contains a link or reparse point")
        if not stat.S_ISDIR(root.lstat().st_mode):
            raise PreviewReceiptError("trusted root is not a directory")

    def _validate_storage(self, *, create: bool = False) -> None:
        if create:
            try:
                self.storage.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise PreviewReceiptError("cannot create host receipt directory") from exc
        self._assert_safe_root(self.storage)
        for path in (self._storage_path, self._lock_path):
            if path.exists() or path.is_symlink():
                info = path.lstat()
                if _is_link(info) or not stat.S_ISREG(info.st_mode):
                    raise PreviewReceiptError("receipt storage entry is not a regular file")
        if self.storage.resolve() != self.storage.absolute():
            raise PreviewReceiptError("receipt storage path is not canonical")

    @staticmethod
    def _relative(path: str) -> str:
        if not isinstance(path, str) or not path or "\x00" in path or "\\" in path:
            raise PreviewReceiptError("invalid sandbox-relative path")
        try:
            from self_evolution_manifest import validate_relative_path
            validate_relative_path(path)
        except Exception as exc:
            raise PreviewReceiptError("unsafe sandbox-relative path") from exc
        if path.casefold().startswith(".git/") or path.casefold() == ".git":
            raise PreviewReceiptError("Git metadata cannot be attributed as preview content")
        return path

    def snapshot_source(self, path: str | os.PathLike[str]) -> bytes | None:
        """Read exact bytes from a confined regular file; missing leaves return None."""
        relative = self._relative(os.fspath(path))
        parts = relative.split("/")
        if os.name == "nt":
            return self._windows_snapshot(parts)
        return self._posix_snapshot(parts)

    def _posix_snapshot(self, parts: list[str]) -> bytes | None:
        flags_dir = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        flags_file = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fds: list[int] = []
        try:
            fd = os.open(Path(self.sandbox.anchor), flags_dir)
            fds.append(fd)
            for part in self.sandbox.parts[1:]:
                fd = os.open(part, flags_dir, dir_fd=fd)
                fds.append(fd)
            if _identity(os.fstat(fd)) != self._sandbox_identity:
                raise PreviewReceiptError("sandbox root identity changed")
            for part in parts[:-1]:
                try:
                    fd = os.open(part, flags_dir, dir_fd=fd)
                except FileNotFoundError:
                    return None
                fds.append(fd)
            try:
                fd = os.open(parts[-1], flags_file, dir_fd=fds[-1])
            except FileNotFoundError:
                return None
            fds.append(fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
                raise PreviewReceiptError("source is not a bounded regular file")
            with os.fdopen(os.dup(fd), "rb") as stream:
                data = stream.read(MAX_FILE_BYTES + 1)
            after = os.fstat(fd)
            if (len(data) > MAX_FILE_BYTES or len(data) != before.st_size or
                    (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                    (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                raise PreviewReceiptError("source changed while being snapshotted")
            return data
        except PreviewReceiptError:
            raise
        except OSError as exc:
            raise PreviewReceiptError("source cannot be safely read") from exc
        finally:
            for fd in reversed(fds):
                with contextlib.suppress(OSError):
                    os.close(fd)

    def _windows_snapshot(self, parts: list[str]) -> bytes | None:
        from self_evolution_manifest import (
            ManifestError, _windows_open_trusted_root, _windows_open_relative,
            _windows_handle_info, _REPARSE_POINT,
        )
        import ctypes
        import msvcrt
        from ctypes import wintypes

        metadata_provider = _ReceiptWindowsMetadataProvider()
        try:
            with _windows_open_trusted_root(
                    self.sandbox, metadata_provider=metadata_provider) as (_, root_handle, root_id, _):
                if root_id != self._sandbox_identity:
                    raise PreviewReceiptError("sandbox root identity changed")
                with contextlib.ExitStack() as stack:
                    parent = root_handle
                    for index, part in enumerate(parts):
                        try:
                            handle = stack.enter_context(_windows_open_relative(
                                parent, part, directory=None, share_access=0 if index == len(parts) - 1 else 7,
                                metadata_provider=metadata_provider))
                        except ManifestError as exc:
                            if "0xc0000034" in str(exc):
                                return None
                            raise
                        identity, info = _windows_handle_info(handle, metadata_provider=metadata_provider)
                        if info["delete_pending"] or info["attributes"] & _REPARSE_POINT:
                            raise PreviewReceiptError("source changed or is a reparse point")
                        if index < len(parts) - 1:
                            if not info["directory"]:
                                raise PreviewReceiptError("source parent is not a directory")
                            parent = handle
                            continue
                        if info["directory"] or info["links"] != 1:
                            raise PreviewReceiptError("source is not a unique regular file")
                        size = int(info["size"])
                        if size < 0 or size > MAX_FILE_BYTES:
                            raise PreviewReceiptError("source exceeds per-file bound")
                        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                        duplicate = kernel.DuplicateHandle
                        duplicate.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                              ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                              wintypes.BOOL, wintypes.DWORD]
                        duplicate.restype = wintypes.BOOL
                        current = kernel.GetCurrentProcess
                        current.restype = wintypes.HANDLE
                        process = current()
                        copy = wintypes.HANDLE()
                        if not duplicate(process, handle, process, ctypes.byref(copy), 0, False, 2):
                            raise PreviewReceiptError("cannot duplicate source handle")
                        seek = kernel.SetFilePointerEx
                        seek.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                         ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
                        seek.restype = wintypes.BOOL
                        position = ctypes.c_longlong()
                        if not seek(copy, 0, ctypes.byref(position), 0):
                            kernel.CloseHandle(copy)
                            raise PreviewReceiptError("cannot seek source handle")
                        try:
                            fd = msvcrt.open_osfhandle(copy.value, os.O_RDONLY | getattr(os, "O_BINARY", 0))
                        except OSError:
                            kernel.CloseHandle(copy)
                            raise
                        with os.fdopen(fd, "rb") as stream:
                            data = stream.read(MAX_FILE_BYTES + 1)
                        after_id, after = _windows_handle_info(handle, metadata_provider=metadata_provider)
                        if (len(data) != size or after_id != identity or after["size"] != size or
                                after["write_time"] != info["write_time"] or
                                after["change_time"] != info["change_time"] or
                                after["delete_pending"] or after["links"] != 1):
                            raise PreviewReceiptError("source changed while being snapshotted")
                        return data
        except PreviewReceiptError:
            raise
        except Exception as exc:
            raise PreviewReceiptError("source cannot be safely read") from exc
        raise PreviewReceiptError("source could not be opened safely")
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self._validate_storage(create=True)
        with _PROCESS_LOCK:
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(self._lock_path, flags, 0o600)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise PreviewReceiptError("receipt lock is not a regular file")
                if os.name == "nt":
                    import msvcrt
                    if os.fstat(fd).st_size == 0:
                        os.write(fd, b"\0")
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX)
            except PreviewReceiptError:
                raise
            except OSError as exc:
                with contextlib.suppress(Exception):
                    os.close(fd)
                raise PreviewReceiptError("cannot acquire receipt-store lock") from exc
            try:
                self._validate_storage()
                yield
            finally:
                try:
                    if os.name == "nt":
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    @staticmethod
    def _encode_bytes(value: bytes | None) -> str | None:
        return None if value is None else base64.b64encode(value).decode("ascii")

    @staticmethod
    def _decode_bytes(value: Any) -> bytes | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("invalid bytes field")
        return base64.b64decode(value.encode("ascii"), validate=True)

    @classmethod
    def _receipt_payload(cls, receipt: PreviewReceipt) -> dict[str, Any]:
        return {
            "receipt_id": receipt.receipt_id,
            "session_id": receipt.session_id,
            "title": receipt.title,
            "changes": {path: [cls._encode_bytes(before), cls._encode_bytes(after)]
                        for path, (before, after) in sorted(receipt.changes.items())},
            "stable_commit": receipt.stable_commit,
            **({"isolated": True} if receipt.isolated else {}),
        }

    @classmethod
    def _from_payload(cls, raw: Any) -> PreviewReceipt:
        if type(raw) is not dict or type(raw.get("isolated", False)) is not bool or set(raw) - {"isolated"} != {"receipt_id", "session_id", "title", "changes", "stable_commit"}:
            raise ValueError("invalid receipt record")
        parsed_id = str(uuid.UUID(raw["receipt_id"]))
        if parsed_id != raw["receipt_id"] or uuid.UUID(parsed_id).version != 4:
            raise ValueError("invalid receipt id")
        session_id, title = raw["session_id"], raw["title"]
        if not isinstance(session_id, str) or not session_id or len(session_id) > 256:
            raise ValueError("invalid session id")
        if not isinstance(title, str) or not title or len(title) > 512:
            raise ValueError("invalid title")
        if not isinstance(raw["changes"], dict) or len(raw["changes"]) > MAX_CHANGES:
            raise ValueError("invalid changes")
        changes: dict[str, tuple[bytes | None, bytes | None]] = {}
        total = 0
        for path, pair in raw["changes"].items():
            cls._relative(path)
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("invalid change pair")
            before, after = cls._decode_bytes(pair[0]), cls._decode_bytes(pair[1])
            if before is None and after is None or before == after:
                raise ValueError("empty change")
            total += (len(before) if before is not None else 0) + (len(after) if after is not None else 0)
            if any(len(item) > MAX_FILE_BYTES for item in (before, after) if item is not None):
                raise ValueError("change exceeds file bound")
            changes[path] = (before, after)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("receipt exceeds byte bound")
        stable_commit = raw["stable_commit"]
        if stable_commit is not None and (not isinstance(stable_commit, str) or not _SHA_RE.fullmatch(stable_commit)):
            raise ValueError("invalid stable commit")
        return PreviewReceipt(parsed_id, session_id, title, changes, stable_commit, raw.get("isolated", False))

    def _load(self) -> list[PreviewReceipt]:
        try:
            info = self._storage_path.lstat()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise PreviewReceiptError("receipt ledger unavailable") from exc
        if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_STORE_BYTES:
            raise PreviewReceiptError("receipt ledger is unsafe or exceeds its bound")
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_keys)
            if (type(raw) is not dict or set(raw) != {"version", "receipts", "sha256"} or
                    type(raw["version"]) is not int or raw["version"] != 1 or
                    not isinstance(raw["receipts"], list)):
                raise ValueError("invalid store document")
            body = {"version": 1, "receipts": raw["receipts"]}
            digest = hashlib.sha256(_canonical(body)).hexdigest()
            if not isinstance(raw["sha256"], str) or not __import__("hmac").compare_digest(digest, raw["sha256"]):
                raise ValueError("store checksum mismatch")
            receipts = [self._from_payload(item) for item in raw["receipts"]]
            ids = [item.receipt_id for item in receipts]
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate receipt id")
            return receipts
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise PreviewReceiptError("receipt ledger is corrupt; refusing to replace") from exc

    def _save(self, receipts: list[PreviewReceipt]) -> None:
        body = {"version": 1, "receipts": [self._receipt_payload(item) for item in receipts]}
        document = {**body, "sha256": hashlib.sha256(_canonical(body)).hexdigest()}
        data = _canonical(document) + b"\n"
        if len(data) > _MAX_STORE_BYTES:
            raise PreviewReceiptError("receipt ledger capacity exceeded")
        self._validate_storage()
        fd, temp_name = tempfile.mkstemp(prefix=".preview-receipts-", suffix=".tmp", dir=self.storage)
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            self._validate_storage()
            os.replace(temp_name, self._storage_path)
            if os.name != "nt":
                dir_fd = os.open(self.storage, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        except BaseException as exc:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)
            if isinstance(exc, PreviewReceiptError):
                raise
            raise PreviewReceiptError("atomic receipt persistence failed") from exc

    def _active(self, receipts: list[PreviewReceipt], session_id: str) -> list[PreviewReceipt]:
        return [item for item in receipts if item.session_id == session_id and item.stable_commit is None]

    def latest(self, session_id: str) -> PreviewReceipt | None:
        self._validate_session(session_id)
        with self._locked():
            active = self._active(self._load(), session_id)
            return active[-1] if active else None

    def get(self, session_id: str, receipt_id: str) -> PreviewReceipt | None:
        self._validate_session(session_id)
        try:
            receipt_id = str(uuid.UUID(receipt_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PreviewReceiptError("invalid receipt id") from exc
        with self._locked():
            return next((item for item in self._load()
                         if item.session_id == session_id and item.receipt_id == receipt_id), None)

    def recent(self, session_id: str, limit: int = 20) -> tuple[PreviewReceipt, ...]:
        return self.list_recent(session_id, limit)

    def list_recent(self, session_id: str, limit: int = 8) -> tuple[PreviewReceipt, ...]:
        """Return this session's receipts newest-first for explicit host selection."""
        self._validate_session(session_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise PreviewReceiptError("invalid recent receipt limit")
        with self._locked():
            values = [item for item in self._load() if item.session_id == session_id]
            return tuple(reversed(values[-limit:]))

    def record(self, session_id: str, title: str,
               changes: dict[str, tuple[bytes | None, bytes | None]], *,
               receipt_id: str | None = None,
               reversal_of: PreviewReceipt | None = None) -> PreviewReceipt:
        self._validate_session(session_id)
        if not isinstance(title, str) or not title or len(title) > 512:
            raise PreviewReceiptError("invalid receipt title")
        if not isinstance(changes, dict) or len(changes) > MAX_CHANGES:
            raise PreviewReceiptError("invalid changes mapping")
        normalized: dict[str, tuple[bytes | None, bytes | None]] = {}
        for path, pair in changes.items():
            path = self._relative(path)
            if path in normalized or not isinstance(pair, tuple) or len(pair) != 2:
                raise PreviewReceiptError("invalid or duplicate change")
            before, after = pair
            if before is not None and not isinstance(before, bytes) or after is not None and not isinstance(after, bytes):
                raise PreviewReceiptError("change snapshots must be bytes or None")
            if before is None and after is None or before == after:
                continue
            if any(len(item) > MAX_FILE_BYTES for item in (before, after) if item is not None):
                raise PreviewReceiptError("source exceeds per-file bound")
            normalized[path] = (before, after)
        total = sum((len(b) if b is not None else 0) + (len(a) if a is not None else 0)
                    for b, a in normalized.values())
        if total > MAX_TOTAL_BYTES:
            raise PreviewReceiptError("receipt exceeds byte bound")
        with self._locked():
            receipts = self._load()
            if reversal_of is not None:
                if (not isinstance(reversal_of, PreviewReceipt) or reversal_of.session_id != session_id
                        or receipt_id is None or not normalized):
                    raise PreviewReceiptError("withdrawal must be a new, non-empty preview in the same session")
                self._validate_reversal_locked(receipts, reversal_of, normalized)
            if receipt_id is None:
                active = self._active(receipts, session_id)
                if len(active) > 1:
                    raise PreviewReceiptError("multiple active receipts for session; explicit selection required")
                prior = active[0] if active else None
                if prior is not None and prior.title != title:
                    raise PreviewReceiptError("session already has a different active preview")
            else:
                try:
                    receipt_id = str(uuid.UUID(receipt_id))
                except (ValueError, TypeError, AttributeError) as exc:
                    raise PreviewReceiptError("invalid receipt id") from exc
                prior = next((item for item in receipts if item.receipt_id == receipt_id), None)
                if prior is None:
                    if uuid.UUID(receipt_id).version != 4:
                        raise PreviewReceiptError("new receipt id must be a version-4 UUID")
                else:
                    if prior.session_id != session_id:
                        raise PreviewReceiptError("receipt belongs to another session")
                    if prior.title != title or prior.stable_commit is not None:
                        raise PreviewReceiptError("receipt title mismatch or receipt already promoted")
            previous = prior.changes if prior else {}
            for path, (before, after) in normalized.items():
                expected = previous[path][1] if path in previous else before
                if before != expected:
                    raise PreviewReceiptError("follow-up before bytes do not match receipt state")
                if self.snapshot_source(path) != after:
                    raise PreviewReceiptError("written after bytes do not match current sandbox state")
            aggregate = dict(previous)
            for path, (_claimed_before, after) in normalized.items():
                initial = previous[path][0] if path in previous else _claimed_before
                if initial == after:
                    aggregate.pop(path, None)
                else:
                    aggregate[path] = (initial, after)
            combined_total = sum((len(b) if b is not None else 0) + (len(a) if a is not None else 0)
                                 for b, a in aggregate.values())
            if combined_total > MAX_TOTAL_BYTES:
                raise PreviewReceiptError("consolidated receipt exceeds byte bound")
            result_id = prior.receipt_id if prior else (receipt_id or str(uuid.uuid4()))
            isolated = self.sandbox.parent.name == "evolution-drafts" and self.sandbox.name == result_id
            if prior is not None and prior.isolated != isolated:
                raise PreviewReceiptError("preview workspace mismatch")
            result = PreviewReceipt(result_id, session_id, title, aggregate, None, isolated)
            receipts = [item for item in receipts if prior is None or item.receipt_id != prior.receipt_id]
            receipts.append(result)
            self._save(receipts)
            return result

    @staticmethod
    def _validate_reversal_locked(receipts, receipt, paths) -> None:
        if not isinstance(receipt, PreviewReceipt) or not receipt.stable_commit or receipt not in receipts:
            raise PreviewReceiptError("withdrawal source is not an authoritative promoted receipt")
        allowed = {path.casefold() for path in receipt.changes}
        targets = {path.casefold() for path in paths}
        if not targets.issubset(allowed):
            raise PreviewReceiptError("withdrawal is outside the original release scope")
        for item in receipts:
            if item.stable_commit is None and targets.intersection(path.casefold() for path in item.changes):
                raise PreviewReceiptError("已有待验收改动涉及同一文件；请先处理那笔预览")

    def validate_reversal_source(self, receipt: PreviewReceipt, paths=()) -> None:
        with self._locked():
            self._validate_reversal_locked(self._load(), receipt, paths)

    def validate_current(self, receipt: PreviewReceipt) -> None:
        if not isinstance(receipt, PreviewReceipt):
            raise PreviewReceiptError("invalid receipt")
        self._validate_session(receipt.session_id)
        with self._locked():
            self._validate_current_locked(receipt)

    def _validate_current_locked(self, receipt: PreviewReceipt) -> None:
        durable = next((item for item in self._load() if item.receipt_id == receipt.receipt_id), None)
        if receipt.isolated and (self.sandbox.parent.name != 'evolution-drafts' or self.sandbox.name != receipt.receipt_id):
            raise PreviewReceiptError('wrong draft root')
        if durable != receipt:
            raise PreviewReceiptError("receipt is stale or no longer authoritative")
        if durable.stable_commit is not None:
            raise PreviewReceiptError("promoted receipt is not an active preview")
        for path, (_before, after) in receipt.changes.items():
            if self.snapshot_source(path) != after:
                raise PreviewReceiptError(f"sandbox source changed since preview: {path}")

    def mark_promoted(self, receipt: PreviewReceipt, stable_commit: str) -> PreviewReceipt:
        if not isinstance(receipt, PreviewReceipt) or not isinstance(stable_commit, str) or not _SHA_RE.fullmatch(stable_commit):
            raise PreviewReceiptError("invalid promotion claim")
        with self._locked():
            receipts = self._load()
            index = next((i for i, item in enumerate(receipts)
                          if item.receipt_id == receipt.receipt_id and item.session_id == receipt.session_id), None)
            if index is None or receipts[index] != receipt:
                raise PreviewReceiptError("promotion compare-and-swap failed")
            self._validate_current_locked(receipt)
            promoted = PreviewReceipt(receipt.receipt_id, receipt.session_id, receipt.title,
                                      dict(receipt.changes), stable_commit, receipt.isolated)
            receipts[index] = promoted
            self._save(receipts)
            return promoted

    @staticmethod
    def _validate_session(session_id: str) -> None:
        if not isinstance(session_id, str) or not session_id or len(session_id) > 256 or "\x00" in session_id:
            raise PreviewReceiptError("invalid session id")


def _identity(info: os.stat_result) -> tuple[int, int]:
    return int(info.st_dev), int(info.st_ino)


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result
