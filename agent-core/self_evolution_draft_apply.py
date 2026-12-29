"""Safely apply and withdraw independent Desktop source preview receipts.

This module deliberately does not use Git and never mutates the preview receipt
store. Each apply is guarded by exact byte comparisons, same-directory atomic
replacements, durable private backups, and a small compare-and-swap state file.
"""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from typing import Callable

_STATE_DIR = ".self-evolution-draft-apply"
_LOCK = threading.RLock()
_MAX_FILES = 1000
_MAX_FILE = 8 * 1024 * 1024
_MAX_TOTAL = 64 * 1024 * 1024


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _safe_rel(rel: str) -> str:
    if type(rel) is not str or not rel or "\\" in rel or "\x00" in rel:
        raise ValueError("回执包含非法路径")
    from self_evolution_sandbox_rebuild import _is_source
    from self_evolution_protection import guard_model_write
    if not _is_source(rel):
        raise ValueError('文件不在源码范围内')
    guard_model_write(rel)
    parts = rel.split("/")
    if len(parts) < 3 or parts[:2] != ["desktop", "src"] or any(p in ("", ".", "..") for p in parts):
        raise ValueError("只允许 desktop/src 下的文件")
    if Path(parts[-1]).suffix.casefold() not in (".ts", ".css"):
        raise ValueError("只允许 TypeScript/CSS 文件")
    if any(p.startswith(".") for p in parts):
        raise ValueError("不允许隐藏路径")
    return "/".join(parts)


def _walk_root(root: Path) -> Path:
    root = Path(os.path.abspath(root))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("稳定目录不可用")
    # Reject reparse points/symlinks in every root component.
    current = Path(root.anchor)
    for part in root.parts[1:]:
        current /= part
        st = current.lstat()
        if _is_link(st):
            raise ValueError("稳定目录路径包含链接")
    return root


def _is_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _entry(root: Path, rel: str, *, create_parents: bool = False) -> Path:
    path = root
    parts = rel.split("/")
    for index, part in enumerate(parts[:-1]):
        path /= part
        if not path.exists() and create_parents:
            path.mkdir()
        try:
            st = path.lstat()
        except FileNotFoundError:
            return path.joinpath(*parts[index + 1:])
        if _is_link(st) or not stat.S_ISDIR(st.st_mode):
            raise ValueError("目标目录为链接或非目录: " + rel)
    return path / parts[-1]


def _read(root: Path, rel: str) -> tuple[bytes | None, os.stat_result | None]:
    path = _entry(root, rel)
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None, None
    if _is_link(before) or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("目标不是唯一普通文件: " + rel)
    if before.st_size > _MAX_FILE:
        raise ValueError("目标文件超过大小限制: " + rel)
    data = path.read_bytes()
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or len(data) != before.st_size:
        raise RuntimeError("读取期间文件发生变化: " + rel)
    return data, after


@contextlib.contextmanager
def _file_lock(path: Path):
    """Cross-process lock, with a process lock for Windows' byte-range semantics."""
    with _LOCK:
        try:
            lst = path.lstat()
        except FileNotFoundError:
            lst = None
        if lst is not None and (_is_link(lst) or not stat.S_ISREG(lst.st_mode) or lst.st_nlink != 1):
            raise ValueError("采用锁文件不安全")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1:
                raise ValueError("采用锁文件不安全")
            if os.name == "nt":
                import msvcrt
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            with contextlib.suppress(OSError):
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _atomic(path: Path, data: bytes | None, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if data is None:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    fd, tmp = tempfile.mkstemp(prefix=".draft-apply-", dir=path.parent)
    try:
        if os.name != "nt":
            os.fchmod(fd, mode & 0o777)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        if os.name != "nt":
            dfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _state_path(root: Path, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", receipt_id):
        raise ValueError("回执标识非法")
    d = root / _STATE_DIR
    if d.exists() or d.is_symlink():
        st = d.lstat()
        if _is_link(st) or not stat.S_ISDIR(st.st_mode):
            raise ValueError("采用状态目录不安全")
    return d / (receipt_id + ".json")


def _load_state(path: Path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if _is_link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 2 * 1024 * 1024:
        raise ValueError("采用状态文件不安全")
    raw = json.loads(path.read_text("utf-8"))
    body = raw["body"]
    if hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != raw.get("sha256"):
        raise ValueError("采用状态校验失败")
    return body


def _save_state(path: Path, body: dict) -> None:
    raw_body = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    envelope = json.dumps({"body": body, "sha256": hashlib.sha256(raw_body).hexdigest()}, sort_keys=True, separators=(",", ":")).encode()
    _atomic(path, envelope, 0o600)


def _patch(rel: str, before: bytes | None, after: bytes | None) -> str:
    def lines(b):
        return (b or b"").decode("utf-8", "replace").splitlines(keepends=True)
    return "".join(difflib.unified_diff(lines(before), lines(after), fromfile="a/" + rel, tofile="b/" + rel))



def is_processed(stable: Path, receipt) -> bool:
    return _load_state(_state_path(_walk_root(stable), receipt.receipt_id)) is not None


def is_applied(stable: Path, receipt) -> bool:
    """Whether this receipt has a durable applied (not withdrawn) adoption record.

    This reports ledger status, not whether files remain untouched; callers can
    use it as a write guard and ``apply_draft(..., undo=True)`` performs the
    stronger live-byte and backup checks before withdrawal.
    """
    root = _walk_root(Path(stable))
    rid = getattr(receipt, "receipt_id", None)
    changes = getattr(receipt, "changes", None)
    if not isinstance(changes, dict):
        return False
    path = _state_path(root, rid)
    if not path.parent.exists():
        return False
    with _file_lock(path.parent / ".lock"):
        state = _load_state(path)
        if not state or state.get("status") != "applied" or state.get("receipt_id") != rid:
            return False
        files = state.get("files")
        if not isinstance(files, list) or len(files) != len(changes):
            return False
        expected = {}
        for rel, pair in changes.items():
            try:
                rel = _safe_rel(rel)
            except ValueError:
                return False
            if not isinstance(pair, tuple) or len(pair) != 2:
                return False
            expected[rel] = _digest(pair[1])
        recorded = {item.get("path"): item.get("applied_sha256") for item in files if isinstance(item, dict)}
        return len(recorded) == len(files) and recorded == expected

def apply_draft(stable: Path, receipt, *, undo: bool, confirmed: Callable[[str], bool], cancelled: Callable[[], bool]) -> str:
    """Apply or withdraw a trusted independent PreviewReceipt; returns human-readable outcome."""
    if type(undo) is not bool or not callable(confirmed) or not callable(cancelled):
        raise ValueError("调用参数无效")
    root = _walk_root(Path(stable))
    if getattr(receipt, "isolated", False) is not True or getattr(receipt, "stable_commit", None) is not None:
        raise ValueError("只接受尚未发布的独立预览回执")
    changes = getattr(receipt, "changes", None)
    rid = getattr(receipt, "receipt_id", None)
    if not isinstance(changes, dict) or not changes or len(changes) > _MAX_FILES:
        raise ValueError("回执无改动或超出文件数限制")
    normalized = {}
    folded = set()
    total = 0
    for rel, pair in changes.items():
        rel = _safe_rel(rel)
        if rel.casefold() in folded or not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError("回执存在重复路径或格式错误")
        folded.add(rel.casefold())
        before, after = pair
        if (before is not None and not isinstance(before, bytes)) or (after is not None and not isinstance(after, bytes)) or (before is None and after is None):
            raise ValueError("回执内容格式错误")
        total += sum(len(x) for x in (before, after) if x is not None)
        if any(len(x) > _MAX_FILE for x in (before, after) if x is not None):
            raise ValueError("回执文件超过大小限制")
        normalized[rel] = (before, after)
    if total > _MAX_TOTAL:
        raise ValueError("回执总量超过限制")
    state_path = _state_path(root, rid)
    state_dir = state_path.parent
    state_dir.mkdir(mode=0o700, exist_ok=True)
    _walk_root(root)
    with _file_lock(state_dir / ".lock"):
        state = _load_state(state_path)
        old_state_bytes = state_path.read_bytes() if state is not None else None
        if undo:
            if not state or state.get("status") != "applied" or state.get("receipt_id") != rid:
                raise ValueError("该回执没有可撤回的已采用状态")
            expected = {item["path"]: item for item in state["files"]}
            if set(expected) != set(normalized):
                raise ValueError("撤回回执与采用记录不一致")
            targets = {rel: (normalized[rel][1], normalized[rel][0]) for rel in normalized}
        else:
            if state is not None:
                raise ValueError("该回执已处理；不能重复采用")
            targets = normalized
        # Confirm against a human-readable exact diff before any stable write.
        report = "撤回" if undo else "采用"
        chunks = [f"{report}独立预览 {rid}\n"]
        snapshots = {}
        for rel, (expected_bytes, replacement) in sorted(targets.items()):
            current, st = _read(root, rel)
            if current != expected_bytes:
                raise RuntimeError("稳定文件与回执预期不一致，拒绝操作: " + rel)
            if undo:
                record = expected[rel]
                if _digest(current) != record["applied_sha256"]:
                    raise RuntimeError("采用后文件已变化，拒绝撤回: " + rel)
                backup_name = record.get("backup", "")
                if backup_name and not re.fullmatch(re.escape(rid) + r"-[0-9]{4}\.bak", backup_name):
                    raise ValueError("采用备份路径无效")
                backup = state_dir / backup_name
                if backup_name:
                    try:
                        bst = backup.lstat()
                    except FileNotFoundError as exc:
                        raise ValueError("撤回备份缺失: " + rel) from exc
                    if _is_link(bst) or not stat.S_ISREG(bst.st_mode) or bst.st_nlink != 1:
                        raise ValueError("撤回备份不是安全普通文件: " + rel)
                if replacement is not None and backup.read_bytes() != replacement:
                    raise RuntimeError("撤回备份校验失败: " + rel)
            snapshots[rel] = (current, st, replacement)
            chunks.append(_patch(rel, current, replacement) or f"--- a/{rel}\n+++ b/{rel}\n(内容无差异)\n")
        diff = "\n".join(chunks)
        if cancelled():
            return "已取消；未修改文件。"
        if not confirmed(diff):
            return "未确认；未修改文件。"
        if cancelled():
            return "已取消；未修改文件。"
        # Recheck after the UI confirmation to close the user-think-time race.
        for rel, (current, _st, _replacement) in snapshots.items():
            latest, _ = _read(root, rel)
            if latest != current:
                raise RuntimeError("确认期间稳定文件发生并发修改: " + rel)
        backups = []
        if not undo:
            try:
                for i, (rel, (old, _st, _new)) in enumerate(snapshots.items()):
                    name = f"{rid}-{i:04d}.bak"
                    if old is not None:
                        _atomic(state_dir / name, old, 0o600)
                    backups.append({"path": rel, "backup": name if old is not None else "", "before_sha256": _digest(old), "applied_sha256": _digest(_new)})
            except BaseException:
                for item in backups:
                    if item["backup"]:
                        with contextlib.suppress(OSError):
                            (state_dir / item["backup"]).unlink()
                raise
        written = []
        try:
            for rel, (old, st, new) in snapshots.items():
                if cancelled():
                    raise RuntimeError("操作已取消")
                now, _ = _read(root, rel)
                if now != old:
                    raise RuntimeError("写入前并发修改: " + rel)
                path = _entry(root, rel, create_parents=True)
                _atomic(path, new, stat.S_IMODE(st.st_mode) if st else 0o644)
                written.append((rel, old, st))
            for rel, (_, _, new) in snapshots.items():
                if _read(root, rel)[0] != new:
                    raise RuntimeError('写入后内容变化: ' + rel)
            if not undo:
                _save_state(state_path, {"receipt_id": rid, "status": "applied", "files": backups})
            else:
                _save_state(state_path, {"receipt_id": rid, "status": "undone", "files": state["files"]})
        except BaseException as exc:
            rollback_errors = []
            try:
                _atomic(state_path, old_state_bytes, 0o600)
            except BaseException as rollback_exc:
                rollback_errors.append("状态恢复失败: " + str(rollback_exc))
            for rel, old, st in reversed(written):
                try:
                    if _read(root, rel)[0] != snapshots[rel][2]:
                        raise RuntimeError('回退前文件另有变化: ' + rel)
                    path = _entry(root, rel, create_parents=True)
                    _atomic(path, old, stat.S_IMODE(st.st_mode) if st else 0o644)
                except BaseException as rollback_exc:
                    rollback_errors.append(str(rollback_exc))
            if rollback_errors:
                raise RuntimeError("操作失败且回退不完整；保留备份，需人工恢复: " + "; ".join(rollback_errors)) from exc
            raise
        return ("已撤回并恢复原文件；回执与备份保留。" if undo else "已采用；精确备份与可撤回状态已保存。")
