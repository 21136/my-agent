"""Fail-closed promotion of a pinned worker commit into a checked-out stable repo."""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import hashlib
from contextlib import ExitStack
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import uuid
from typing import Callable

from self_evolution_auto_runner import DockerVerifier
from self_evolution_sandbox_rebuild import _git_executable
from self_evolution_protection import guard_model_paths


@dataclass(frozen=True, slots=True)
class PromotionResult:
    status: str
    detail: str
    commit: str | None = None


class _Blocked(RuntimeError):
    pass


class _Drift(RuntimeError):
    pass


class _Cancelled(RuntimeError):
    pass


class _GitOperationError(RuntimeError):
    """Sanitized, typed failure from one bounded Git operation."""

    def __init__(self, operation: str, failure_type: str, *, exit_code: int | None = None):
        self.operation = operation
        self.failure_type = failure_type
        self.exit_code = exit_code
        suffix = f" exit {exit_code}" if exit_code is not None else ""
        super().__init__(f"Git operation {operation} failed ({failure_type}{suffix})")


def _run_windows_git_bounded(command: list[str], *, executable: Path, cwd: Path,
                             env: dict[str, str], timeout: float,
                             input_bytes: bytes | None) -> subprocess.CompletedProcess[bytes]:
    """Run Windows Git with an absolute executable and file-backed bounded stdio."""
    with ExitStack() as stack:
        stdout_file = stack.enter_context(tempfile.TemporaryFile(mode="w+b"))
        stderr_file = stack.enter_context(tempfile.TemporaryFile(mode="w+b"))
        stdin = subprocess.DEVNULL
        if input_bytes is not None:
            stdin_file = stack.enter_context(tempfile.TemporaryFile(mode="w+b"))
            stdin_file.write(input_bytes)
            stdin_file.seek(0)
            stdin = stdin_file
        result = subprocess.run(
            command, executable=str(executable), cwd=cwd, env=env, stdin=stdin,
            stdout=stdout_file, stderr=stderr_file, timeout=timeout, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read(128 * 1024 * 1024 + 1)
        stderr = stderr_file.read(128 * 1024 * 1024 + 1)
        if len(stdout) > 128 * 1024 * 1024 or len(stderr) > 128 * 1024 * 1024:
            raise ValueError("Git output exceeded the bounded capture limit")
        return subprocess.CompletedProcess(command, result.returncode, stdout, stderr)


class StablePromoter:
    """Project only a one-parent, policy-scoped worker delta onto stable HEAD."""

    _MAX_ATTEMPTS = 3
    _MAX_FILE_BYTES = 1 * 1024 * 1024
    _MAX_ARCHIVE_BYTES = 8 * 1024 * 1024

    def __init__(self, stable_root: Path, policy, *, resolve=None):
        if resolve is not None and not callable(resolve):
            raise TypeError("resolve must be callable or None")
        self.stable_root = Path(stable_root)
        self.policy = policy
        self.resolve = resolve

    def promote(self, repo, commit: str, *, cancelled: Callable[[], bool]) -> PromotionResult:
        try:
            root = self._root()
            delta = self._worker_delta(repo, commit)
            guard_model_paths(delta.keys(), operation="promote experiment candidate")
            if not delta:
                return PromotionResult("no_change", "worker commit contains no scoped changes")
            verifier = DockerVerifier(
                self.policy.test_image, self.policy.tests,
                timeout=self.policy.test_timeout_sec,
                allowed_paths=self.policy.verification_files,
            )
            verifier.preflight()
            _, expected_branch, _ = self._stable_state(root)
            for attempt in range(self._MAX_ATTEMPTS):
                self._check_cancelled(cancelled)
                head, branch, git_dir = self._stable_state(root)
                if branch != expected_branch:
                    return PromotionResult("blocked", "stable checkout switched branches; no promotion attempted")
                if any(git_dir.glob("stable-promote-recovery-*/journal.json")):
                    return PromotionResult("blocked", "an earlier stable promotion has unresolved recovery material")
                projected = self._project(root, head, delta)
                if not projected:
                    return PromotionResult("no_change", "worker delta is already present on stable")
                snapshot = self._snapshot(root, git_dir, head, branch, tuple(sorted(projected)))
                dirty = self._working_projection(root, head, projected, snapshot["working"])
                baseline_archive = self._verification_archive(root, head, {})
                archive = self._verification_archive(root, head, projected)
                try:
                    baseline = verifier.run(baseline_archive, cancelled=cancelled)
                except Exception as exc:
                    return PromotionResult("failed", f"stable baseline verification failed: {self._safe_detail(exc)}")
                self._check_cancelled(cancelled)
                if not getattr(baseline, "passed", False):
                    return PromotionResult("failed", "latest stable baseline did not pass: " + self._safe_detail(getattr(baseline, "summary", "verification failed")))
                try:
                    verification = verifier.run(archive, cancelled=cancelled)
                except Exception as exc:
                    return PromotionResult("failed", f"candidate verification failed: {self._safe_detail(exc)}")
                self._check_cancelled(cancelled)
                if not getattr(verification, "passed", False):
                    return PromotionResult("failed", self._safe_detail(getattr(verification, "summary", "candidate verification failed")))
                try:
                    stable_commit = self._commit_if_current(
                        root, git_dir, head, branch, projected, dirty, snapshot, cancelled
                    )
                    return PromotionResult("promoted", "verified scoped delta promoted", stable_commit)
                except _Drift:
                    if attempt + 1 < self._MAX_ATTEMPTS:
                        continue
                    return PromotionResult("blocked", "stable repository kept changing during verification")
            return PromotionResult("blocked", "stable drift retry limit reached")
        except _Cancelled:
            return PromotionResult("blocked", "promotion cancelled")
        except _Blocked as exc:
            return PromotionResult("blocked", self._safe_detail(exc))
        except Exception as exc:
            return PromotionResult("failed", self._safe_detail(exc))

    @staticmethod
    def _safe_detail(value) -> str:
        text = str(value).replace("\x00", " ").strip()
        return text[:500] or "operation failed"

    @staticmethod
    def _check_cancelled(cancelled: Callable[[], bool]) -> None:
        if not callable(cancelled) or cancelled():
            raise _Cancelled()

    def _root(self) -> Path:
        try:
            root = self.stable_root.resolve(strict=True)
            if not root.is_dir() or root != self.stable_root.absolute():
                raise _Blocked("stable root must be an existing canonical directory")
        except OSError as exc:
            raise _Blocked("stable root cannot be inspected") from exc
        return root

    def _run_git_operation(self, root: Path, args: tuple[str, ...], *, env: dict[str, str],
                           timeout: float, input_bytes: bytes | None = None,
                           operation: str | None = None) -> subprocess.CompletedProcess[bytes]:
        label = operation or (args[0] if args and re.fullmatch(r"[A-Za-z0-9-]{1,40}", args[0]) else "unknown")
        if not re.fullmatch(r"[A-Za-z0-]{1,40}", label):
            label = "unknown"
        try:
            executable = _git_executable()
            command = ["git", "-C", str(root), "--no-pager", "--no-replace-objects",
                       "-c", f"safe.directory={root.as_posix()}",
                       "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
                       "-c", "commit.gpgSign=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                       "-C", str(root), *args]
            if os.name == "nt":
                result = _run_windows_git_bounded(command, executable=executable, cwd=root,
                                                  env=env, timeout=timeout, input_bytes=input_bytes)
            elif input_bytes is None:
                result = subprocess.run(command, executable=str(executable), cwd=root, env=env,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=timeout, check=False)
            else:
                result = subprocess.run(command, executable=str(executable), cwd=root, env=env,
                                        input=input_bytes, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise _GitOperationError(label, "timeout") from None
        except (OSError, subprocess.SubprocessError):
            raise _GitOperationError(label, "launch") from None
        except ValueError:
            raise _GitOperationError(label, "output_limit") from None
        if len(result.stdout) > 128 * 1024 * 1024 or len(result.stderr) > 128 * 1024 * 1024:
            raise _GitOperationError(label, "output_limit")
        return result

    def _git(self, root: Path, *args: str, env: dict[str, str] | None = None,
             check: bool = True, input_bytes: bytes | None = None) -> bytes:
        operation = args[0] if args and re.fullmatch(r"[A-Za-z0-9-]{1,40}", args[0]) else "unknown"
        safe_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        safe_env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                         "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
                         "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1"})
        if env:
            safe_env.update(env)
        result = self._run_git_operation(root, args, env=safe_env, timeout=30,
                                         input_bytes=input_bytes, operation=operation)
        if result.returncode:
            if check:
                raise _GitOperationError(operation, "exit", exit_code=int(result.returncode))
            return b""
        return result.stdout

    def _stable_state(self, root: Path) -> tuple[str, str, Path]:
        if self._git(root, "rev-parse", "--is-bare-repository").strip() != b"false":
            raise _Blocked("stable target must be a non-bare checked-out repository")
        top = Path(os.fsdecode(self._git(root, "rev-parse", "--show-toplevel").strip())).resolve(strict=True)
        if top != root:
            raise _Blocked("stable root is not the repository top-level")
        branch = os.fsdecode(self._git(root, "symbolic-ref", "-q", "HEAD").strip())
        if not branch.startswith("refs/heads/") or branch == "refs/heads/" or branch.startswith("refs/heads/experiment/"):
            raise _Blocked("stable HEAD must be checked out on a local branch")
        head = os.fsdecode(self._git(root, "rev-parse", "--verify", "HEAD^{commit}").strip())
        git_dir = Path(os.fsdecode(self._git(root, "rev-parse", "--absolute-git-dir").strip())).resolve(strict=True)
        return head, branch, git_dir

    @staticmethod
    def _policy_paths(policy, field: str) -> tuple[str, ...]:
        paths = getattr(policy, field, None)
        if not isinstance(paths, tuple) or not paths:
            raise _Blocked(f"policy {field} must be a non-empty tuple")
        checked = []
        seen = set()
        for path in paths:
            if (not isinstance(path, str) or not path.startswith("agent-core/")
                    or "\\" in path or "\x00" in path or path.startswith("/")
                    or any(part in ("", ".", "..") for part in path.split("/"))
                    or not path.endswith(".py")):
                raise _Blocked(f"policy contains an unsafe path: {path!r}")
            key = path.casefold()
            if key in seen:
                raise _Blocked("policy contains duplicate or case-alias paths")
            seen.add(key)
            checked.append(path)
        return tuple(checked)

    def _worker_delta(self, repo, commit: str) -> dict[str, tuple[bytes, bytes, str]]:
        editable = set(self._policy_paths(self.policy, "editable_files"))
        expected = 40 if getattr(repo, "_object_format", "sha1") == "sha1" else 64
        if not isinstance(commit, str) or not re.fullmatch(rf"[0-9a-fA-F]{{{expected}}}", commit):
            raise _Blocked("worker commit must be a full object ID")
        commit = repo._resolve_commit(commit)
        parents = repo._run("rev-list", "--parents", "-n", "1", commit).strip().split()
        if len(parents) != 2:
            raise _Blocked("worker commit must have exactly one parent")
        parent = repo._resolve_commit(parents[1])
        before = repo._tree_entries(parent)
        after = repo._tree_entries(commit)
        changed = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
        if not changed:
            return {}
        if not changed <= editable:
            raise _Blocked("worker commit changes paths outside policy.editable_files")
        delta = {}
        for path in sorted(changed):
            old_entry, new_entry = before.get(path), after.get(path)
            if not old_entry or not new_entry or old_entry[0] not in {"100644", "100755"} or new_entry[0] not in {"100644", "100755"}:
                raise _Blocked("worker delta may modify existing regular files only")
            if old_entry[0] != new_entry[0]:
                raise _Blocked("worker delta may not change file modes")
            base, candidate = repo._blob(old_entry[1]), repo._blob(new_entry[1])
            if len(base) > self._MAX_FILE_BYTES or len(candidate) > self._MAX_FILE_BYTES:
                raise _Blocked("worker delta exceeds the per-file size bound")
            try:
                base.decode("utf-8", "strict")
                candidate.decode("utf-8", "strict")
            except UnicodeDecodeError as exc:
                raise _Blocked("worker delta must be UTF-8 text") from exc
            delta[path] = (base, candidate, new_entry[0])
        return delta

    def _tree_entry(self, root: Path, commit: str, path: str) -> tuple[str, str]:
        output = self._git(root, "ls-tree", "-z", commit, "--", path)
        records = output.split(b"\x00")
        if len(records) < 2 or not records[0]:
            raise _Blocked(f"stable commit does not track required regular file {path}")
        try:
            meta, found = records[0].split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split(" ")
            found_path = found.decode("utf-8", "strict")
        except (ValueError, UnicodeDecodeError) as exc:
            raise _Blocked("stable tree contains malformed path metadata") from exc
        if found_path != path or kind != "blob" or mode not in {"100644", "100755"}:
            raise _Blocked(f"stable path is not a regular file: {path}")
        return mode, oid

    def _committed_blob(self, root: Path, commit: str, path: str) -> tuple[str, bytes]:
        mode, oid = self._tree_entry(root, commit, path)
        data = self._git(root, "cat-file", "blob", oid)
        if len(data) > self._MAX_FILE_BYTES:
            raise _Blocked(f"stable file exceeds the size bound: {path}")
        try:
            data.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise _Blocked(f"stable file is not UTF-8 text: {path}") from exc
        return mode, data

    _MAX_MIXED_EOL_ALIGNMENT_CELLS = 2_000_000

    @staticmethod
    def _restore_mixed_line_endings(target: bytes, source: bytes, merged: bytes) -> bytes:
        target_lines = target.splitlines(keepends=True)
        source_lines = source.splitlines(keepends=True)
        merged_lines = merged.splitlines(keepends=True)
        normalized_target = [line.replace(b"\r\n", b"\n") for line in target_lines]
        normalized_source = [line.replace(b"\r\n", b"\n") for line in source_lines]
        if (len(normalized_target) * len(merged_lines)
                + len(normalized_source) * len(merged_lines) > StablePromoter._MAX_MIXED_EOL_ALIGNMENT_CELLS):
            raise _Blocked("mixed-line-ending merge exceeds the bounded line-alignment limit")

        def ending(line: bytes) -> bytes:
            if line.endswith(b"\r\n"):
                return b"\r\n"
            if line.endswith(b"\n"):
                return b"\n"
            return b""

        paired_target: dict[int, int] = {}
        unchanged_target: dict[int, bytes] = {}
        target_matcher = difflib.SequenceMatcher(None, normalized_target, merged_lines)
        for tag, target_start, target_end, merged_start, merged_end in target_matcher.get_opcodes():
            if tag == "equal":
                for target_index, merged_index in zip(range(target_start, target_end), range(merged_start, merged_end)):
                    paired_target[merged_index] = target_index
                    unchanged_target[merged_index] = target_lines[target_index]
            elif tag == "replace":
                for offset in range(min(target_end - target_start, merged_end - merged_start)):
                    paired_target[merged_start + offset] = target_start + offset

        source_ending: dict[int, bytes] = {}
        source_matcher = difflib.SequenceMatcher(None, normalized_source, merged_lines)
        for source_start, merged_start, length in source_matcher.get_matching_blocks():
            for offset in range(length):
                source_ending[merged_start + offset] = ending(source_lines[source_start + offset])

        preserved = []
        for merged_index, line in enumerate(merged_lines):
            if merged_index in unchanged_target:
                preserved.append(unchanged_target[merged_index])
                continue
            if merged_index in paired_target:
                line_ending = ending(target_lines[paired_target[merged_index]])
            elif merged_index in source_ending:
                line_ending = source_ending[merged_index]
            elif paired_target:
                nearest = min(paired_target, key=lambda index: (abs(index - merged_index), index))
                line_ending = ending(target_lines[paired_target[nearest]])
            elif target_lines:
                line_ending = ending(target_lines[min(merged_index, len(target_lines) - 1)])
            else:
                line_ending = b"\n"
            if line.endswith(b"\n"):
                preserved.append(line[:-1] + line_ending)
            else:
                preserved.append(line)
        return b"".join(preserved)

    def _merge(self, root: Path, path: str, base: bytes, ours: bytes, theirs: bytes, *, allow_resolve: bool = False) -> bytes:
        if ours == base:
            return theirs
        if theirs == base or ours == theirs:
            return ours
        crlf = b"\r\n" in ours and ours.replace(b"\r\n", b"").find(b"\n") < 0
        normalized = tuple(data.replace(b"\r\n", b"\n") for data in (ours, base, theirs))
        with tempfile.TemporaryDirectory(prefix="stable-promote-merge-") as scratch:
            names = ("ours", "base", "theirs")
            for name, data in zip(names, normalized):
                Path(scratch, name).write_bytes(data)
            result = self._run_git_operation(
                root, ("merge-file", "--diff3", "--marker-size=16", "-p",
                       "-L", "SYNC_TARGET", "-L", "SYNC_BASE", "-L", "SYNC_SOURCE",
                       *(str(Path(scratch, name)) for name in names)),
                env=self._git_env({}), timeout=15, operation="merge-file")
            if not 0 <= result.returncode <= 127:
                raise _Blocked(f"three-way merge failed for {path}")
            if result.returncode:
                if not allow_resolve or self.resolve is None:
                    raise _Blocked(f"irreconcilable same-file changes in {path}")
                try:
                    resolved = self.resolve(path, result.stdout)
                except Exception as exc:
                    raise _Blocked(f"conflict resolver failed for {path}: {self._safe_detail(exc)}") from exc
                if resolved is None:
                    raise _Blocked(f"conflict resolver declined {path}")
                if not isinstance(resolved, bytes):
                    raise _Blocked("conflict resolver must return bytes or None")
                if len(resolved) > self._MAX_FILE_BYTES:
                    raise _Blocked(f"resolved file exceeds size bound: {path}")
                try:
                    resolved.decode("utf-8", "strict")
                except UnicodeDecodeError as exc:
                    raise _Blocked(f"resolved file is not UTF-8 text: {path}") from exc
                return resolved
            has_crlf = b"\r\n" in ours
            has_lf = b"\n" in ours.replace(b"\r\n", b"")
            if has_crlf and has_lf:
                return self._restore_mixed_line_endings(ours, theirs, result.stdout)
            return result.stdout.replace(b"\n", b"\r\n") if crlf else result.stdout

    def _project(self, root: Path, head: str, delta: dict[str, tuple[bytes, bytes, str]]) -> dict[str, tuple[str, bytes]]:
        projected = {}
        for path, (base, worker, mode) in delta.items():
            stable_mode, stable = self._committed_blob(root, head, path)
            if stable_mode != mode:
                raise _Blocked(f"stable file mode drift conflicts with worker change: {path}")
            combined = self._merge(root, path, base, stable, worker, allow_resolve=True)
            if combined != stable:
                projected[path] = (stable_mode, combined)
        return projected

    def _working_projection(self, root: Path, head: str, projected: dict[str, tuple[str, bytes]],
                            working_snapshot: dict[str, bytes], *, allow_missing: tuple[str, ...] = ()) -> dict[str, bytes]:
        staged = set(os.fsdecode(x) for x in self._git(root, "diff", "--cached", "--name-only", "--no-renames", "-z").split(b"\x00") if x)
        if staged.intersection(projected):
            raise _Blocked("same-path staged stable changes cannot be promoted")
        result = {}
        allow_missing_set = set(allow_missing)
        for path, (_mode, committed) in projected.items():
            target = root.joinpath(*PurePosixPath(path).parts)
            if path in allow_missing_set:
                if path in staged:
                    raise _Blocked("same-path staged stable changes cannot be promoted")
                try:
                    target.lstat()
                except FileNotFoundError:
                    result[path] = committed
                    continue
                raise _Blocked(f"new preview target appeared in the working tree: {path}")
            try:
                info = target.lstat()
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    raise _Blocked(f"affected working path is not a regular file: {path}")
                working = working_snapshot[path]
            except FileNotFoundError as exc:
                raise _Blocked(f"affected working file is missing: {path}") from exc
            if len(working) > self._MAX_FILE_BYTES:
                raise _Blocked(f"affected working file exceeds the size bound: {path}")
            base = self._committed_blob(root, head, path)[1]
            result[path] = self._merge(root, path, base, working, committed)
        return result

    def _verification_archive(self, root: Path, head: str, projected: dict[str, tuple[str, bytes]]) -> bytes:
        allowed = self._policy_paths(self.policy, "verification_files")
        contents = {}
        total = 0
        for path in allowed:
            content = projected[path][1] if path in projected else self._committed_blob(root, head, path)[1]
            total += len(content)
            if total > self._MAX_ARCHIVE_BYTES:
                raise _Blocked("verification input exceeds archive size bound")
            contents[path] = content
        import io
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for path, content in contents.items():
                info = tarfile.TarInfo(path)
                info.size = len(content)
                info.mode = 0o644
                info.mtime = 0
                archive.addfile(info, io.BytesIO(content))
        return stream.getvalue()

    def _snapshot(self, root: Path, git_dir: Path, head: str, branch: str, paths: tuple[str, ...],
                  *, allow_missing: tuple[str, ...] = ()):
        index = Path(os.fsdecode(self._git(root, "rev-parse", "--git-path", "index").strip()))
        if not index.is_absolute():
            index = root / index
        index = index.resolve(strict=True)
        if git_dir not in index.parents:
            raise _Blocked("Git index path is outside its administrative directory")
        index_bytes = index.read_bytes()
        allow_missing_set = set(allow_missing)
        if not allow_missing_set.issubset(paths):
            raise _Blocked("missing-path scope must be included in the transaction snapshot")
        working = {}
        working_identity = {}
        working_exists = {}
        directory_state = {}
        missing_directories = set()
        for path in paths:
            target = root.joinpath(*PurePosixPath(path).parts)
            if path in allow_missing_set:
                cursor = root
                parts = PurePosixPath(path).parts
                for index_part, part in enumerate(parts[:-1], start=1):
                    cursor = cursor / part
                    relative_dir = "/".join(parts[:index_part])
                    try:
                        directory_info = cursor.lstat()
                    except FileNotFoundError:
                        directory_state[relative_dir] = None
                        missing_directories.add(relative_dir)
                        continue
                    if (relative_dir in missing_directories or stat.S_ISLNK(directory_info.st_mode)
                            or getattr(directory_info, "st_file_attributes", 0) & 0x400
                            or not stat.S_ISDIR(directory_info.st_mode)):
                        raise _Drift("affected parent directory changed type")
                    directory_state[relative_dir] = self._directory_identity(cursor)
                try:
                    target.lstat()
                except FileNotFoundError:
                    working[path] = b""
                    working_identity[path] = None
                    working_exists[path] = False
                    continue
                raise _Drift("new preview target already exists in the working tree")
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise _Drift("affected working file changed type")
            working[path] = target.read_bytes()
            working_identity[path] = self._identity(target)
            working_exists[path] = True
        return {"head": head, "branch": branch, "index_path": index, "index": index_bytes,
                "index_hash": hashlib.sha256(index_bytes).digest(), "working": working,
                "working_identity": working_identity, "working_exists": working_exists,
                "directory_state": directory_state,
                "missing_directories": tuple(sorted(missing_directories, key=lambda item: (item.count("/"), item)))}

    @staticmethod
    def _directory_identity(path: Path):
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or not stat.S_ISDIR(info.st_mode)):
            raise _Drift("transaction directory changed type")
        return (info.st_dev, info.st_ino)

    @staticmethod
    def _identity(path: Path):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise _Drift("transaction path changed type")
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)

    @staticmethod
    def _file_matches(path: Path, content: bytes, identity) -> bool:
        try:
            if identity is None:
                path.lstat()
                return False
            return StablePromoter._identity(path) == identity and path.read_bytes() == content
        except FileNotFoundError:
            return identity is None
        except (OSError, _Drift):
            return False

    @staticmethod
    def _write_fsynced(path: Path, content: bytes) -> None:
        with path.open("wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

    def _persist_journal(self, journal_dir: Path, manifest: dict) -> None:
        import json
        temp = journal_dir / "journal.json.tmp"
        data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self._write_fsynced(temp, data)
        os.replace(temp, journal_dir / "journal.json")
        try:
            fd = os.open(journal_dir, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass

    def _commit_if_current(self, root: Path, git_dir: Path, head: str, branch: str,
                           projected: dict[str, tuple[str, bytes]], dirty: dict[str, bytes], snapshot,
                           cancelled: Callable[[], bool]) -> str:
        paths = tuple(sorted(projected))
        self._check_cancelled(cancelled)
        if self._stable_state(root)[:2] != (head, branch):
            raise _Drift("stable HEAD changed during verification")
        if snapshot["index_hash"] != hashlib.sha256(snapshot["index_path"].read_bytes()).digest():
            raise _Drift("stable index changed during verification")
        for path, content in snapshot["working"].items():
            target = root.joinpath(*PurePosixPath(path).parts)
            if not self._file_matches(target, content, snapshot["working_identity"][path]):
                raise _Drift("affected stable working file changed during verification")
        self._assert_directory_snapshot(root, snapshot)

        scratch_dir = Path(tempfile.mkdtemp(prefix="stable-promote-", dir=git_dir))
        index_file = scratch_dir / "index"
        lock = Path(str(snapshot["index_path"]) + ".lock")
        recovery_ref = "refs/codex/stable-promote-recovery/" + uuid.uuid4().hex
        journal_dir = git_dir / ("stable-promote-recovery-" + uuid.uuid4().hex)
        ref_updated = False
        recovery_created = False
        lock_fd = None
        lock_identity = None
        journal_ready = False
        index_installed = False
        commit: str | None = None
        index_bytes: bytes | None = None
        manifest = {"version": 1, "phase": "preparing", "head_before": head,
                    "branch": branch, "stable_commit": None, "recovery_ref": recovery_ref,
                    "index_path": str(snapshot["index_path"]),
                    "index_before_sha256": hashlib.sha256(snapshot["index"]).hexdigest(),
                    "index_after_sha256": None, "index_installed_identity": None,
                    "working": []}
        if snapshot.get("missing_directories"):
            manifest["directories"] = [
                {"path": path, "attempted": False, "created_identity": None, "removed": False}
                for path in snapshot["missing_directories"]]
        try:
            env = {"GIT_INDEX_FILE": str(index_file), "GIT_AUTHOR_NAME": "My Agent Stable Promoter",
                   "GIT_AUTHOR_EMAIL": "my-agent-stable-promoter@localhost",
                   "GIT_COMMITTER_NAME": "My Agent Stable Promoter",
                   "GIT_COMMITTER_EMAIL": "my-agent-stable-promoter@localhost"}
            self._git(root, "read-tree", head, env=env)
            for path, (mode, content) in projected.items():
                oid = os.fsdecode(self._git(root, "hash-object", "-w", "--stdin", env=self._git_env(env),
                                            input_bytes=content).strip())
                update_args = ["update-index"]
                if not snapshot.get("working_exists", {}).get(path, True):
                    update_args.append("--add")
                self._git(root, *update_args, "--cacheinfo", f"{mode},{oid},{path}", env=env)
            tree = os.fsdecode(self._git(root, "write-tree", env=env).strip())
            commit = os.fsdecode(self._git(root, "commit-tree", tree, "-p", head, "-m", "Promote verified experimental worker delta", env=env).strip())
            parents = self._git(root, "rev-list", "--parents", "-n", "1", commit).decode().strip().split()
            if len(parents) != 2 or parents[1] != head:
                raise RuntimeError("generated stable commit has an unexpected parent")
            changed = set(os.fsdecode(x) for x in self._git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", head, commit).split(b"\x00") if x)
            if changed != set(paths):
                raise RuntimeError("generated stable commit failed scoped diff audit")
            for path, (expected_mode, expected_content) in projected.items():
                actual_mode, actual_content = self._committed_blob(root, commit, path)
                if actual_mode != expected_mode or actual_content != expected_content:
                    raise RuntimeError("generated stable commit failed content audit")

            final_index = scratch_dir / "final-index"
            shutil.copyfile(snapshot["index_path"], final_index)
            final_env = {"GIT_INDEX_FILE": str(final_index)}
            for path in paths:
                new_mode, oid = self._tree_entry(root, commit, path)
                update_args = ["update-index"]
                if not snapshot.get("working_exists", {}).get(path, True):
                    update_args.append("--add")
                self._git(root, *update_args, "--cacheinfo", f"{new_mode},{oid},{path}", env=final_env)
            index_bytes = final_index.read_bytes()
            manifest["stable_commit"] = commit
            manifest["index_after_sha256"] = hashlib.sha256(index_bytes).hexdigest()

            # Durable original bytes and planned post-state exist before the first stable write.
            journal_dir.mkdir()
            self._write_fsynced(journal_dir / "index.before", snapshot["index"])
            self._write_fsynced(journal_dir / "index.after", index_bytes)
            for number, path in enumerate(paths):
                before_path = journal_dir / f"working-{number}.before"
                after_path = journal_dir / f"working-{number}.after"
                self._write_fsynced(before_path, snapshot["working"][path])
                self._write_fsynced(after_path, dirty[path])
                working_entry = {
                    "path": path, "backup": before_path.name, "postimage": after_path.name,
                    "before_sha256": hashlib.sha256(snapshot["working"][path]).hexdigest(),
                    "after_sha256": hashlib.sha256(dirty[path]).hexdigest(),
                    "before_identity": (list(snapshot["working_identity"][path])
                                        if snapshot["working_identity"][path] is not None else None),
                    "installed_identity": None, "attempted": False, "restored": False,
                }
                if not snapshot.get("working_exists", {}).get(path, True):
                    working_entry["before_exists"] = False
                manifest["working"].append(working_entry)
            self._persist_journal(journal_dir, manifest)
            journal_ready = True

            lock_fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(lock_fd, "wb") as stream:
                lock_fd = None
                stream.write(index_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            lock_identity = (self._identity(lock), hashlib.sha256(lock.read_bytes()).digest())

            current_head, current_branch, _ = self._stable_state(root)
            if current_head != head or current_branch != branch or snapshot["index_path"].read_bytes() != snapshot["index"]:
                raise _Drift("stable HEAD or index changed at write boundary")
            for path, content in snapshot["working"].items():
                target = root.joinpath(*PurePosixPath(path).parts)
                if not self._file_matches(target, content, snapshot["working_identity"][path]):
                    raise _Drift("affected stable working file changed at write boundary")
            self._check_cancelled(cancelled)
            self._assert_directory_snapshot(root, snapshot)
            self._create_missing_directories(root, snapshot, manifest, journal_dir)

            self._git(root, "update-ref", recovery_ref, head)
            recovery_created = True
            self._git(root, "update-ref", branch, commit, head)
            ref_updated = True
            manifest["phase"] = "head_cas_complete"
            self._persist_journal(journal_dir, manifest)

            def require_transaction_head():
                if (self._stable_state(root)[:2] != (commit, branch)
                        or snapshot["index_path"].read_bytes() != snapshot["index"]):
                    raise RuntimeError("stable HEAD or index changed after ref exchange")

            for number, path in enumerate(paths):
                target = root.joinpath(*PurePosixPath(path).parts)
                item = manifest["working"][number]
                if not snapshot.get("working_exists", {}).get(path, True):
                    require_transaction_head()
                    self._assert_directory_snapshot(root, snapshot, manifest.get("directories", []))
                    if not self._file_matches(target, b"", None):
                        raise _Drift(f"new preview target appeared before installation: {path}")
                    item["attempted"] = True
                    item["installed_identity"] = None
                    manifest["phase"] = f"installing_new_working_{number}"
                    self._persist_journal(journal_dir, manifest)
                    fd = None
                    try:
                        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
                    except FileExistsError as exc:
                        item["attempted"] = False
                        manifest["phase"] = f"new_target_race_{number}"
                        self._persist_journal(journal_dir, manifest)
                        raise _Drift(f"new preview target appeared at write boundary: {path}") from exc
                    try:
                        with os.fdopen(fd, "wb") as stream:
                            fd = None
                            stream.write(dirty[path])
                            stream.flush()
                            os.fsync(stream.fileno())
                    finally:
                        if fd is not None:
                            os.close(fd)
                    installed = self._identity(target)
                    if not self._file_matches(target, dirty[path], installed):
                        raise RuntimeError(f"new file changed during promotion write: {path}")
                    item["installed_identity"] = list(installed)
                    self._persist_journal(journal_dir, manifest)
                    continue
                temp = target.with_name(target.name + ".stable-promote-" + uuid.uuid4().hex)
                with temp.open("xb") as stream:
                    stream.write(dirty[path])
                    stream.flush()
                    os.fsync(stream.fileno())
                planned_identity = self._identity(temp)
                require_transaction_head()
                # A concurrent writer after HEAD CAS must not be silently overwritten.
                if not self._file_matches(target, snapshot["working"][path], snapshot["working_identity"][path]):
                    temp.unlink(missing_ok=True)
                    raise RuntimeError(f"affected file changed after HEAD update: {path}")
                item["attempted"] = True
                item["installed_identity"] = list(planned_identity)
                manifest["phase"] = f"installing_working_{number}"
                self._persist_journal(journal_dir, manifest)
                try:
                    os.replace(temp, target)
                finally:
                    temp.unlink(missing_ok=True)
                # On exFAT, rename can move the directory entry and change its
                # file ID. Pin the identity at the installed path for rollback.
                installed = self._identity(target)
                if ((installed[0], *installed[2:]) != (planned_identity[0], *planned_identity[2:])
                        or not self._file_matches(target, dirty[path], installed)):
                    raise RuntimeError(f"affected file changed during promotion write: {path}")
                item["installed_identity"] = list(installed)
                item["restored"] = False
                self._persist_journal(journal_dir, manifest)

            require_transaction_head()
            # Revalidate the owned lock itself before the atomic index exchange.
            if not self._file_matches(lock, index_bytes, lock_identity[0]) or hashlib.sha256(lock.read_bytes()).digest() != lock_identity[1]:
                raise RuntimeError("owned index lock changed before exchange")
            manifest["index_exchange_attempted"] = True
            manifest["index_installed_identity"] = list(lock_identity[0])
            manifest["phase"] = "exchanging_index"
            self._persist_journal(journal_dir, manifest)
            os.replace(lock, snapshot["index_path"])
            index_installed = True
            manifest["index_installed_identity"] = list(self._identity(snapshot["index_path"]))
            manifest["phase"] = "index_installed"
            self._persist_journal(journal_dir, manifest)
            self._git(root, "update-ref", "-d", recovery_ref, head)
            recovery_created = False
            ref_updated = False
            manifest["phase"] = "complete"
            self._persist_journal(journal_dir, manifest)
            shutil.rmtree(journal_dir)
            return commit
        except Exception as exc:
            if lock_fd is not None:
                os.close(lock_fd)
            uncertain = False
            rollback_notes = []
            try:
                current_ref = os.fsdecode(self._git(root, "rev-parse", "--verify", branch, check=False).strip())
                if ref_updated and commit is not None and current_ref == commit:
                    self._git(root, "update-ref", branch, head, commit)
                    ref_updated = False
                    manifest["phase"] = "head_rolled_back"
                    self._persist_journal(journal_dir, manifest)
                elif ref_updated and current_ref != head:
                    uncertain = True
                    rollback_notes.append("stable ref moved again; HEAD rollback skipped")
            except Exception:
                uncertain = True
                rollback_notes.append("stable ref could not be safely rolled back")

            # Undo only our own postimages, proven by both content and filesystem identity.
            attempted_items = {item["path"]: item for item in manifest["working"] if item["attempted"]}
            for path, item in attempted_items.items():
                target = root.joinpath(*PurePosixPath(path).parts)
                postimage = (journal_dir / item["postimage"]).read_bytes() if journal_ready else b""
                planned_identity = tuple(item["installed_identity"]) if item["installed_identity"] else None
                if planned_identity is None or not self._file_matches(target, postimage, planned_identity):
                    uncertain = True
                    rollback_notes.append(f"{path} changed after promotion write; preserved concurrent content")
                    continue
                try:
                    if item.get("before_exists", True) is False:
                        if not self._file_matches(target, postimage, planned_identity):
                            uncertain = True
                            rollback_notes.append(f"{path} changed during new-file rollback; preserved concurrent content")
                            continue
                        target.unlink()
                        if target.exists():
                            uncertain = True
                            rollback_notes.append(f"could not remove promoted new file {path}")
                            continue
                        item["restored"] = True
                        self._persist_journal(journal_dir, manifest)
                        continue
                    restore = target.with_name(target.name + ".stable-promote-restore-" + uuid.uuid4().hex)
                    self._write_fsynced(restore, (journal_dir / item["backup"]).read_bytes())
                    restore_identity = self._identity(restore)
                    if not self._file_matches(target, postimage, planned_identity):
                        restore.unlink(missing_ok=True)
                        uncertain = True
                        rollback_notes.append(f"{path} changed during rollback; preserved concurrent content")
                        continue
                    os.replace(restore, target)
                    item["restored"] = True
                    self._persist_journal(journal_dir, manifest)
                except Exception:
                    uncertain = True
                    rollback_notes.append(f"could not restore {path}")

            # Restore the index only when our exchange actually installed the prepared postimage.
            current_index = snapshot["index_path"]
            exchange_applied = index_installed or (
                index_bytes is not None and manifest.get("index_exchange_attempted", False)
                and self._file_matches(current_index, index_bytes, lock_identity[0] if lock_identity else None)
            )
            if exchange_applied:
                expected_after = (journal_dir / "index.after").read_bytes() if journal_ready else b""
                expected_identity = tuple(manifest["index_installed_identity"]) if manifest["index_installed_identity"] else None
                if expected_identity is None or not self._file_matches(current_index, expected_after, expected_identity):
                    uncertain = True
                    rollback_notes.append("index changed after promotion; preserved concurrent index")
                else:
                    rollback_lock_fd = None
                    rollback_lock_identity = None
                    try:
                        rollback_lock_fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                        with os.fdopen(rollback_lock_fd, "wb") as stream:
                            rollback_lock_fd = None
                            stream.write(snapshot["index"])
                            stream.flush()
                            os.fsync(stream.fileno())
                        rollback_lock_identity = self._identity(lock)
                        if not self._file_matches(current_index, expected_after, expected_identity):
                            uncertain = True
                            rollback_notes.append("index changed during rollback; preserved concurrent index")
                        else:
                            os.replace(lock, current_index)
                    except Exception:
                        uncertain = True
                        rollback_notes.append("could not safely restore original index")
                    finally:
                        if rollback_lock_fd is not None:
                            os.close(rollback_lock_fd)
                        if rollback_lock_identity is not None:
                            self._unlink_owned_lock(lock, rollback_lock_identity, hashlib.sha256(snapshot["index"]).digest())

            if not uncertain:
                for directory in reversed(manifest.get("directories", [])):
                    if not directory.get("attempted"):
                        continue
                    identity = directory.get("created_identity")
                    target_dir = root.joinpath(*PurePosixPath(directory["path"]).parts)
                    try:
                        if identity is None or self._directory_identity(target_dir) != tuple(identity):
                            uncertain = True
                            rollback_notes.append(f"created directory identity changed: {directory['path']}")
                            break
                        if next(target_dir.iterdir(), None) is not None:
                            directory["preserved"] = True
                            rollback_notes.append(f"preserved non-empty promotion parent directory: {directory['path']}")
                            self._persist_journal(journal_dir, manifest)
                            continue
                        target_dir.rmdir()
                        directory["removed"] = True
                        self._persist_journal(journal_dir, manifest)
                    except Exception:
                        uncertain = True
                        rollback_notes.append(f"could not safely remove created directory {directory['path']}")
                        break

            if recovery_created:
                if uncertain:
                    rollback_notes.append(f"recovery ref retained: {recovery_ref}")
                else:
                    try:
                        self._git(root, "update-ref", "-d", recovery_ref, head)
                        recovery_created = False
                    except Exception:
                        uncertain = True
                        rollback_notes.append(f"recovery ref retained: {recovery_ref}")
            if journal_ready:
                manifest["phase"] = "rollback_uncertain" if uncertain else "rolled_back"
                manifest["rollback_notes"] = rollback_notes
                try:
                    self._persist_journal(journal_dir, manifest)
                except Exception:
                    uncertain = True
                if not uncertain:
                    shutil.rmtree(journal_dir, ignore_errors=True)
            detail = self._safe_detail(exc)
            if uncertain and journal_ready:
                detail += f"; durable recovery journal retained at {journal_dir}"
                if rollback_notes:
                    detail += "; " + "; ".join(rollback_notes)
            if not uncertain and isinstance(exc, (_Drift, _Cancelled)):
                raise
            raise RuntimeError(detail) from exc
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            if lock_identity is not None:
                self._unlink_owned_lock(lock, lock_identity[0], lock_identity[1])
            shutil.rmtree(scratch_dir, ignore_errors=True)

    def _assert_directory_snapshot(self, root: Path, snapshot, created_directories=()) -> None:
        created = {item["path"]: tuple(item["created_identity"])
                   for item in created_directories
                   if item.get("attempted") and item.get("created_identity") is not None}
        for relative, expected in snapshot.get("directory_state", {}).items():
            target = root.joinpath(*PurePosixPath(relative).parts)
            if relative in created:
                try:
                    actual = self._directory_identity(target)
                except (OSError, _Drift):
                    raise _Drift("promotion-created parent directory changed")
                if actual != created[relative]:
                    raise _Drift("promotion-created parent directory identity changed")
                continue
            if expected is None:
                try:
                    target.lstat()
                except FileNotFoundError:
                    continue
                raise _Drift("missing parent directory appeared during promotion")
            try:
                actual = self._directory_identity(target)
            except (OSError, _Drift):
                raise _Drift("stable parent directory changed during promotion")
            if actual != expected:
                raise _Drift("stable parent directory identity changed during promotion")

    def _create_missing_directories(self, root: Path, snapshot, manifest: dict, journal_dir: Path) -> None:
        directories = manifest.get("directories", [])
        for item in directories:
            self._assert_directory_snapshot(root, snapshot, directories)
            target = root.joinpath(*PurePosixPath(item["path"]).parts)
            item["attempted"] = True
            manifest["phase"] = "creating_parent_directory"
            self._persist_journal(journal_dir, manifest)
            try:
                target.mkdir()
            except FileExistsError as exc:
                item["attempted"] = False
                manifest["phase"] = "parent_directory_race"
                self._persist_journal(journal_dir, manifest)
                raise _Drift("preview parent directory appeared during promotion") from exc
            item["created_identity"] = list(self._directory_identity(target))
            self._persist_journal(journal_dir, manifest)
        self._assert_directory_snapshot(root, snapshot, directories)

    def _unlink_owned_lock(self, lock: Path, identity, digest: bytes) -> None:
        try:
            if self._identity(lock) == identity and hashlib.sha256(lock.read_bytes()).digest() == digest:
                lock.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def _git_env(self, extra: dict[str, str]) -> dict[str, str]:
        result = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        result.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                       "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"})
        result.update(extra)
        return result
