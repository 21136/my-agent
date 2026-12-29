"""Bounded, sandbox-only source inspection and editing tools for experiments."""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import os
from pathlib import Path
import re
import stat
import uuid
from typing import Any

from self_evolution_protection import guard_model_write
from self_evolution_sandbox_rebuild import (
    _canonical_no_links,
    _is_source,
    _registered_sandbox,
    _safe_file,
)

_MAX_LIST_LIMIT = 200
_MAX_LIST_OFFSET = 10_000
_MAX_LIST_VISITS = 20_000
_SEARCH_SCOPES = ("desktop/src", "desktop/electron", "agent-core", "terminal-ui/src", "scripts", "tools")
_MAX_SEARCH_BYTES = 32 * 1024 * 1024
_MAX_READ_BYTES = 64 * 1024
_MAX_STATE_BYTES = 2 * 1024 * 1024
_MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_WRITE_BYTES = _MAX_FILE_BYTES
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONFIG_PARTS = frozenset({"config", "configs", "configuration", "configurations", "settings", "setting"})


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_SOURCE_TOOLS = (
    _tool(
        "inspect_experiment_source",
        "Inspect source files in the host-bound experiment workspace only (registered sandbox or isolated source draft). Search a literal UI label or symbol within one source scope (recommended first step for a UI edit), list paths with limit/offset, inspect full-file size and SHA-256 with state, or read UTF-8 byte pages. Reads and edits are limited to 2 MiB files; each read page is at most 64 KiB, and every page response includes the SHA-256 of the complete original file. Byte offsets are zero-based positions in the original UTF-8 bytes, including any BOM; page content preserves BOM and line endings and offsets must fall on UTF-8 character boundaries.",
        {
            "action": {"type": "string", "enum": ["search", "list", "state", "read"], "description": "Use search with a scope and literal query; list for paths, state for size and digest, read for a byte page."},
            "scope": {"type": "string", "enum": list(_SEARCH_SCOPES)},
            "query": {"type": "string", "minLength": 2, "maxLength": 100},
            "path_prefix": {"type": "string", "maxLength": 150, "description": "Optional case-sensitive filename, scope-relative directory/file prefix, or repo-relative prefix inside the scope."},
            "path": {"type": "string", "maxLength": 500, "description": "Repo-relative source path within an approved source root; required for state and read."},
            "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_LIST_LIMIT, "description": "For search, limits returned matches to 1-24 (default 24) and does not reduce the bounded source scan; for list, limits returned paths up to 200 (default 100)."},
            "offset": {"type": "integer", "minimum": 0, "maximum": _MAX_LIST_OFFSET},
            "max_bytes": {"type": "integer", "minimum": 4, "maximum": _MAX_READ_BYTES, "description": "Legacy alias for page_bytes. Do not provide both. The selected UTF-8 page is bounded; the response includes the full-file SHA-256."},
            "offset_bytes": {"type": "integer", "minimum": 0, "maximum": _MAX_FILE_BYTES, "description": "Zero-based byte offset in the original UTF-8 file, counting BOM bytes. Must be a UTF-8 character boundary. Valid only for read."},
            "page_bytes": {"type": "integer", "minimum": 4, "maximum": _MAX_READ_BYTES, "description": "Maximum raw UTF-8 bytes returned for this page (up to 64 KiB). BOM and line endings are preserved."},
        },
        ["action"],
    ),
    _tool(
        "edit_experiment_source",
        "Create, replace, replace one unique exact fragment, or delete UTF-8 source files in the host-bound experiment workspace only (registered sandbox or isolated source draft). Replace, replace_fragment, and delete require the expected SHA-256 of the complete original file. Edits are bounded to 2 MiB and atomically replace the file without changing its BOM or bytes outside a replaced fragment. No stable files, private/config/data paths, or Git metadata are writable; operations never stage or commit.",
        {
            "action": {"type": "string", "enum": ["create", "replace", "replace_fragment", "delete"], "description": "replace_fragment requires one exact unique old_fragment and performs an atomic full-file SHA-256 compare-and-swap."},
            "path": {"type": "string", "maxLength": 500},
            "content": {"type": "string", "maxLength": _MAX_WRITE_BYTES},
            "scope": {"type": "string", "enum": list(_SEARCH_SCOPES), "description": "Optional scope; the path must also belong to this scope."},
            "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$", "description": "Required SHA-256 of the complete original file for replace, replace_fragment, and delete."},
            "old_fragment": {"type": "string", "maxLength": _MAX_WRITE_BYTES, "description": "Exact non-empty UTF-8 fragment that must occur exactly once in the original file."},
            "replacement": {"type": "string", "maxLength": _MAX_WRITE_BYTES, "description": "UTF-8 text replacing the unique old_fragment; existing BOM and all bytes outside the fragment are preserved."},
        },
        ["action", "path"],
    ),
)


def source_tool_definitions() -> tuple[dict[str, Any], ...]:
    """Return the two strict function schemas exposed by this module."""
    return _SOURCE_TOOLS


def _check_cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise RuntimeError("experiment source operation cancelled")


def _sandbox_for(stable_root: Path) -> Path:
    if not isinstance(stable_root, Path) or not stable_root.is_absolute():
        raise ValueError("stable_root must be an absolute Path")
    stable = _canonical_no_links(stable_root, "stable root")
    if stable != stable_root:
        raise ValueError("stable_root must be canonical")
    sandbox = _registered_sandbox(stable)
    if sandbox == stable or not sandbox.is_relative_to(stable):
        raise ValueError("registered experiment sandbox is outside stable root")
    return sandbox


def _args(value: Any, allowed: set[str], required: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or any(type(key) is not str for key in value):
        raise ValueError("tool arguments must be an object")
    if set(value) - allowed or required - set(value):
        raise ValueError("invalid tool arguments")
    return value


def _relative_source(value: Any) -> str:
    if type(value) is not str or len(value) > 500 or not _is_source(value):
        raise ValueError("path must identify an allowed repo-relative source file")
    components = value.split("/")
    if any("config" in part.casefold() or Path(part).stem.casefold() in _CONFIG_PARTS for part in components):
        raise ValueError("configuration paths are not editable experiment source")
    return value


def _regular_file(sandbox: Path, rel: str) -> Path:
    target = _safe_file(sandbox, rel)
    assert target is not None
    return target


def _read_small(target: Path, maximum: int, *, limit_error: str) -> bytes:
    with target.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError(limit_error)
    return data


def _list_source(sandbox: Path, *, limit: int, offset: int, cancelled: Callable[[], bool],
                 scope: str | None = None) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= _MAX_LIST_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_LIST_LIMIT}")
    if type(offset) is not int or not 0 <= offset <= _MAX_LIST_OFFSET:
        raise ValueError(f"offset must be between 0 and {_MAX_LIST_OFFSET}")

    # Traverse only the source roots accepted by _is_source; never recurse into a link,
    # a reparse point, or a private/configuration directory.
    roots = [sandbox / "agent-core"]
    for parent, child in (("desktop", "src"), ("desktop", "electron"), ("terminal-ui", "src"), ("scripts", ""), ("tools", "")):
        roots.append(sandbox / parent / child if child else sandbox / parent)
    if scope is not None:
        roots = [sandbox / scope]
    found: list[str] = []
    visited = 0
    for root in roots:
        try:
            canonical_root = _canonical_no_links(root, "source root")
            root_info = canonical_root.lstat()
        except (FileNotFoundError, ValueError):
            continue
        if canonical_root != root or stat.S_ISLNK(root_info.st_mode) or getattr(root_info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            continue
        if not stat.S_ISDIR(root_info.st_mode):
            continue
        stack = [root]
        while stack:
            _check_cancelled(cancelled)
            directory = stack.pop()
            canonical_directory = _canonical_no_links(directory, "source directory")
            if canonical_directory != directory or not canonical_directory.is_relative_to(sandbox):
                raise ValueError("source directory is not canonical within the sandbox")
            try:
                entries = sorted(os.scandir(canonical_directory), key=lambda item: item.name, reverse=True)
            except OSError as exc:
                raise ValueError("source directory cannot be inspected") from exc
            for entry in entries:
                visited += 1
                if visited % 100 == 0:
                    _check_cancelled(cancelled)
                if visited > _MAX_LIST_VISITS:
                    raise ValueError("source listing exceeded traversal limit")
                info = entry.stat(follow_symlinks=False)
                mode = info.st_mode
                is_link = stat.S_ISLNK(mode) or bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
                if is_link:
                    continue
                rel = Path(entry.path).relative_to(sandbox).as_posix()
                if stat.S_ISDIR(mode):
                    if _is_source(rel + "/__source_probe__.py") and not any(
                        "config" in part.casefold() or Path(part).stem.casefold() in _CONFIG_PARTS for part in rel.split("/")
                    ):
                        stack.append(Path(entry.path))
                elif stat.S_ISREG(mode) and _is_source(rel):
                    try:
                        _relative_source(rel)
                    except ValueError:
                        continue
                    found.append(rel)
    found.sort()
    page = found[offset:offset + limit]
    return {"status": "ok", "paths": page, "offset": offset, "limit": limit, "has_more": offset + len(page) < len(found)}


def _search(sandbox: Path, scope: str, query: str, cancelled: Callable[[], bool], prefix: str | None = None, limit: int = 24) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 24:
        raise ValueError("search limit must be an integer between 1 and 24")
    if scope not in _SEARCH_SCOPES or type(query) is not str or not 2 <= len(query) <= 100 or any(ord(c) < 32 for c in query):
        raise ValueError("search requires an allowed source scope and one literal text fragment")
    if prefix is not None:
        if (type(prefix) is not str or len(prefix) > 150 or "\\" in prefix or ":" in prefix
                or any(part in {".", "..", ""} for part in prefix.split("/"))):
            raise ValueError("search path_prefix must be a safe path within scope")
        if prefix == scope:
            prefix = None
        elif not prefix.startswith(scope + "/"):
            scope_relative = prefix
            if "/" not in scope_relative:
                prefix = "*/" + scope_relative
            else:
                prefix = scope + "/" + scope_relative
    matches = []
    scanned = 0
    needle = query.casefold()
    offset = 0
    truncated = False
    while offset <= _MAX_LIST_OFFSET:
        page = _list_source(sandbox, limit=_MAX_LIST_LIMIT, offset=offset, cancelled=cancelled, scope=scope)
        for rel in page["paths"]:
            if prefix is not None:
                if prefix.startswith("*/"):
                    if not rel.rsplit("/", 1)[-1].startswith(prefix[2:]):
                        continue
                elif not rel.startswith(prefix):
                    continue
            _check_cancelled(cancelled)
            try:
                raw = _read_small(_regular_file(sandbox, rel), _MAX_FILE_BYTES, limit_error="source search file too large")
                scanned += len(raw)
                if scanned > _MAX_SEARCH_BYTES:
                    truncated = True
                    break
                text = raw.decode("utf-8", "strict")
            except (OSError, ValueError):
                continue
            byte_at = 0
            for line_number, line in enumerate(text.splitlines(keepends=True), 1):
                col = line.casefold().find(needle)
                if col >= 0:
                    start = max(0, col - 120)
                    # Rank literal labels/identifiers above incidental mentions in long messages.
                    rank = (0 if any(f"{quote}{needle}{quote}" in line.casefold() for quote in ('"', "'", "`", ">"))
                            or f">{needle}<" in line.casefold() else 1, len(line), rel, line_number)
                    matches.append((rank, {"path": rel, "line": line_number,
                                           "offset_bytes": byte_at + len(line[:start].encode("utf-8")),
                                           "text": line[start:start + 360].rstrip("\r\n")}))
                    if len(matches) > 200:
                        matches.sort(key=lambda pair: pair[0])
                        del matches[100:]
                        truncated = True
                byte_at += len(line.encode("utf-8"))
        if scanned > _MAX_SEARCH_BYTES or not page["has_more"]:
            break
        offset += _MAX_LIST_LIMIT
    matches.sort(key=lambda pair: pair[0])
    return {"status": "ok", "matches": [row for _rank, row in matches[:limit]],
            "truncated": truncated or offset > _MAX_LIST_OFFSET or len(matches) > limit}


def _inspect(sandbox: Path, args: dict[str, Any], cancelled: Callable[[], bool]) -> dict[str, Any]:
    args = _args(args, {"action", "path", "limit", "offset", "max_bytes", "offset_bytes", "page_bytes",
                        "scope", "query", "path_prefix"}, {"action"})
    action = args["action"]
    if action == "search":
        required = {"action", "scope", "query"}
        if required - args.keys():
            raise ValueError("search requires action, scope, and query")
        if set(args) - (required | {"path_prefix", "limit"}):
            raise ValueError("search accepts only scope, query, path_prefix, and limit")
        return _search(sandbox, args["scope"], args["query"], cancelled,
                       args.get("path_prefix"), args.get("limit", 24))
    if {"query", "path_prefix"} & args.keys():
        raise ValueError("query and path_prefix only apply to search")
    if action == "list":
        if set(args) - {"action", "limit", "offset"}:
            raise ValueError("list accepts only limit and offset")
        return _list_source(sandbox, limit=args.get("limit", 100), offset=args.get("offset", 0), cancelled=cancelled)
    if action not in {"state", "read"}:
        raise ValueError("unknown inspect action")
    if "limit" in args or "offset" in args:
        raise ValueError("state/read do not accept listing pagination")
    rel = _relative_source(args.get("path"))
    if "scope" in args and (args["scope"] not in _SEARCH_SCOPES or not rel.startswith(args["scope"] + "/")):
        raise ValueError("requested path is outside source scope")
    _check_cancelled(cancelled)
    target = _regular_file(sandbox, rel)
    raw = _read_small(target, _MAX_FILE_BYTES, limit_error="source file exceeds the 2 MiB inspection bound")
    _check_cancelled(cancelled)
    try:
        raw.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise ValueError("source file is not valid UTF-8") from exc
    digest = hashlib.sha256(raw).hexdigest()
    if action == "state":
        if {"max_bytes", "offset_bytes", "page_bytes"} & set(args):
            raise ValueError("state does not accept page parameters")
        return {"status": "ok", "path": rel, "size_bytes": len(raw), "sha256": digest}
    if "max_bytes" in args and "page_bytes" in args:
        raise ValueError("provide only page_bytes, not both page_bytes and max_bytes")
    page_bytes = args.get("page_bytes", args.get("max_bytes", 16 * 1024))
    offset = args.get("offset_bytes", 0)
    if type(page_bytes) is not int or not 4 <= page_bytes <= _MAX_READ_BYTES:
        raise ValueError("page_bytes must be between 4 bytes and the read limit")
    if type(offset) is not int or not 0 <= offset <= len(raw):
        raise ValueError("offset_bytes is outside the source file")
    try:
        raw[:offset].decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise ValueError("offset_bytes must be a UTF-8 character boundary") from exc
    end = min(offset + page_bytes, len(raw))
    while end > offset:
        try:
            content = raw[offset:end].decode("utf-8", "strict")
            break
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or exc.start < len(raw[offset:end]) - 4:
                raise ValueError("source page is not valid UTF-8") from exc
            end -= 1
    else:
        content = ""
    return {"status": "ok", "path": rel, "content": content, "offset_bytes": offset,
            "next_offset_bytes": end, "page_size_bytes": end - offset, "size_bytes": len(raw),
            "sha256": digest, "eof": end == len(raw)}


def _content_bytes(value: Any) -> bytes:
    if type(value) is not str or "\x00" in value:
        raise ValueError("content must be NUL-free UTF-8 text")
    try:
        encoded = value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise ValueError("content must be valid UTF-8 text") from exc
    if len(encoded) > _MAX_WRITE_BYTES:
        raise ValueError("source content exceeds write bound")
    return encoded


def _expected_hash(value: Any) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
    return value


def _validate_parent(sandbox: Path, rel: str) -> Path:
    parent = sandbox.joinpath(*rel.split("/")[:-1])
    canonical = _canonical_no_links(parent, "source parent")
    if canonical != parent or not canonical.is_relative_to(sandbox) or not canonical.is_dir():
        raise ValueError("source parent is not a canonical sandbox directory")
    return parent / rel.split("/")[-1]


def _create_parent_segments(sandbox: Path, rel: str, cancelled: Callable[[], bool]) -> Path:
    current = sandbox
    for component in rel.split("/")[:-1]:
        _check_cancelled(cancelled)
        candidate = current / component
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            canonical_current = _canonical_no_links(current, "source parent")
            if canonical_current != current or not current.is_relative_to(sandbox):
                raise ValueError("source parent is not canonical within the sandbox")
            try:
                candidate.mkdir()
            except FileExistsError:
                pass
            info = candidate.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or
                not stat.S_ISDIR(info.st_mode)):
            raise ValueError("source parent contains a link, reparse point, or non-directory")
        canonical_candidate = _canonical_no_links(candidate, "source parent")
        if canonical_candidate != candidate or not canonical_candidate.is_relative_to(sandbox):
            raise ValueError("source parent is not canonical within the sandbox")
        current = candidate
    return current / rel.split("/")[-1]


def _edit(sandbox: Path, args: dict[str, Any], cancelled: Callable[[], bool]) -> dict[str, Any]:
    args = _args(args, {"action", "path", "content", "expected_sha256", "old_fragment", "replacement", "scope"}, {"action", "path"})
    if "scope" in args:
        scope = args["scope"]
        if scope not in _SEARCH_SCOPES or not _relative_source(args["path"]).startswith(scope + "/"):
            raise ValueError("requested edit path is outside source scope")
        args = {k: v for k, v in args.items() if k != "scope"}
    action = args["action"]
    if action not in {"create", "replace", "replace_fragment", "delete"}:
        raise ValueError("unknown edit action")
    rel = _relative_source(args["path"])
    if action == "create":
        if set(args) != {"action", "path", "content"}:
            raise ValueError("create requires only path and content")
        content = _content_bytes(args["content"])
    elif action == "replace":
        if set(args) != {"action", "path", "content", "expected_sha256"}:
            raise ValueError("replace requires content and expected_sha256")
        expected = _expected_hash(args["expected_sha256"])
        content = _content_bytes(args["content"])
    elif action == "replace_fragment":
        if set(args) != {"action", "path", "old_fragment", "replacement", "expected_sha256"}:
            raise ValueError("replace_fragment requires old_fragment, replacement, and expected_sha256")
        expected = _expected_hash(args["expected_sha256"])
        old_fragment = _content_bytes(args["old_fragment"])
        if not old_fragment:
            raise ValueError("old_fragment must not be empty")
        replacement = _content_bytes(args["replacement"])
        content = None
    else:
        if set(args) != {"action", "path", "expected_sha256"}:
            raise ValueError("delete requires expected_sha256 and accepts no content")
        expected = _expected_hash(args["expected_sha256"])
        content = None

    _check_cancelled(cancelled)
    if action == "create":
        target = _create_parent_segments(sandbox, rel, cancelled)
        existing = _safe_file(sandbox, rel, missing_ok=True)
        if existing is not None:
            raise ValueError("source file already exists")
        # Exclusive creation cannot open or overwrite a link/file that appears in a race.
        _check_cancelled(cancelled)
        created = False
        _validate_parent(sandbox, rel)
        try:
            with target.open("xb") as stream:
                created = True
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError as exc:
            raise ValueError("source file already exists") from exc
        except Exception:
            if created:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        return {"status": "ok", "action": action, "path": rel, "sha256": hashlib.sha256(content).hexdigest()}

    target = _validate_parent(sandbox, rel)
    existing = _safe_file(sandbox, rel, missing_ok=True)
    if existing is None:
        raise ValueError("source file does not exist")
    before = _read_small(existing, _MAX_FILE_BYTES, limit_error="source file exceeds the 2 MiB edit bound")
    if hashlib.sha256(before).hexdigest() != expected:
        raise ValueError("source file changed; expected_sha256 mismatch")
    try:
        before.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise ValueError("source file is not valid UTF-8") from exc

    _check_cancelled(cancelled)
    current = _safe_file(sandbox, rel)
    assert current is not None
    latest = _read_small(current, _MAX_STATE_BYTES, limit_error="source file exceeds edit bound")
    if hashlib.sha256(latest).hexdigest() != expected:
        raise ValueError("source file changed concurrently; expected_sha256 mismatch")
    if action == "delete":
        # unlink removes a directory entry itself and does not follow a symlink.
        _validate_parent(sandbox, rel)
        _safe_file(sandbox, rel)
        current.unlink()
        return {"status": "ok", "action": action, "path": rel, "sha256": expected}

    if action == "replace_fragment":
        first_match = before.find(old_fragment)
        if first_match < 0 and b"\n" in old_fragment and b"\r" not in old_fragment:
            if old_fragment.replace(b"\n", b"\r\n") in before:
                raise ValueError("old_fragment uses LF but matching source uses CRLF; preserve CRLF in both old_fragment and replacement")
        if first_match < 0 or before.find(old_fragment, first_match + 1) >= 0:
            raise ValueError("old_fragment must occur exactly once in the source file")
        content = before[:first_match] + replacement + before[first_match + len(old_fragment):]
        if len(content) > _MAX_FILE_BYTES:
            raise ValueError("resulting source file exceeds the 2 MiB edit bound")
    assert content is not None
    temp = target.with_name(target.name + ".source-edit-" + uuid.uuid4().hex)
    try:
        with temp.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        mode = stat.S_IMODE(current.stat(follow_symlinks=False).st_mode)
        os.chmod(temp, mode)
        _check_cancelled(cancelled)
        current = _safe_file(sandbox, rel)
        assert current is not None
        if hashlib.sha256(_read_small(current, _MAX_STATE_BYTES, limit_error="source file exceeds edit bound")).hexdigest() != expected:
            raise ValueError("source file changed concurrently; expected_sha256 mismatch")
        _validate_parent(sandbox, rel)
        _safe_file(sandbox, rel)
        os.replace(temp, current)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return {"status": "ok", "action": action, "path": rel, "sha256": hashlib.sha256(content).hexdigest()}


def dispatch_source_tool(stable_root: Path, name: str, args: dict, *, cancelled: Callable[[], bool], draft_id: str | None = None) -> dict:
    """Dispatch one sandbox-scoped source operation; failures are returned as rejections."""
    try:
        if type(name) is not str or name not in {"inspect_experiment_source", "edit_experiment_source"}:
            raise ValueError("unknown experiment source tool")
        if not callable(cancelled):
            raise ValueError("cancelled must be callable")
        _check_cancelled(cancelled)
        if draft_id is not None:
            from self_evolution_draft import open_draft
            sandbox = open_draft(stable_root, draft_id)
        else:
            sandbox = _sandbox_for(stable_root)
        if name == "inspect_experiment_source":
            return _inspect(sandbox, args, cancelled)
        rel = args.get("path") if isinstance(args, dict) else None
        if type(rel) is str:
            guard_model_write(rel, operation="edit experiment source")
        return _edit(sandbox, args, cancelled)
    except Exception as exc:
        message = "source operation could not complete" if isinstance(exc, OSError) else (str(exc) or type(exc).__name__)
        return {"status": "rejected", "error": message[:400]}
