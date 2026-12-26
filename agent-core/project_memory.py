"""Project-scoped durable context for explicitly authorized project sessions."""

from __future__ import annotations
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from file_guard import atomic_write_text
from file_stage import _find_host_ref, _workspace_ref
from host_scope import HostScopeError, is_path_denied
from paths import PathError

_MAX_BYTES = 2_000_000
_MAX_ENTRIES = 200
_KINDS = frozenset({"decision", "progress"})


def _identity(session: Any):
    meta = getattr(session, "meta", None)
    pid, raw = (
        str(getattr(meta, "project_id", "") or "").strip(),
        str(getattr(meta, "project_root", "") or "").strip(),
    )
    if not pid or not raw or getattr(meta, "active_shell", "") != "project":
        return None
    try:
        from project_mode import normalize_project_id, project_dir, ProjectModeError

        if normalize_project_id(pid) != pid:
            return None
        root = Path(raw)
        if not root.is_absolute():
            root = session.paths.resolve_under_agent(raw, must_exist=True)
        root = root.resolve(strict=True)
        if (
            root != project_dir(session.paths, pid).resolve(strict=True)
            or not root.is_dir()
        ):
            return None
        return pid, root
    except (OSError, ValueError, PathError, ProjectModeError, HostScopeError):
        return None


def _authorization(session: Any, root: Path, config: Any):
    try:
        if config is None:
            return None
        ref = _find_host_ref(root, paths=session.paths, config=config)
        if ref:
            hid = ref.split(":", 1)[1].split("/", 1)[0]
            entry = config.host_by_id(hid)
            if (
                entry is None
                or not entry.read
                or is_path_denied(root, host_root=Path(entry.path), config=config)
            ):
                return None
            return ref, f"host:{hid}:{Path(entry.path).resolve()}:{entry.added_at}"
        ref = _workspace_ref(root, session.paths)
        return (ref, "workspace") if ref else None
    except (OSError, ValueError, HostScopeError):
        return None


def _version(root: Path) -> str:
    """Return a project version token from filesystem metadata only.

    Context lookup must not reopen project or material contents. Project writes
    change size/mtime, which invalidates the durable context before reuse.
    """
    digest = hashlib.sha256()
    for name in ("PROJECT.md", "SCOPE.md", "DESIGN.md", "TECH-DESIGN.md", "VERIFY.md"):
        p = root / name
        try:
            if p.is_file() and not p.is_symlink():
                stat = p.stat()
                digest.update(f"{name}\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode())
        except OSError:
            return ""
    return digest.hexdigest()


def _path(session: Any, pid: str, root: Path) -> Path:
    key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:24]
    return session.paths.data / "project_memory" / f"{pid}-{key}.json"


def _read(session: Any, pid: str, root: Path, auth) -> dict:
    p = _path(session, pid, root)
    try:
        if p.is_symlink() or p.stat().st_size > _MAX_BYTES:
            return {}
        d = json.loads(p.read_text(encoding="utf-8"))
        if (
            type(d) is dict
            and d.get("schema") == 1
            and d.get("project_id") == pid
            and d.get("root") == str(root)
            and d.get("authorization") == auth[1]
            and d.get("version") == _version(root)
        ):
            return d
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return {}


def _write(session: Any, pid: str, root: Path, auth, data: dict) -> None:
    payload = {
        "schema": 1,
        "project_id": pid,
        "root": str(root),
        "authorization": auth[1],
        "version": _version(root),
        **data,
    }
    text = json.dumps(payload, ensure_ascii=False)
    if len(text.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("project memory exceeds size limit")
    atomic_write_text(
        _path(session, pid, root), text, agent_root=session.paths.agent_root
    )


def remember_explicit(session: Any, config: Any, *, kind: str, text: str) -> bool:
    if (
        kind not in _KINDS
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > 2000
    ):
        return False
    identity = _identity(session)
    if identity is None:
        return False
    pid, root = identity
    auth = _authorization(session, root, config)
    if auth is None:
        return False
    d = _read(session, pid, root, auth)
    entries = d.get("entries", [])
    if not isinstance(entries, list):
        entries = []
    entries.append(
        {
            "kind": kind,
            "text": text.strip(),
            "at": datetime.now(timezone.utc).isoformat(),
        }
    )
    _write(
        session,
        pid,
        root,
        auth,
        {
            "directories": d.get("directories", []),
            "materials": d.get("materials", {}),
            "receipts": d.get("receipts", []),
            "entries": entries[-_MAX_ENTRIES:],
        },
    )
    return True


def remember_directory(session: Any, config: Any, root: Path) -> bool:
    identity = _identity(session)
    if identity is None:
        return False
    pid, project_root = identity
    try:
        resolved = root.resolve(strict=True)
        ref = _find_host_ref(
            resolved, paths=session.paths, config=config
        ) or _workspace_ref(resolved, session.paths)
        if not resolved.is_dir() or not ref:
            return False
        # Every matching registered root must still grant read and permit this directory.
        if any(
            resolved.is_relative_to(Path(e.path).resolve())
            and (
                not e.read
                or is_path_denied(resolved, host_root=Path(e.path), config=config)
            )
            for e in config.host_roots
        ):
            return False
    except (OSError, ValueError, HostScopeError):
        return False
    auth = _authorization(session, project_root, config)
    if auth is None:
        return False
    d = _read(session, pid, project_root, auth)
    rows = [
        x
        for x in d.get("directories", [])
        if isinstance(x, dict) and x.get("ref") != ref
    ]
    rows.append({"ref": ref, "root": str(resolved)})
    _write(
        session,
        pid,
        project_root,
        auth,
        {
            "directories": rows[-20:],
            "materials": d.get("materials", {}),
            "receipts": d.get("receipts", []),
            "entries": d.get("entries", []),
        },
    )
    return True


def remember_receipts(session: Any, config: Any, request: dict[str, Any]) -> None:
    identity = _identity(session)
    if identity is None or not isinstance(request, dict):
        return
    pid, project_root = identity
    auth = _authorization(session, project_root, config)
    if auth is None:
        return
    try:
        directory = Path(request["directory_root"]).resolve(strict=True)
        ref = _find_host_ref(
            directory, paths=session.paths, config=config
        ) or _workspace_ref(directory, session.paths)
        if not ref or not directory.is_dir():
            return
        if any(
            directory.is_relative_to(Path(e.path).resolve())
            and (
                not e.read
                or is_path_denied(directory, host_root=Path(e.path), config=config)
            )
            for e in config.host_roots
        ):
            return
        d = _read(session, pid, project_root, auth)
        rows = d.get("receipts", [])
        mats = d.get("materials", {})
        if not isinstance(rows, list):
            rows = []
        if not isinstance(mats, dict):
            mats = {}
        for item in request.get("receipts", []):
            if not isinstance(item, dict) or item.get("status") != "responded":
                continue
            rel = item.get("path")
            sha = item.get("sha256")
            if (
                not isinstance(rel, str)
                or not isinstance(sha, str)
                or len(sha) != 64
                or any(c not in "0123456789abcdefABCDEF" for c in sha)
            ):
                continue
            rows.append(
                {
                    "directory_ref": ref,
                    "directory_root": str(directory),
                    "path": rel,
                    "sha256": sha.lower(),
                    "status": "responded",
                    "model": str(item.get("model", ""))[:120],
                    "at": datetime.now(timezone.utc).isoformat(),
                }
            )
            mats[ref + "/" + rel] = sha.lower()
        mats = dict(list(mats.items())[-_MAX_ENTRIES:])
        _write(
            session,
            pid,
            project_root,
            auth,
            {
                "directories": d.get("directories", []),
                "materials": mats,
                "receipts": rows[-_MAX_ENTRIES:],
                "entries": d.get("entries", []),
            },
        )
    except (KeyError, OSError, ValueError, HostScopeError):
        return


def project_context(session: Any, config: Any) -> dict[str, Any]:
    """Read bounded metadata only; never opens material file contents."""
    identity = _identity(session)
    if identity is None:
        return {}
    pid, root = identity
    auth = _authorization(session, root, config)
    if auth is None:
        return {}
    d = _read(session, pid, root, auth)
    dirs = []
    for row in (
        d.get("directories", [])[:20]
        if isinstance(d.get("directories", []), list)
        else []
    ):
        try:
            target = Path(row["root"]).resolve(strict=True)
            ref = _find_host_ref(
                target, paths=session.paths, config=config
            ) or _workspace_ref(target, session.paths)
            denied = any(
                target.is_relative_to(Path(e.path).resolve())
                and (
                    not e.read
                    or is_path_denied(target, host_root=Path(e.path), config=config)
                )
                for e in config.host_roots
            )
            if ref == row.get("ref") and target.is_dir() and not denied:
                dirs.append({"ref": ref, "root": str(target)})
        except (KeyError, OSError, ValueError, HostScopeError):
            continue
    receipts = []
    for row in (
        d.get("receipts", [])[-30:] if isinstance(d.get("receipts", []), list) else []
    ):
        try:
            directory = Path(row["directory_root"]).resolve(strict=True)
            path = (directory / row["path"]).resolve(strict=False)
            ref = _find_host_ref(
                directory, paths=session.paths, config=config
            ) or _workspace_ref(directory, session.paths)
            denied = any(
                path.is_relative_to(Path(e.path).resolve())
                and (
                    not e.read
                    or is_path_denied(path, host_root=Path(e.path), config=config)
                )
                for e in config.host_roots
            )
            if (
                ref == row.get("directory_ref")
                and path.is_relative_to(directory)
                and not denied
                and isinstance(row.get("sha256"), str)
            ):
                receipts.append(
                    {
                        k: row[k]
                        for k in (
                            "directory_ref",
                            "directory_root",
                            "path",
                            "status",
                            "model",
                            "sha256",
                        )
                    }
                )
        except (KeyError, OSError, ValueError, HostScopeError):
            continue
    entries = d.get("entries", [])
    if not isinstance(entries, list):
        entries = []
    return {
        "directories": dirs,
        "receipts": receipts,
        "entries": [
            x for x in entries[-30:] if isinstance(x, dict) and x.get("kind") in _KINDS
        ],
    }
