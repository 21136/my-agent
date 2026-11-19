"""Safely reconstruct the registered auto-evolution sandbox from stable source."""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
import uuid

_TIMEOUT = 20
_RESULT_PATH_LIMIT = 100
_CONFIG_PARTS = frozenset({"config", "configs", "configuration", "configurations", "settings", "setting"})
_MAX_OUTPUT = 64 * 1024 * 1024
_SOURCE_EXTENSIONS = frozenset({".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".html", ".css", ".scss", ".sh", ".bat", ".ps1", ".sql", ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".java", ".kt", ".swift", ".vue", ".svelte"})
_SOURCE_ROOTS = frozenset({"agent-core", "desktop/src", "desktop/electron", "terminal-ui/src", "scripts", "tools"})
_PRIVATE_PARTS = frozenset({"data", "workspace", "profile", "private", "secrets", "credentials", ".env", "node_modules", "vendor", "dist", "build", "target", ".venv", "venv", "__pycache__", ".git"})
_PRIVATE_NAME = re.compile(r"(^|[_.-])(secret|credential|token|password|local|private)([_.-]|$)", re.I)


class SandboxGitTimeout(RuntimeError):
    """A local Git read timed out before sandbox writes were attempted."""

    def __init__(self, operation: str) -> None:
        self.operation = operation
        super().__init__("Git 仓库检查超时；未进入实验区写入阶段。")


def _git_executable() -> Path:
    if os.name == "nt":
        # Use the installed Git for Windows, as the desktop Git broker does.
        # Otherwise resolve an absolute .exe from PATH (not cmd/bat shims).
        for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            prefix = Path(os.environ.get(name, ""))
            candidate = prefix / "Git" / "cmd" / "git.exe"
            if prefix.is_absolute() and candidate.is_file():
                return candidate.resolve(strict=True)
        candidates = (Path(entry.strip('"')) / "git.exe" for entry in os.get_exec_path() if entry)
        for candidate in candidates:
            if candidate.is_absolute() and candidate.is_file():
                return candidate.resolve(strict=True)
    else:
        found = shutil.which("git")
        if found and Path(found).is_absolute():
            return Path(found).resolve(strict=True)
    raise RuntimeError("未找到本机 Git 可执行文件；未进入实验区写入阶段。")


def _git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LITERAL_PATHSPECS": "1"})
    executable = _git_executable()
    command = [str(executable), "--no-pager", "--literal-pathspecs", "-c", f"safe.directory={root.as_posix()}",
               "-c", "core.fsmonitor=false", "-C", str(root), *args]
    stdio = {"stdin": subprocess.DEVNULL} if input_bytes is None else {"input": input_bytes}
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=False, env=env, timeout=_TIMEOUT, creationflags=flags, **stdio)
    except subprocess.TimeoutExpired:
        logging.getLogger("my_agent.sidecar").warning(
            "experiment Git read timed out: operation=%s git=%s timeout_sec=%s", args[0], executable, _TIMEOUT,
        )
        raise SandboxGitTimeout(args[0]) from None
    if len(proc.stdout) > _MAX_OUTPUT or len(proc.stderr) > _MAX_OUTPUT:
        raise ValueError("Git metadata exceeded the rebuild limit")
    if proc.returncode:
        raise ValueError("sandbox rebuild Git metadata is unavailable")
    return proc.stdout


def _canonical_no_links(path: Path, label: str) -> Path:
    candidate = Path(os.path.abspath(os.fspath(path)))
    probe = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        probe /= part
        try:
            info = probe.lstat()
        except OSError as exc:
            raise ValueError(f"{label} does not exist or cannot be inspected") from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise ValueError(f"{label} contains a link or reparse point")
    resolved = candidate.resolve(strict=True)
    if os.path.normcase(os.path.normpath(str(candidate))) != os.path.normcase(os.path.normpath(str(resolved))):
        raise ValueError(f"{label} is not canonical")
    return resolved


def _is_source(path: str) -> bool:
    if not path or "\\" in path or path.startswith("/") or any(unicodedata.category(c).startswith("C") for c in path):
        return False
    parts = path.split("/")
    if any(part in {"", ".", ".."} or part.casefold() in _PRIVATE_PARTS for part in parts):
        return False
    if any("config" in part.casefold() or Path(part).stem.casefold() in _CONFIG_PARTS for part in parts):
        return False
    if any(_PRIVATE_NAME.search(part) for part in parts):
        return False
    name = parts[-1]
    if any(part.endswith((".", " ")) or ":" in part for part in parts):
        return False
    stem = name.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        return False
    source_root = (parts[0].casefold() if parts[0].casefold() in {"agent-core", "scripts", "tools"}
                   else "/".join(parts[:2]).casefold())
    if source_root not in _SOURCE_ROOTS:
        return False
    suffix = Path(name).suffix.casefold()
    if suffix not in _SOURCE_EXTENSIONS:
        return False
    return True


def _safe_file(root: Path, rel: str, *, missing_ok: bool = False) -> Path | None:
    parts = rel.split("/")
    current = root
    for i, component in enumerate(parts):
        current = current / component
        try:
            info = current.lstat()
        except FileNotFoundError:
            if missing_ok:
                return None
            raise ValueError("source path disappeared during rebuild")
        except OSError as exc:
            raise ValueError("source path cannot be inspected") from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise ValueError("source path contains a link or reparse point")
        if i < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ValueError("source path parent is not a directory")
        if i == len(parts) - 1 and not stat.S_ISREG(info.st_mode):
            raise ValueError("source path is not a regular file")
    if not current.resolve(strict=True).is_relative_to(root):
        raise ValueError("source path escapes its checkout")
    return current


def _tracked(root: Path, revision: str | None = None) -> tuple[str, ...]:
    args = ["ls-tree", "-r", "-z", "--name-only", revision] if revision else ["ls-files", "-z"]
    raw = _git(root, *args)
    return tuple(item.decode("utf-8", "strict") for item in raw.split(b"\x00") if item)


def _tree_modes(root: Path, revision: str) -> dict[str, str]:
    raw = _git(root, "ls-tree", "-r", "-z", revision)
    modes: dict[str, str] = {}
    for record in raw.split(b"\x00"):
        if not record:
            continue
        metadata, rel = record.split(b"\t", 1)
        mode = metadata.split(b" ", 1)[0].decode("ascii", "strict")
        modes[rel.decode("utf-8", "strict")] = mode
    return modes


def _batch_blobs(root: Path, revision: str, paths: list[str]) -> dict[str, bytes]:
    if not paths:
        return {}
    requests = b"".join(f"{revision}:{path}\n".encode("utf-8", "strict") for path in paths)
    raw = _git(root, "cat-file", "--batch", input_bytes=requests)
    blobs: dict[str, bytes] = {}
    cursor = 0
    for path in paths:
        header_end = raw.find(b"\n", cursor)
        if header_end < 0:
            raise ValueError("Git returned a truncated source blob batch")
        fields = raw[cursor:header_end].split()
        if len(fields) != 3 or fields[1] != b"blob":
            raise ValueError("stable commit source blob is unavailable")
        try:
            size = int(fields[2])
        except ValueError as exc:
            raise ValueError("Git returned an invalid source blob size") from exc
        start = header_end + 1
        finish = start + size
        if size < 0 or finish >= len(raw) or raw[finish:finish + 1] != b"\n":
            raise ValueError("Git returned a truncated source blob")
        blobs[path] = raw[start:finish]
        cursor = finish + 1
    if cursor != len(raw):
        raise ValueError("Git returned unexpected source blob data")
    return blobs


def _registered_sandbox(stable: Path) -> Path:
    expected = _canonical_no_links(stable / ".worktrees" / "sandbox", "registered sandbox path")
    expected_key = os.path.normcase(os.path.normpath(str(expected)))
    common = _canonical_no_links(
        Path(os.fsdecode(_git(stable, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())),
        "Git common directory",
    )
    entries = _git(stable, "worktree", "list", "--porcelain").decode("utf-8", "strict").splitlines()
    registered = False
    current: Path | None = None
    branch_ok = False
    for line in entries + [""]:
        if line.startswith("worktree "):
            current = Path(os.path.abspath(line[9:]))
            branch_ok = False
        elif line == "branch refs/heads/experiment/sandbox":
            branch_ok = True
        elif not line and current is not None:
            # Compare the registry spelling before resolving, so a junction alias cannot
            # acquire the identity of the canonical sandbox directory.
            current_key = os.path.normcase(os.path.normpath(str(current)))
            if branch_ok and current_key == expected_key:
                _canonical_no_links(current, "registered sandbox worktree")
                registered = True
            current = None
    if not registered or expected == stable:
        raise ValueError("registered sandbox worktree .worktrees/sandbox on experiment/sandbox was not found")
    sandbox = _canonical_no_links(expected, "sandbox")
    sandbox_common = _canonical_no_links(
        Path(os.fsdecode(_git(sandbox, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())),
        "sandbox Git common directory",
    )
    if os.path.normcase(str(common)) != os.path.normcase(str(sandbox_common)):
        raise ValueError("sandbox does not share the stable Git common directory")
    return sandbox


def _cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise RuntimeError("sandbox rebuild cancelled")


def rebuild_sandbox(stable_root: Path, *, source: str, cancelled: Callable[[], bool]) -> dict:
    """Align safe source files in the registered sandbox with stable source.

    A retained recovery snapshot outside both checkouts is returned for manual audit. Files and
    index entries change only for recognized source paths; private/local data, unknown
    untracked files and all other worktrees remain untouched.
    """
    if not isinstance(stable_root, Path) or not stable_root.is_absolute():
        raise ValueError("stable_root must be an absolute canonical Path")
    if source not in {"stable_commit", "stable_worktree"}:
        raise ValueError("source must be stable_commit or stable_worktree, never a path")
    if not callable(cancelled):
        raise ValueError("cancelled must be callable")
    stable = _canonical_no_links(stable_root, "stable root")
    if stable != stable_root:
        raise ValueError("stable root must be canonical")
    if os.path.normcase(os.path.normpath(_git(stable, "rev-parse", "--show-toplevel").decode().strip())) != os.path.normcase(os.path.normpath(str(stable))):
        raise ValueError("stable_root must be the Git worktree root")
    sandbox = _registered_sandbox(stable)
    _cancelled(cancelled)

    stable_head = _git(stable, "rev-parse", "HEAD").decode("ascii").strip()
    stable_head_paths = _tracked(stable, stable_head)
    if source == "stable_commit":
        stable_modes = _tree_modes(stable, stable_head)
        stable_source_paths = [p for p in stable_head_paths if _is_source(p)]
        if any(stable_modes.get(p) not in {"100644", "100755"} for p in stable_source_paths):
            raise ValueError("stable commit contains a non-regular source path")
        desired = _batch_blobs(stable, stable_head, stable_source_paths)
    else:
        stable_index_paths = _tracked(stable)
        stable_untracked_raw = _git(stable, "ls-files", "--others", "--exclude-standard", "-z")
        stable_untracked = tuple(item.decode("utf-8", "strict") for item in stable_untracked_raw.split(b"\x00") if item)
        stable_source_paths = sorted(set(stable_head_paths) | set(stable_index_paths) | set(stable_untracked))
        desired: dict[str, bytes] = {}
        for rel in stable_source_paths:
            if not _is_source(rel):
                continue
            _cancelled(cancelled)
            path = _safe_file(stable, rel, missing_ok=True)
            if path is not None:
                desired[rel] = path.read_bytes()

    sandbox_index_paths = set(_tracked(sandbox))
    sandbox_tracked = sandbox_index_paths | set(_tracked(sandbox, "HEAD"))
    sandbox_untracked_raw = _git(sandbox, "ls-files", "--others", "--exclude-standard", "-z")
    sandbox_untracked = {item.decode("utf-8", "strict") for item in sandbox_untracked_raw.split(b"\x00") if item}
    sandbox_controlled = {p for p in sandbox_tracked if _is_source(p)} | {p for p in sandbox_untracked if _is_source(p)}
    remove = {p for p in sandbox_controlled if p not in desired}
    writes: dict[str, bytes] = {}
    preserved_collisions: list[str] = []
    for rel, content in desired.items():
        target = _safe_file(sandbox, rel, missing_ok=True)
        if target is None:
            writes[rel] = content
        elif rel not in sandbox_controlled:
            preserved_collisions.append(rel)
        elif target.read_bytes() != content:
            writes[rel] = content
    affected = set(writes) | remove
    _cancelled(cancelled)
    if not affected:
        return {"status": "already_aligned", "rebuilt": False,
                "summary": "sandbox working source already matches the selected stable source; index untouched",
                "source": source, "stable_head": stable_head, "sandbox": str(sandbox),
                "changed": 0, "added": [], "added_count": 0,
                "updated": [], "updated_count": 0, "removed": [], "removed_count": 0,
                "paths_truncated": False,
                "preserved_untracked_collisions": sorted(preserved_collisions[:_RESULT_PATH_LIMIT]),
                "snapshot": None, "index_unchanged": True}

    snapshot_parent = Path(tempfile.gettempdir()).resolve(strict=True)
    common_dir = _canonical_no_links(
        Path(os.fsdecode(_git(stable, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())),
        "Git common directory",
    )
    protected_roots = (stable, sandbox, common_dir)
    if any(snapshot_parent == root or root in snapshot_parent.parents for root in protected_roots):
        raise ValueError("recovery snapshot location must be outside stable and sandbox checkouts")
    snapshot = Path(tempfile.mkdtemp(prefix="self-evolution-sandbox-rebuild-", dir=str(snapshot_parent)))
    records: dict[str, dict] = {}
    added_paths = sorted(p for p in writes if p not in sandbox_tracked)
    updated_paths = sorted(p for p in writes if p in sandbox_tracked)
    removed_paths = sorted(remove)
    for rel in sorted(affected):
        target = _safe_file(sandbox, rel, missing_ok=True)
        backup_name = None
        mode = None
        before_hash = None
        if target is not None:
            data = target.read_bytes()
            mode = stat.S_IMODE(target.stat().st_mode)
            before_hash = hashlib.sha256(data).hexdigest()
            backup_name = hashlib.sha256(rel.encode("utf-8")).hexdigest() + ".bin"
            (snapshot / backup_name).write_bytes(data)
        records[rel] = {"path": rel, "operation": "removed" if rel in remove else ("added" if rel in added_paths else "updated"),
                        "backup": backup_name, "mode": mode, "before_sha256": before_hash,
                        "after_sha256": hashlib.sha256(writes[rel]).hexdigest() if rel in writes else None}
    manifest = {"format": 1, "stable_head": stable_head, "source": source,
                "sandbox": str(sandbox), "files": list(records.values()),
                "counts": {"added": len(added_paths), "updated": len(updated_paths), "removed": len(removed_paths)},
                "index_mutated": False}
    (snapshot / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    mutated: list[str] = []
    changed = 0
    try:
        for rel in sorted(affected):
            _cancelled(cancelled)
            target = sandbox / rel
            if rel in remove:
                existing = _safe_file(sandbox, rel, missing_ok=True)
                existing_hash = hashlib.sha256(existing.read_bytes()).hexdigest() if existing is not None else None
                if existing_hash != records[rel]["before_sha256"]:
                    raise RuntimeError("sandbox source changed concurrently before removal: " + rel)
                if existing is not None:
                    existing.unlink()
                    mutated.append(rel)
                    changed += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            current = _safe_file(sandbox, rel, missing_ok=True)
            current_hash = hashlib.sha256(current.read_bytes()).hexdigest() if current is not None else None
            if current_hash != records[rel]["before_sha256"]:
                raise RuntimeError("sandbox source changed concurrently before replacement: " + rel)
            temp = target.with_name(target.name + ".rebuild-" + uuid.uuid4().hex)
            try:
                with temp.open("xb") as stream:
                    stream.write(writes[rel])
                    stream.flush()
                    os.fsync(stream.fileno())
                if records[rel]["mode"] is not None:
                    os.chmod(temp, records[rel]["mode"])
                latest = _safe_file(sandbox, rel, missing_ok=True)
                latest_hash = hashlib.sha256(latest.read_bytes()).hexdigest() if latest is not None else None
                if latest_hash != records[rel]["before_sha256"]:
                    raise RuntimeError("sandbox source changed concurrently before install: " + rel)
                os.replace(temp, target)
                mutated.append(rel)
                changed += 1
            finally:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
        _cancelled(cancelled)
    except Exception as original:
        rollback_errors: list[str] = []
        for rel in reversed(mutated):
            record = records[rel]
            target = sandbox / rel
            try:
                current = _safe_file(sandbox, rel, missing_ok=True)
                current_hash = hashlib.sha256(current.read_bytes()).hexdigest() if current is not None else None
                if current_hash != record["after_sha256"]:
                    rollback_errors.append(rel + " changed concurrently; preserved")
                    continue
                if record["backup"] is None:
                    if current is not None:
                        current.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    restore = target.with_name(target.name + ".restore-" + uuid.uuid4().hex)
                    with restore.open("xb") as stream:
                        stream.write((snapshot / record["backup"]).read_bytes())
                        stream.flush()
                        os.fsync(stream.fileno())
                    if record["mode"] is not None:
                        os.chmod(restore, record["mode"])
                    os.replace(restore, target)
            except (OSError, ValueError) as rollback_error:
                rollback_errors.append(rel + ": rollback failed (" + type(rollback_error).__name__ + ")")
        detail = "; rollback incomplete: " + ", ".join(rollback_errors) if rollback_errors else "; changed files restored"
        raise RuntimeError(f"sandbox rebuild failed ({type(original).__name__}: {original}){detail}; snapshot={snapshot}") from original

    return {"status": "rebuilt", "rebuilt": bool(changed),
            "summary": f"rebuilt {changed} sandbox working source file(s) from {source}; index untouched",
            "source": source, "stable_head": stable_head, "sandbox": str(sandbox),
            "changed": changed,
            "added": added_paths[:_RESULT_PATH_LIMIT], "added_count": len(added_paths),
            "updated": updated_paths[:_RESULT_PATH_LIMIT], "updated_count": len(updated_paths),
            "removed": removed_paths[:_RESULT_PATH_LIMIT], "removed_count": len(removed_paths),
            "paths_truncated": any(len(items) > _RESULT_PATH_LIMIT for items in (added_paths, updated_paths, removed_paths)),
            "preserved_untracked_collisions": sorted(preserved_collisions[:_RESULT_PATH_LIMIT]),
            "snapshot": str(snapshot), "index_unchanged": True}


def _name_paths(raw: bytes) -> tuple[str, ...]:
    return tuple(item.decode("utf-8", "strict") for item in raw.split(b"\x00") if item)


def _lane_source_status(root: Path, *, limit: int, cancelled: Callable[[], bool]) -> dict:
    _cancelled(cancelled)
    # Name-only diff; external diff and textconv are explicitly disabled. No file
    # contents are requested or returned, regardless of local diff configuration.
    tracked = _name_paths(_git(root, "diff", "--name-only", "--no-renames", "--no-ext-diff", "--no-textconv", "-z", "HEAD", "--"))
    tracked = tuple(sorted({p for p in tracked if _is_source(p)}))
    _cancelled(cancelled)
    untracked = _name_paths(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    untracked = tuple(sorted({p for p in untracked if _is_source(p)}))
    return {
        "source_diff_count": len(tracked),
        "source_paths": list(tracked[:limit]),
        "source_untracked_count": len(untracked),
        "source_untracked_paths": list(untracked[:limit]),
        "paths_truncated": len(tracked) > limit or len(untracked) > limit,
    }


def inspect_sandbox_lanes(stable_root: Path, *, limit: int, cancelled: Callable[[], bool]) -> dict:
    """Read bounded lane divergence and source-only working status without mutation."""
    if not isinstance(stable_root, Path) or not stable_root.is_absolute():
        raise ValueError("stable_root must be an absolute canonical Path")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 through 100")
    if not callable(cancelled):
        raise ValueError("cancelled must be callable")
    stable = _canonical_no_links(stable_root, "stable root")
    if stable != stable_root:
        raise ValueError("stable root must be canonical")
    stable_top = _git(stable, "rev-parse", "--show-toplevel").decode("utf-8", "strict").strip()
    if os.path.normcase(os.path.normpath(stable_top)) != os.path.normcase(os.path.normpath(str(stable))):
        raise ValueError("stable_root must be the Git worktree root")
    sandbox = _registered_sandbox(stable)
    _cancelled(cancelled)
    stable_sha = _git(stable, "rev-parse", "HEAD").decode("ascii", "strict").strip()
    sandbox_sha = _git(sandbox, "rev-parse", "HEAD").decode("ascii", "strict").strip()
    counts = _git(stable, "rev-list", "--left-right", "--count", f"{stable_sha}...{sandbox_sha}").decode("ascii", "strict").split()
    if len(counts) != 2 or any(not count.isdecimal() for count in counts):
        raise ValueError("Git returned invalid bounded lane divergence counts")
    _cancelled(cancelled)
    stable_status = _lane_source_status(stable, limit=limit, cancelled=cancelled)
    sandbox_status = _lane_source_status(sandbox, limit=limit, cancelled=cancelled)
    return {
        "status": "inspected",
        "stable_sha": stable_sha,
        "sandbox_sha": sandbox_sha,
        "stable_only_commits": int(counts[0]),
        "sandbox_only_commits": int(counts[1]),
        "stable_source_diff_count": stable_status["source_diff_count"],
        "stable_source_paths": stable_status["source_paths"],
        "stable_source_untracked_count": stable_status["source_untracked_count"],
        "stable_source_untracked_paths": stable_status["source_untracked_paths"],
        "stable_paths_truncated": stable_status["paths_truncated"],
        "sandbox_source_diff_count": sandbox_status["source_diff_count"],
        "sandbox_source_paths": sandbox_status["source_paths"],
        "sandbox_source_untracked_count": sandbox_status["source_untracked_count"],
        "sandbox_source_untracked_paths": sandbox_status["source_untracked_paths"],
        "sandbox_paths_truncated": sandbox_status["paths_truncated"],
        "read_only": True,
    }
