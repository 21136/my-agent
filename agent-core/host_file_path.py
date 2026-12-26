"""Common validation and confirmation identities for managed filesystem tools."""
from __future__ import annotations

import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

from host_scope import assert_path_not_denied, load_host_scope, parse_host_uri, resolve_host_path
from paths import AgentPaths


def checked_path(raw: str, *, paths: AgentPaths, write: bool) -> Path:
    if not isinstance(raw, str) or raw != raw.strip() or not raw.startswith('host:'):
        raise ValueError('需要规范托管路径 host:<id>/名称')
    host_id, relative = parse_host_uri(raw)
    if host_id == 'unrestricted' or relative == '.' or raw != f'host:{host_id}/{relative}':
        raise ValueError('仅支持已登记的托管目录下的规范子路径')
    parts = relative.split('/')
    for part in parts:
        if (part in ('', '.', '..') or part.endswith(('.', ' ')) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r'(?i:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³]) *(?:\..*)?', part)):
            raise ValueError('无效的文件或目录名称')
    config = load_host_scope(paths)
    resolved = resolve_host_path(raw, config=config, write=write)
    current = resolved.host_root
    if not current.is_dir():
        raise FileNotFoundError('托管根目录不存在')
    for part in parts:
        current /= part
        assert_path_not_denied(current, host_root=resolved.host_root, config=config, raw=raw)
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('不允许符号链接或重解析点')
        if not stat.S_ISDIR(info.st_mode) and not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            raise ValueError('仅支持普通文件和目录，不允许多硬链接')
    if current != resolved.absolute:
        raise ValueError('路径发生重定向')
    return current


def _destination(payload, paths):
    name = payload.get('new_name')
    if not isinstance(name, str) or not name or '/' in name or '\\' in name:
        raise ValueError('new_name 必须是同一目录下的单个名称')
    uri = payload['path'].rsplit('/', 1)[0] + '/' + name
    target = checked_path(uri, paths=paths, write=True)
    if target.exists():
        raise FileExistsError('同名文件或目录已存在，未覆盖')
    return uri, target


def binding(operation, payload, *, paths):
    if operation in ('create_file', 'append_file'):
        from host_file_ops import binding as file_binding
        return file_binding(operation, payload, paths=paths)
    target = checked_path(payload.get('path'), paths=paths, write=True)
    if operation == 'rename_entry':
        source = target.stat()
        _, destination = _destination(payload, paths)
        parent = target.parent.stat()
        return target, destination, source.st_dev, source.st_ino, source.st_ctime_ns, parent.st_dev, parent.st_ino
    if operation != 'create_directory' or not isinstance(payload.get('parents', False), bool):
        raise ValueError('无效操作或 parents 不是布尔值')
    if target.exists() and not target.is_dir():
        raise FileExistsError('同名文件已存在，未覆盖')
    anchor = target.parent
    if payload.get('parents'):
        anchor = next(p for p in target.parents if p.exists())
    if not anchor.is_dir():
        raise FileNotFoundError('父目录不存在，请先创建或使用 parents=true')
    info = anchor.stat()
    return target, anchor, info.st_dev, info.st_ino, target.exists()


def _rename_exclusive(source: Path, destination: Path):
    if os.name == 'nt':
        source.rename(destination)  # Windows rejects an existing destination.
    elif sys.platform.startswith('linux'):
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if not hasattr(libc, 'renameat2'):
            raise OSError('当前系统缺少防覆盖重命名支持')
        if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1):
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
    else:
        raise OSError('当前系统缺少防覆盖重命名支持')


def run(operation, payload, *, paths):
    from host_tools import _error_dict
    raw = payload.get('path')
    preview = payload.get('dry_run', False)
    created = []
    try:
        if not isinstance(preview, bool):
            raise ValueError('dry_run 必须是布尔值')
        if operation in ('create_file', 'append_file'):
            from host_file_ops import run as file_run
            return file_run(operation, payload, paths=paths)
        result = {'ok': True, 'path': raw, 'dry_run': preview}
        if operation == 'file_info':
            target = checked_path(raw, paths=paths, write=False)
            info = target.stat()
            directory = stat.S_ISDIR(info.st_mode)
            return dict(result, type='directory' if directory else 'file', name=target.name,
                        size=None if directory else info.st_size, extension='' if directory else target.suffix,
                        modified_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
        target, *identity = binding(operation, payload, paths=paths)
        if operation == 'rename_entry':
            destination = identity[0]
            if not preview:
                _rename_exclusive(target, destination)
            return dict(result, new_path=raw.rsplit('/', 1)[0] + '/' + payload['new_name'], renamed=not preview)
        anchor = identity[0]
        exists = target.is_dir()
        if not preview and not exists:
            current = anchor
            for part in target.relative_to(anchor).parts:
                current /= part
                if checked_path(raw, paths=paths, write=True) != target:
                    raise PermissionError('托管目录发生变化')
                current.mkdir()
                created.append(current.name)
        return dict(result, created=bool(created), already_exists=exists, created_count=len(created))
    except Exception as exc:
        failure = _error_dict(exc, path=raw if isinstance(raw, str) else None)
        if created:
            failure['created_count'] = len(created)
            failure['error'] += f'；已创建 {len(created)} 层父目录，未回滚'
        return failure
