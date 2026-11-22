"""Apply one host-authenticated, already-promoted preview receipt to sandbox.

Receipt authentication and preview verification are caller responsibilities. This
module independently binds the supplied delta to one exact stable commit and
its actual single parent before touching the registered sandbox worktree.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import uuid

import self_evolution_selected_sync_git as _sync_git

_MAX_FILES = 40
_MAX_TOTAL_BYTES = 4 * 1024 * 1024
_REV = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_FORBIDDEN_PARTS = {".git", "data", "workspace", "profile", "node_modules", "__pycache__", "secrets", "credentials"}


class _Refused(Exception):
    pass


def _cancelled(cancelled: Callable[[], bool]) -> bool:
    try:
        return bool(cancelled())
    except Exception as exc:
        raise _Refused("cancellation state could not be checked") from exc


def _result(status: str, detail: str, paths=(), **extra) -> dict:
    return {"status": status, "detail": detail, "changed_paths": tuple(paths), **extra}


def _guard_path(raw: object) -> str:
    if type(raw) is not str:
        raise _Refused("receipt path must be text")
    try:
        rel = _sync_git._safe_rel(raw)
    except Exception as exc:
        raise _Refused("receipt contains an unsafe path") from exc
    parts = rel.split("/")
    if (len(rel) > 175 or parts[0] not in {"agent-core", "desktop", "docs", "tools"}
            or any(p.casefold() in _FORBIDDEN_PARTS or p.endswith(".") for p in parts)
            or any(re.search(r"secret|credential|(?:^|[_.-])token(?:s?[_.-]|$)", p, re.I) for p in parts)):
        raise _Refused(f"receipt path is outside the permitted source allowlist: {rel}")
    if "/tests/" in rel and not (
        (rel.startswith("agent-core/tests/test_") and rel.endswith(".py"))
        or (rel.startswith("desktop/tests/") and rel.endswith((".mjs", ".ts")))
    ):
        raise _Refused(f"receipt test path is outside the fixed test allowlist: {rel}")
    return rel


def _canonical_no_links(root: Path) -> Path:
    root = Path(root)
    if not root.is_absolute():
        raise _Refused("repository roots must be absolute paths")
    for part in (root, *root.parents):
        try:
            info = part.lstat()
        except OSError as exc:
            raise _Refused("repository root path is unavailable") from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise _Refused("repository roots may not traverse links or reparse points")
    try:
        return _sync_git._canonical_root(root)
    except Exception as exc:
        raise _Refused("repository root is not a Git worktree") from exc


def _git_text(root: Path, *args: str) -> str:
    try:
        return _sync_git._text(_sync_git._git(root, *args))
    except Exception as exc:
        raise _Refused("Git state could not be verified") from exc


def _file_identity(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or getattr(info, "st_nlink", 1) > 1:
        raise _Refused("affected sandbox path is not a regular unlinked file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode)


def _same_file(root: Path, rel: str, path: Path, content: bytes | None, identity) -> bool:
    try:
        current = _file_identity(path)
        return current == identity and _sync_git._read_working(root, rel) == content
    except (OSError, _Refused, _sync_git.SyncError):
        return False


def _merge(base: bytes | None, current: bytes | None, promoted: bytes | None) -> bytes | None | object:
    if current == promoted:
        return current
    if current == base:
        return promoted
    if promoted == base:
        return current
    if base is None or current is None or promoted is None:
        return _CONFLICT
    merged = _sync_git._merge_bytes(current, base, promoted)
    if merged is None:
        return _CONFLICT
    output, has_conflicts = merged
    return _CONFLICT if has_conflicts else output


_CONFLICT = object()


def _stable_head_guard(root: Path, expected: str) -> None:
    if _git_text(root, "rev-parse", "HEAD") != expected:
        raise _Refused("stable HEAD changed during synchronization")


def sync_promoted_preview(
    stable_root: Path,
    sandbox: Path,
    stable_commit: str,
    changes: dict[str, tuple[bytes | None, bytes | None]],
    *,
    cancelled: Callable[[], bool],
) -> dict:
    """Synchronize only a commit-bound, host-authenticated promotion receipt.

    Status is one of ``applied``, ``no_change``, ``conflict``, ``cancelled`` or
    ``refused``. The caller must authenticate the receipt and establish that its
    preview passed verification; this function never infers that from a commit.
    It never stages or commits. Only changed paths supplied by the receipt are
    considered, and every mapped path must exactly match that commit's parent diff.
    """
    try:
        if not callable(cancelled):
            raise _Refused("cancellation callback is required")
        if type(stable_commit) is not str or not _REV.fullmatch(stable_commit):
            raise _Refused("stable_commit must be a full Git object id")
        stable = _canonical_no_links(Path(stable_root))
        target = _canonical_no_links(Path(sandbox))
        expected_target = (stable / ".worktrees" / "sandbox").resolve(strict=True)
        if target != expected_target:
            raise _Refused("sandbox must be the registered .worktrees/sandbox checkout")
        if _git_text(target, "symbolic-ref", "--quiet", "HEAD") != "refs/heads/experiment/sandbox":
            raise _Refused("sandbox is not on experiment/sandbox")
        worktrees = _sync_git._git(stable, "worktree", "list", "--porcelain").decode("utf-8", "strict").splitlines()
        registered = {Path(line[9:]).resolve() for line in worktrees if line.startswith("worktree ")}
        if target not in registered:
            raise _Refused("sandbox is not registered as a Git worktree")
        if not isinstance(changes, dict) or not changes or len(changes) > _MAX_FILES:
            raise _Refused("receipt change mapping is empty or exceeds its path limit")

        stable_head = _git_text(stable, "rev-parse", "HEAD")
        commit = _git_text(stable, "rev-parse", "--verify", f"{stable_commit}^{{commit}}")
        if commit != stable_commit:
            raise _Refused("stable_commit does not resolve to its exact full object id")
        parents = _git_text(stable, "rev-list", "--parents", "-n", "1", commit).split()
        if len(parents) != 2:
            raise _Refused("promoted stable commit must have exactly one actual parent")
        parent = parents[1]
        reach = _sync_git._run(_sync_git._git_command(stable, "merge-base", "--is-ancestor", commit, stable_head), operation="merge-base")
        if reach.returncode != 0:
            raise _Refused("promoted commit is not reachable from the captured stable HEAD")

        target_head = _git_text(target, "rev-parse", "HEAD")
        common = _sync_git._run(_sync_git._git_command(target, "merge-base", parent, target_head), operation="merge-base")
        if common.returncode != 0 or not _REV.fullmatch(_sync_git._text(common.stdout)):
            raise _Refused("promoted commit and sandbox must have shared history")
        raw_names = _sync_git._git(stable, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", parent, commit)
        committed_paths = {p.decode("utf-8", "strict") for p in raw_names.split(b"\0") if p}
        normalized = {_guard_path(path): value for path, value in changes.items()}
        if len(normalized) != len(changes) or not set(normalized).intersection(committed_paths):
            raise _Refused("no allowlisted receipt path intersects the promoted commit delta")

        plans: dict[str, tuple[bytes | None, bytes | None, bytes | None, bytes | None, int | None]] = {}
        total = 0
        for rel, pair in normalized.items():
            if (type(pair) is not tuple or len(pair) != 2
                    or any(value is not None and type(value) is not bytes for value in pair)):
                raise _Refused(f"receipt delta has invalid byte values: {rel}")
            preview_before, preview_after = pair
            base_data, base_mode = _sync_git._tree_blob(stable, parent, rel)
            promoted_data, promoted_mode = _sync_git._tree_blob(stable, commit, rel)
            # The preview's before/after images may both contain unrelated
            # sandbox dirt. Reproject its owned delta, then sync the verified
            # actual stable parent→commit bytes, not those preview images.
            if _merge(preview_before, base_data, preview_after) != promoted_data:
                raise _Refused(f"receipt delta does not match the actual commit parent/tree: {rel}")
            if rel not in committed_paths:
                continue  # already on stable when this receipt was promoted
            if promoted_mode is None and promoted_data is not None or promoted_mode is not None and promoted_data is None:
                raise _Refused(f"unsupported promoted file type: {rel}")
            if base_mode not in (None, 0o100644, 0o100755) or promoted_mode not in (None, 0o100644, 0o100755):
                raise _Refused(f"unsupported file mode: {rel}")
            working = _sync_git._read_working(target, rel)
            target_path = _sync_git._safe_path(target, rel, allow_missing=True)
            identity = _file_identity(target_path)
            # Projection above proves this exact preview image's owned delta
            # is the promoted commit delta. Preserve it byte-for-byte when it
            # is already present; merge-file normalizes mixed line endings.
            merged = working if working == preview_after else _merge(base_data, working, promoted_data)
            if merged is _CONFLICT:
                return _result("conflict", f"overlapping or non-text change needs operator resolution: {rel}", (rel,))
            mode = promoted_mode if identity is None else identity[-1]
            plans[rel] = (working, merged, base_data, promoted_data, mode)
            total += sum(len(x) for x in (working, base_data, promoted_data, merged) if isinstance(x, bytes))
            if total > _MAX_TOTAL_BYTES:
                raise _Refused("receipt and merge exceed the aggregate size limit")

        updates = {p: item for p, item in plans.items() if item[0] != item[1]}
        if not updates:
            return _result("no_change", "sandbox already contains the promoted preview result", ())
        if _cancelled(cancelled):
            return _result("cancelled", "synchronization cancelled before writes", ())

        lock, token = _sync_git._acquire_lock(stable)
        journal = target / f".preview-sync-journal-{uuid.uuid4().hex}"
        staged: dict[str, Path] = {}
        before_identity: dict[str, tuple | None] = {}
        applied: list[str] = []
        post_identity: dict[str, tuple | None] = {}
        recovery_required = False
        manifest = {"version": 1, "stable_commit": commit, "stable_head": stable_head,
                    "sandbox_head": target_head, "files": {}}
        try:
            journal.mkdir()
            for index, (rel, (before, after, _, _, mode)) in enumerate(updates.items()):
                path = _sync_git._safe_path(target, rel, allow_missing=True)
                parent = path.parent
                missing_parents = []
                while parent != target and not parent.exists():
                    missing_parents.append(parent)
                    parent = parent.parent
                before_identity[rel] = _file_identity(path)
                backup = journal / f"{index}.before"
                if before is not None:
                    with backup.open("xb") as stream:
                        stream.write(before)
                        stream.flush()
                        os.fsync(stream.fileno())
                item = {"before": None if before is None else backup.name,
                        "after_sha256": None if after is None else hashlib.sha256(after).hexdigest(),
                        "mode": mode,
                        "created_parents": [str(p.relative_to(target)) for p in reversed(missing_parents)]}
                manifest["files"][rel] = item
                if after is not None:
                    temp = journal / f"{index}.after"
                    with temp.open("xb") as stream:
                        stream.write(after)
                        stream.flush()
                        os.fsync(stream.fileno())
                    if mode is not None:
                        temp.chmod(mode)
                    staged[rel] = temp
            manifest_path = journal / "recovery.json"
            manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
            with manifest_path.open("r+b") as stream:
                stream.flush()
                os.fsync(stream.fileno())

            _stable_head_guard(stable, stable_head)
            if _git_text(target, "rev-parse", "HEAD") != target_head:
                raise _Refused("sandbox HEAD changed before writes")
            for rel, (before, after, _, _, _) in updates.items():
                if _cancelled(cancelled):
                    raise _Refused("synchronization cancelled before writes")
                path = _sync_git._safe_path(target, rel, allow_missing=True)
                if not _same_file(target, rel, path, before, before_identity[rel]):
                    raise _Refused(f"sandbox file changed before write: {rel}")
                _stable_head_guard(stable, stable_head)
                applied.append(rel)
                if after is None:
                    if before is not None:
                        try:
                            path.unlink()
                        except Exception:
                            if not path.exists():
                                post_identity[rel] = None
                            else:
                                applied.pop()
                            raise
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.replace(staged[rel], path)
                    except Exception:
                        # A filesystem operation may complete and still report an
                        # error; register that exact postimage for safe rollback.
                        if _sync_git._read_working(target, rel) == after:
                            post_identity[rel] = _file_identity(path)
                        else:
                            applied.pop()
                        raise
                post_identity[rel] = _file_identity(path)
                actual = _sync_git._read_working(target, rel)
                if actual != after:
                    raise RuntimeError(f"post-write verification failed: {rel}")
            _stable_head_guard(stable, stable_head)
            if _git_text(target, "rev-parse", "HEAD") != target_head:
                raise _Refused("sandbox HEAD changed during writes")
            return _result("applied", "promoted preview changes applied without staging or commit", tuple(updates))
        except Exception as exc:
            notes = []
            for rel in reversed(applied):
                before, after, _, _, mode = updates[rel]
                path = _sync_git._safe_path(target, rel, allow_missing=True)
                try:
                    actual = _sync_git._read_working(target, rel)
                    identity = _file_identity(path)
                    expected_identity = post_identity.get(rel)
                    if actual != after or (expected_identity is not None and identity != expected_identity):
                        recovery_required = True
                        notes.append(f"preserved concurrent change at {rel}")
                        continue
                    if before is None:
                        if path.exists():
                            path.unlink()
                    else:
                        restore = path.with_name(path.name + ".preview-sync-restore-" + uuid.uuid4().hex)
                        with restore.open("xb") as stream:
                            stream.write(before)
                            stream.flush()
                            os.fsync(stream.fileno())
                        if mode is not None:
                            restore.chmod(mode)
                        if _sync_git._read_working(target, rel) != after:
                            restore.unlink(missing_ok=True)
                            recovery_required = True
                            notes.append(f"concurrent change prevented rollback at {rel}")
                            continue
                        os.replace(restore, path)
                except Exception:
                    recovery_required = True
                    notes.append(f"could not safely restore {rel}")
            if recovery_required:
                return _result("refused", f"transaction stopped; recovery journal retained at {journal}: {exc}; " + "; ".join(notes), tuple(applied))
            return _result("cancelled" if "cancelled" in str(exc) else "refused", str(exc), ())
        finally:
            for temp in staged.values():
                temp.unlink(missing_ok=True)
            if not recovery_required:
                for item in manifest.get("files", {}).values():
                    for rel_dir in reversed(item.get("created_parents", [])):
                        try:
                            (target / rel_dir).rmdir()
                        except OSError:
                            pass
                shutil.rmtree(journal, ignore_errors=True)
            try:
                if lock.read_bytes() == token:
                    lock.unlink()
            except OSError:
                pass
    except _Refused as exc:
        return _result("refused", str(exc))
    except Exception as exc:
        return _result("refused", f"synchronization preflight failed closed: {type(exc).__name__}")
