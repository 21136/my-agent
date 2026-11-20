from __future__ import annotations

from dataclasses import dataclass
import hashlib
from contextlib import ExitStack, contextmanager
import json
from queue import Empty, Queue
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import threading
import unicodedata
import uuid
from typing import Any, Callable

from self_evolution_sandbox_rebuild import _canonical_no_links, _git_executable, _registered_sandbox

_MAX_PATHS = 50
_MAX_PATCH_BYTES = 1_000_000
_MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_GIT_OUTPUT_BYTES = 128 * 1024 * 1024
_HUNK_RE = re.compile(rb"(?m)^@@ .*? @@[^\n]*\n")
_LOCK = threading.Lock()


@dataclass(frozen=True)
class _FileDiff:
    header: bytes
    hunks: dict[str, bytes]
    digest: str
    state: str


@dataclass(frozen=True)
class _Plan:
    head: str
    index_digest: str
    file_digests: dict[str, str | None]
    files: dict[str, _FileDiff]


@dataclass(frozen=True)
class _WorktreeBinding:
    stable: str
    sandbox: str
    common: str
    gitdir: str
    branch: str
    stable_stat: tuple[int, int]
    sandbox_stat: tuple[int, int]
    git_file_stat: tuple[int, int]
    git_file_digest: str


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextmanager
def _operation_lock(path: Path):
    """Advisory cross-process lock; the OS releases it after process death."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"0")
            os.fsync(fd)
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("another scoped commit/recovery is active") from exc
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("another scoped commit/recovery is active") from exc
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
        except OSError:
            pass
        os.close(fd)


def _write_journal(path: Path, record: dict[str, Any]) -> None:
    temp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LITERAL_PATHSPECS": "1"})
    return env



def _check_ignore_env() -> dict[str, str]:
    """Use the user's Git ignore config, but discard all inherited GIT_* overrides."""
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("GIT_")}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1"})
    return env

def _run_windows_bounded(command: list[str], *, input_bytes: bytes | None,
                         env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Run Windows Git without pipes that descendants can keep open.

    subprocess.run's timeout cleanup may call communicate() again after killing
    the immediate process. With file-backed stdio there are no pipe-reader
    threads to join, so inherited handles cannot make that cleanup unbounded.
    """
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
            command, stdin=stdin, stdout=stdout_file, stderr=stderr_file,
            check=False, env=env, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read(_MAX_GIT_OUTPUT_BYTES + 1)
        stderr = stderr_file.read(_MAX_GIT_OUTPUT_BYTES + 1)
        if len(stdout) > _MAX_GIT_OUTPUT_BYTES or len(stderr) > _MAX_GIT_OUTPUT_BYTES:
            raise ValueError("Git output exceeded the 128 MiB scoped-command bound")
        return subprocess.CompletedProcess(command, result.returncode, stdout, stderr)


def _git_command(root: Path, *args: str, hooks: Path | None = None,
                 literal_pathspecs: bool = True) -> list[str]:
    """Build a scoped Git command with only this host-validated repo marked safe."""
    command = [str(_git_executable()), "--no-pager"]
    if literal_pathspecs:
        command.append("--literal-pathspecs")
    command.extend(["-c", f"safe.directory={root.as_posix()}", "-C", str(root),
                    "-c", "core.fsmonitor=false"])
    if hooks is not None:
        command.extend(["-c", f"core.hooksPath={hooks}"])
    command.extend(args)
    return command


def _run(root: Path, args: tuple[str, ...], *, input_bytes: bytes | None = None,
         index: Path | None = None, hooks: Path | None = None, timeout: float = 12.0,
         allowed: tuple[int, ...] = (0,)) -> bytes:
    env = _env()
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    command = _git_command(root, "-c", "core.attributesFile=/dev/null",
                           "-c", "commit.gpgSign=false", *args, hooks=hooks)
    try:
        if os.name == "nt":
            result = _run_windows_bounded(command, input_bytes=input_bytes, env=env, timeout=timeout)
        else:
            result = subprocess.run(command, input=input_bytes, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, check=False, env=env, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"git outcome unknown: {args[0]}") from exc
    if result.returncode not in allowed:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[:500] or f"git failed: {args[0]}")
    return result.stdout


def _path_parts(path: Any) -> tuple[str, ...]:
    if type(path) is not str or not path or len(path) > 500 or "\\" in path or "\x00" in path:
        raise ValueError("path must be a repo-relative slash path")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ValueError("absolute paths are forbidden")
    parts = tuple(path.split("/"))
    if any(part in {"", ".", "..", ".git", ".worktrees"} for part in parts):
        raise ValueError("path traverses outside sandbox source files or Git metadata")
    if any(part.endswith((".", " ")) or ":" in part or any(unicodedata.category(ch).startswith("C") for ch in part) for part in parts):
        raise ValueError("path contains an unsafe filesystem component")
    if parts[-1].split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError("reserved device path")
    return parts


def _file_snapshot(sandbox: Path, parts: tuple[str, ...]) -> tuple[Path, bytes | None]:
    target = sandbox.joinpath(*parts)
    parent = target.parent
    canonical_parent = _canonical_no_links(parent, "selected file parent")
    if canonical_parent != parent or not canonical_parent.is_relative_to(sandbox):
        raise ValueError("selected file parent is not canonical inside sandbox")
    try:
        info = target.lstat()
    except FileNotFoundError:
        return target, None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise ValueError("symbolic links and reparse points cannot be committed")
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE_BYTES:
        raise ValueError("only regular files up to 2 MiB are supported")
    if _canonical_no_links(target, "selected file") != target:
        raise ValueError("selected file is not canonical")
    raw = target.read_bytes()
    if len(raw) > _MAX_FILE_BYTES:
        raise ValueError("selected file exceeds 2 MiB")
    return target, raw


def _parse_patch(patch: bytes, *, path: str, state: str) -> _FileDiff:
    if not patch or len(patch) > _MAX_PATCH_BYTES:
        raise ValueError("diff is empty or exceeds the preview bound")
    if b"GIT binary patch" in patch or b"Binary files " in patch:
        raise ValueError("binary diffs are not supported")
    lines = patch.splitlines(keepends=True)
    if any(line.startswith((b"old mode ", b"new mode ", b"rename from ", b"rename to ", b"copy from ", b"copy to ")) for line in lines):
        raise ValueError("mode changes, renames and copies are not supported")
    starts = [m.start() for m in _HUNK_RE.finditer(patch)]
    if not starts:
        raise ValueError("diff has no separable text hunks")
    header = patch[:starts[0]]
    hunks: dict[str, bytes] = {}
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(patch)
        body = patch[start:end]
        hunks[_sha(body)] = body
    return _FileDiff(header, hunks, _sha(patch), state)


def _patch_for(path: str, state: str, raw: bytes | None, sandbox: Path) -> bytes:
    if state == "untracked":
        if raw is None:
            raise ValueError("new file disappeared")
        try:
            raw.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise ValueError("new file is not UTF-8 text") from exc
        patch = _run(sandbox, ("diff", "--no-index", "--no-ext-diff", "--no-textconv", "--no-color",
                               "--unified=0", "--", "/dev/null", path), allowed=(0, 1))
        # Git labels the null input from the process cwd; normalize only its patch header.
        patch = patch.replace(b"diff --git a/null b/", b"diff --git a/" + path.encode() + b" b/", 1)
        patch = patch.replace(b"+++ b/" + path.encode(), b"+++ b/" + path.encode(), 1)
        return patch
    patch = _run(sandbox, ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--unified=0", "--", path))
    return patch


def _index_info(sandbox: Path) -> tuple[Path, bytes, str]:
    output = _run(sandbox, ("rev-parse", "--path-format=absolute", "--git-path", "index")).decode("utf-8", "strict").strip()
    path = Path(output)
    if not path.is_absolute():
        path = (sandbox / path).resolve()
    data = path.read_bytes()
    if len(data) > 64 * 1024 * 1024:
        raise ValueError("index exceeds recovery bound")
    return path, data, _sha(data)


def _head(sandbox: Path) -> str:
    if _run(sandbox, ("symbolic-ref", "-q", "HEAD")).decode().strip() != "refs/heads/experiment/sandbox":
        raise ValueError("registered sandbox is not checked out on experiment/sandbox")
    return _run(sandbox, ("rev-parse", "--verify", "HEAD^{commit}")).decode().strip()


def _tree_from_index_copy(sandbox: Path, index_path: Path, index_bytes: bytes) -> str:
    """Run write-tree on a sibling index copy so split-index sidecars still resolve."""
    fd, name = tempfile.mkstemp(prefix=".scoped-index-probe-", dir=index_path.parent)
    probe = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(index_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        return _run(sandbox, ("write-tree",), index=probe).decode().strip()
    finally:
        probe.unlink(missing_ok=True)
        Path(str(probe) + ".lock").unlink(missing_ok=True)


def _link_index_lock(staged: Path, index_lock: Path) -> None:
    """Install a prepared index as index.lock without replacing another lock.

    On Windows, os.rename maps to a same-volume rename that fails when the
    destination exists; unlike hard links this works on exFAT. On POSIX use
    link/unlink because rename would replace an existing index.lock.
    """
    if staged.parent.resolve() != index_lock.parent.resolve():
        raise ValueError("prepared index and index.lock must share a directory")
    if os.name == "nt":
        os.rename(staged, index_lock)
        return
    os.link(staged, index_lock)
    staged.unlink()



def _safe_rmtree_created_temp(path: str | Path, expected_parent: Path, prefix: str) -> bool:
    """Remove only a verified direct child temp directory; preserve uncertainty."""
    try:
        if type(prefix) is not str or not prefix:
            return False
        expected = Path(os.path.abspath(os.fspath(expected_parent)))
        canonical_parent = _canonical_no_links(expected, "recorded temporary parent")
        if os.path.normcase(str(canonical_parent)) != os.path.normcase(str(expected)):
            return False
        candidate = Path(os.path.abspath(os.fspath(path)))
        if candidate.parent != expected or not candidate.name.startswith(prefix):
            return False
        canonical_candidate = _canonical_no_links(candidate, "created temporary directory")
        if (canonical_candidate == canonical_parent
                or canonical_candidate.parent != canonical_parent
                or not canonical_candidate.is_relative_to(canonical_parent)):
            return False
        info = canonical_candidate.lstat()
        reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if not stat.S_ISDIR(info.st_mode) or reparse:
            return False
        shutil.rmtree(canonical_candidate)
        return True
    except Exception:
        # Cleanup is best-effort but never broadens scope when identity/path
        # checks, reparse inspection, or removal itself are uncertain.
        return False

def _write_durable(path: Path, data: bytes) -> tuple[int, int, int]:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
    finally:
        os.close(fd)
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size


def _owned_index(path: Path, record: dict[str, Any]) -> bool:
    if not path.exists():
        return False
    info = path.stat()
    identity = record.get("index_lock_identity")
    data = path.read_bytes()
    # exFAT does not provide a stable file id across rename on this host.
    return (len(data) == record.get("staged_index_size")
            and _sha(data) == record.get("new_index_sha256"))


def _install_index(index_lock: Path, index_path: Path) -> None:
    """Atomically replace the index from a sibling Git index.lock."""
    os.replace(index_lock, index_path)


def _guard_marker(token: str) -> bytes:
    return ("scoped-sandbox-index-lock-v2\n" + token + "\n").encode("ascii")


def _acquire_index_guard(index_lock: Path, marker_path: Path, token: str) -> None:
    """Claim Git's index.lock namespace without replacing any existing lock."""
    marker = _guard_marker(token)
    if index_lock.exists():
        if index_lock.read_bytes() != marker:
            raise RuntimeError("index.lock exists and does not match the transaction guard")
        return
    if marker_path.exists():
        if marker_path.read_bytes() != marker:
            raise RuntimeError("journal guard staging file is not the transaction marker")
    else:
        _write_durable(marker_path, marker)
    _link_index_lock(marker_path, index_lock)
    if index_lock.read_bytes() != marker:
        raise RuntimeError("index guard marker mismatch after no-replace install")


def _release_index_guard(index_lock: Path, token: str) -> None:
    marker = _guard_marker(token)
    if not index_lock.exists() or index_lock.read_bytes() != marker:
        raise RuntimeError("index.lock ownership cannot be proven; refusing to remove it")
    index_lock.unlink()


class _PreparedRefUpdate:
    """Keep Git's ref transaction prepared while the index is installed."""

    def __init__(self, root: Path, ref: str, old: str, new: str, timeout: float = 12.0):
        self.root, self.ref, self.old, self.new = root, ref, old, new
        self.timeout = timeout
        env = _env()
        self._hook_temp_parent = _canonical_no_links(Path(tempfile.gettempdir()), "system temp parent")
        self._hook_temp_prefix = "scoped-ref-hooks-"
        self._hook_temp = Path(tempfile.mkdtemp(prefix=self._hook_temp_prefix, dir=self._hook_temp_parent))
        self._empty_hooks = self._hook_temp / "empty"
        self._empty_hooks.mkdir()
        command = _git_command(root, "update-ref", "--stdin", hooks=self._empty_hooks,
                               literal_pathspecs=False)
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env=env,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.lines: Queue[str | None] = Queue()
        self.stderr_data: list[bytes] = []
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self.reader.start()
        self.err_reader.start()
        self.prepared = False
        self.closed = False
        try:
            # Git 2.51 supports prepare without an explicit start command;
            # avoid relying on the less portable start response in this protocol.
            self._send(f"update {ref} {new} {old}\nprepare\n")
            self._expect("prepare: ok")
            self.prepared = True
        except Exception:
            self._terminate()
            raise

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for raw in iter(self.process.stdout.readline, b""):
                self.lines.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        finally:
            self.lines.put(None)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        self.stderr_data.append(self.process.stderr.read())

    def _send(self, text: str) -> None:
        if self.process.stdin is None or self.process.poll() is not None:
            raise RuntimeError("Git ref transaction exited before acknowledgement")
        self.process.stdin.write(text.encode("ascii"))
        self.process.stdin.flush()

    def _expect(self, expected: str) -> None:
        try:
            line = self.lines.get(timeout=self.timeout)
        except Empty as exc:
            self._terminate()
            raise TimeoutError("Git ref transaction acknowledgement timed out; outcome unknown") from exc
        if line != expected:
            detail = b"".join(self.stderr_data).decode("utf-8", "replace")[-500:]
            raise RuntimeError(f"Git ref transaction expected {expected!r}, received {line!r}: {detail}")

    def _terminate(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        self.closed = True
        _safe_rmtree_created_temp(self._hook_temp, self._hook_temp_parent, self._hook_temp_prefix)

    def commit(self) -> None:
        self._send("commit\n")
        self._expect("commit: ok")
        if self.process.stdin:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            self._terminate()
            raise TimeoutError("Git ref commit response was observed but process exit timed out") from exc
        self.closed = True
        _safe_rmtree_created_temp(self._hook_temp, self._hook_temp_parent, self._hook_temp_prefix)

    def abort(self) -> None:
        if self.closed:
            return
        if self.process.poll() is not None:
            self.closed = True
            _safe_rmtree_created_temp(self._hook_temp, self._hook_temp_parent, self._hook_temp_prefix)
            return
        try:
            self._send("abort\n")
            # Git prints abort: ok for a completed protocol transaction.
            self._expect("abort: ok")
        except Exception:
            self._terminate()
            return
        if self.process.stdin:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            self._terminate()
        self.closed = True
        _safe_rmtree_created_temp(self._hook_temp, self._hook_temp_parent, self._hook_temp_prefix)

    def __enter__(self) -> "_PreparedRefUpdate":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.closed:
            self.abort()


class ScopedSandboxCommit:
    """Diff-bound partial commits with a durable index/ref recovery journal."""

    def __init__(self, stable_root: Path):
        self.stable = _canonical_no_links(stable_root, "stable root")
        self.sandbox = _registered_sandbox(self.stable)
        self._binding = self._current_binding()
        self._plans: dict[str, _Plan] = {}

    @staticmethod
    def _stat_identity(path: Path) -> tuple[int, int]:
        info = path.stat()
        return info.st_dev, info.st_ino

    def _current_binding(self) -> _WorktreeBinding:
        stable = _canonical_no_links(self.stable, "stable root")
        sandbox = _canonical_no_links(self.sandbox, "registered sandbox")
        registered = _registered_sandbox(stable)
        if sandbox != self.sandbox or registered != self.sandbox:
            raise ValueError("worktree binding changed or registered sandbox path was replaced")
        common = _canonical_no_links(Path(_run(sandbox, ("rev-parse", "--path-format=absolute", "--git-common-dir")).decode().strip()), "Git common dir")
        gitdir = _canonical_no_links(Path(_run(sandbox, ("rev-parse", "--absolute-git-dir")).decode().strip()), "worktree gitdir")
        branch = _run(sandbox, ("symbolic-ref", "-q", "HEAD")).decode().strip()
        dotgit = sandbox / ".git"
        dotgit_info = dotgit.lstat()
        if stat.S_ISLNK(dotgit_info.st_mode) or not stat.S_ISREG(dotgit_info.st_mode):
            raise ValueError("worktree .git binding is not a regular file")
        return _WorktreeBinding(
            str(stable), str(sandbox), str(common), str(gitdir), branch,
            self._stat_identity(stable), self._stat_identity(sandbox),
            (dotgit_info.st_dev, dotgit_info.st_ino), _sha(dotgit.read_bytes()),
        )

    def _assert_binding(self) -> None:
        try:
            current = self._current_binding()
        except Exception as exc:
            raise ValueError("worktree binding cannot be revalidated; refusing sandbox operation") from exc
        if current != self._binding or current.branch != "refs/heads/experiment/sandbox":
            raise ValueError("worktree binding changed; refusing sandbox operation")

    def _paths_and_index(self) -> tuple[Path, bytes, str]:
        index_path, index_bytes, index_digest = _index_info(self.sandbox)
        if Path(str(index_path) + ".lock").exists():
            raise RuntimeError("Git index is locked by another operation")
        # Existing staging is preserved. Per-file overlap is rejected at commit time.
        flagged = _run(self.sandbox, ("ls-files", "-v", "-z"))
        if any(record and record[:1] != b"H" for record in flagged.split(b"\0") if record):
            raise ValueError("index flags (assume-unchanged/skip-worktree) are unsupported")
        unmerged = _run(self.sandbox, ("ls-files", "--unmerged"))
        if unmerged:
            raise ValueError("unmerged index entries are not supported")
        return index_path, index_bytes, index_digest

    def _uncertain_commit_result(self, journal: Path | None, commit: str, tree: str) -> dict[str, Any]:
        try:
            if journal is not None:
                self._recover()
            current = _head(self.sandbox)
            index_path, _index, index_hash = _index_info(self.sandbox)
            if commit and current == commit and journal is not None and not journal.exists():
                return {"status": "committed_recovered", "commit": commit, "tree": tree}
            if current != commit or not commit:
                if journal is not None and not journal.exists():
                    return {"status": "aborted_recovered", "detail": "ref stayed unchanged and the original index was restored"}
                return {"status": "unknown", "detail": "ref/index result is not confirmed; do not retry until sandbox state is inspected"}
            return {"status": "unknown", "detail": "commit ref exists but index/journal recovery is incomplete; do not retry"}
        except Exception as exc:
            return {"status": "unknown", "detail": f"commit/index state is uncertain ({type(exc).__name__}: {str(exc)[:240]}); recovery journal retained, do not retry"}

    def _recovery_paths(self) -> tuple[Path, Path]:
        common = Path(_run(self.sandbox, ("rev-parse", "--path-format=absolute", "--git-common-dir")).decode().strip())
        return common / "scoped-sandbox-commit-recovery.json", common / "scoped-sandbox-commit.lock"

    def _recover(self) -> None:
        self._assert_binding()
        journal, _ = self._recovery_paths()
        if not journal.exists():
            return
        ref_tx: _PreparedRefUpdate | None = None
        index_lock: Path | None = None
        record: dict[str, Any] | None = None
        recovery_guard_token: str | None = None
        recovery_guard_newly_acquired = False
        guarded_index_path: Path | None = None
        guarded_index_digest: str | None = None
        try:
            record = json.loads(journal.read_text("utf-8"))
            if record.get("version") != 2 or record.get("branch") != "refs/heads/experiment/sandbox":
                raise RuntimeError("unknown recovery journal format")
            index_path, _unlocked_bytes, _unlocked_hash = _index_info(self.sandbox)
            index_lock = Path(str(index_path) + ".lock")
            staged_path = Path(record["staged_index_path"])
            backup_path = Path(record["backup_index_path"])
            guard_stage = Path(record["index_guard_stage"])
            for candidate in (staged_path, backup_path, guard_stage):
                if candidate.parent.resolve() != index_path.parent.resolve():
                    raise RuntimeError("journal artifact escaped the Git index directory")
            # Acquire the index namespace first, matching ordinary Git lock order.
            # All index facts used for decisions must be read again under this guard.
            recovery_guard_token = record["index_lock_token"]
            guard_preexisted = index_lock.exists()
            _acquire_index_guard(index_lock, guard_stage, recovery_guard_token)
            recovery_guard_newly_acquired = not guard_preexisted
            locked_index_path, locked_index_bytes, current_hash = _index_info(self.sandbox)
            if locked_index_path != index_path:
                raise RuntimeError("Git index path changed while acquiring the recovery guard")
            guarded_index_path = locked_index_path
            guarded_index_digest = _sha(locked_index_bytes)
            current_head = _head(self.sandbox)
            if current_head not in (record["old_head"], record["new_head"]):
                raise RuntimeError("HEAD is neither side of the recorded transaction")
            # A no-op update pins the ref while recovery reconciles index/ref.
            # A stale refs/...lock from a killed Git process makes prepare fail;
            # never remove that lock automatically.
            ref_tx = _PreparedRefUpdate(self.sandbox, record["branch"], current_head, current_head)
            staged_owned = staged_path.exists() and _owned_index(staged_path, record)
            if staged_path.exists() and not staged_owned:
                raise RuntimeError("staged index payload does not match journal")
            backup_owned = False
            if backup_path.exists():
                backup_data = backup_path.read_bytes()
                backup_owned = (_sha(backup_data) == record.get("backup_index_sha256")
                                and len(backup_data) == record.get("backup_index_identity", [0, 0, -1])[2])
                if not backup_owned:
                    raise RuntimeError("index backup payload does not match journal")
            if current_head == record["old_head"]:
                if current_hash == record["old_index_sha256"]:
                    pass  # transaction stopped before replacing the index
                elif current_hash == record["new_index_sha256"]:
                    if not backup_owned:
                        raise RuntimeError("original index backup is missing; refusing to overwrite")
                    restore = index_path.with_name(index_path.name + ".scoped-restore-" + uuid.uuid4().hex)
                    _write_durable(restore, backup_path.read_bytes())
                    os.replace(restore, index_path)
                    if _sha(index_path.read_bytes()) != record["old_index_sha256"]:
                        raise RuntimeError("restored original index digest mismatch")
                else:
                    raise RuntimeError("ref/index are not a recognized pre-commit state")
            else:
                if current_hash == record["old_index_sha256"]:
                    if not staged_owned:
                        raise RuntimeError("new ref has no verified staged index payload")
                    os.replace(staged_path, index_path)
                    if _sha(index_path.read_bytes()) != record["new_index_sha256"]:
                        raise RuntimeError("recovered index digest mismatch")
                elif current_hash != record["new_index_sha256"]:
                    raise RuntimeError("ref/index are not a recognized committed state")
            if current_head == record["old_head"] and _sha(index_path.read_bytes()) != record["old_index_sha256"]:
                raise RuntimeError("pre-commit index consistency check failed")
            if current_head == record["new_head"] and _sha(index_path.read_bytes()) != record["new_index_sha256"]:
                raise RuntimeError("committed index consistency check failed")
            # Keep the no-op ref transaction prepared while dropping our index
            # guard and deleting the recovery journal. Abort only after both
            # resources reflect the reconciled state.
            _release_index_guard(index_lock, record["index_lock_token"])
            if staged_path.exists() and _owned_index(staged_path, record):
                staged_path.unlink()
            if backup_path.exists() and backup_owned:
                backup_path.unlink()
            if guard_stage.exists() and guard_stage.read_bytes() == _guard_marker(record["index_lock_token"]):
                guard_stage.unlink()
            journal.unlink()
            ref_tx.abort()
            ref_tx = None
        except Exception as exc:
            # If recovery itself created the guard and rejected a state without
            # mutating the index, release only that exact token-owned marker.
            # A pre-existing transaction guard or any changed index stays locked.
            if (recovery_guard_newly_acquired and index_lock is not None
                    and recovery_guard_token is not None and guarded_index_path is not None
                    and guarded_index_digest is not None):
                if ref_tx is not None and not ref_tx.closed:
                    ref_tx.abort()
                try:
                    current_path, current_bytes, _current_digest = _index_info(self.sandbox)
                    unchanged = (current_path == guarded_index_path
                                 and _sha(current_bytes) == guarded_index_digest)
                    if unchanged and index_lock.exists() and index_lock.read_bytes() == _guard_marker(recovery_guard_token):
                        _release_index_guard(index_lock, recovery_guard_token)
                except Exception:
                    pass  # Any uncertainty keeps the guard in place.
            raise RuntimeError(f"scoped commit transaction is unresolved ({type(exc).__name__}: {str(exc)[:240]}); user state was not overwritten") from exc
        finally:
            if ref_tx is not None and not ref_tx.closed:
                ref_tx.abort()

    def recover_pending(self) -> dict[str, Any]:
        """Explicitly reconcile a durable scoped-commit journal, if present."""
        with _LOCK, _operation_lock(self._recovery_paths()[1]):
            try:
                self._assert_binding()
                journal, _operation_lock_path = self._recovery_paths()
                if not journal.exists():
                    return {"status": "clean", "detail": "no pending scoped commit recovery"}
                self._recover()
                return {"status": "recovered", "detail": "pending scoped commit recovery completed"}
            except Exception as exc:
                return {"status": "unresolved", "error": str(exc)[:500]}

    def preview(self, paths: list[str]) -> dict[str, Any]:
        with _LOCK, _operation_lock(self._recovery_paths()[1]):
            try:
                self._assert_binding()
                journal, _operation_lock_path = self._recovery_paths()
                if journal.exists():
                    raise RuntimeError("pending scoped commit recovery; call recover_pending() before preview")
                if type(paths) is not list or not paths or len(paths) > _MAX_PATHS:
                    raise ValueError("select 1–50 explicit repository-relative paths")
                parts_by_path = {path: _path_parts(path) for path in paths}
                if len(parts_by_path) != len(paths):
                    raise ValueError("duplicate paths are not allowed")
                head = _head(self.sandbox)
                index_path, _index_bytes, index_digest = self._paths_and_index()
                file_digests: dict[str, str | None] = {}
                files: dict[str, _FileDiff] = {}
                details: list[dict[str, Any]] = []
                for path, parts in sorted(parts_by_path.items()):
                    target, raw = _file_snapshot(self.sandbox, parts)
                    tracked = _run(self.sandbox, ("ls-files", "--error-unmatch", "--", path), allowed=(0, 1))
                    if tracked:
                        state = "deleted" if raw is None else "modified"
                    else:
                        if raw is None:
                            raise ValueError("path is neither tracked nor an explicit untracked file")
                        ignore_env = _check_ignore_env()
                        isolated_hooks = Path(tempfile.gettempdir()) / ("scoped-check-ignore-no-hooks-" + uuid.uuid4().hex)
                        ignore_command = _git_command(self.sandbox, "check-ignore", "-q", "--", path,
                                                      hooks=isolated_hooks, literal_pathspecs=False)
                        if os.name == "nt":
                            ignored = _run_windows_bounded(ignore_command, input_bytes=None,
                                                           env=ignore_env, timeout=8)
                        else:
                            ignored = subprocess.run(ignore_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                     stdin=subprocess.DEVNULL, check=False, env=ignore_env, timeout=8)
                        if ignored.returncode == 0:
                            raise ValueError("ignored untracked files cannot be committed")
                        if ignored.returncode != 1:
                            raise RuntimeError("git check-ignore failed; refusing to classify untracked path")
                        state = "untracked"
                    patch = _patch_for(path, state, raw, self.sandbox)
                    if not patch:
                        raise ValueError("explicit path has no changes")
                    file_diff = _parse_patch(patch, path=path, state=state)
                    files[path] = file_diff
                    file_digests[path] = _sha(raw) if raw is not None else None
                    details.append({"path": path, "state": state, "diff_sha256": file_diff.digest,
                                    "hunks": [{"id": hunk_id, "patch": (file_diff.header + hunk).decode("utf-8", "strict")}
                                              for hunk_id, hunk in file_diff.hunks.items()]})
                self._assert_binding()
                plan_id = uuid.uuid4().hex
                plan = _Plan(head, index_digest, file_digests, files)
                self._plans[plan_id] = plan
                return {"status": "previewed", "plan_id": plan_id, "head": head, "files": details}
            except Exception as exc:
                return {"status": "rejected", "error": str(exc)[:500]}

    def commit(self, plan_id: str, selection: dict[str, list[str]], message: str,
               *, approve: Callable[[str], bool]) -> dict[str, Any]:
        with _LOCK, _operation_lock(self._recovery_paths()[1]):
            tempdir: str | None = None
            tempdir_parent: Path | None = None
            tempdir_prefix = "my-agent-scoped-commit-"
            journal: Path | None = None
            index_lock: Path | None = None
            ref_attempted = False
            commit = ""
            tree = ""
            record: dict[str, Any] | None = None
            ref_tx: _PreparedRefUpdate | None = None
            final_ref_tx: _PreparedRefUpdate | None = None
            final_confirmation_attempted = False
            try:
                self._assert_binding()
                pending_journal, _operation_lock_path = self._recovery_paths()
                if pending_journal.exists():
                    raise RuntimeError("pending scoped commit recovery; call recover_pending() before commit")
                if type(plan_id) is not str or type(selection) is not dict:
                    raise ValueError("invalid plan/selection")
                plan = self._plans.get(plan_id)
                if plan is None or set(selection) != set(plan.files):
                    raise ValueError("missing/expired plan or incomplete explicit file selection")
                if type(message) is not str or not message.strip() or len(message) > 200 or "\x00" in message:
                    raise ValueError("commit message must be nonempty and at most 200 characters")
                selected: dict[str, list[bytes]] = {}
                for path, ids in selection.items():
                    if type(ids) is not list or not ids or len(ids) != len(set(ids)) or set(ids) - set(plan.files[path].hunks):
                        raise ValueError("selected hunk is absent from the bound diff")
                    selected[path] = [plan.files[path].hunks[ident] for ident in ids]
                if _head(self.sandbox) != plan.head:
                    raise RuntimeError("sandbox HEAD changed since preview")
                index_path, index_bytes, index_digest = self._paths_and_index()
                if index_digest != plan.index_digest:
                    raise RuntimeError("index changed since preview")
                for path in plan.files:
                    staged = _run(self.sandbox, ("diff", "--cached", "--no-ext-diff", "--no-renames",
                                                 "HEAD", "--", path))
                    if staged:
                        raise ValueError(f"selected path has pre-existing staged changes: {path}")
                original_staged_paths = _run(self.sandbox, ("diff", "--cached", "--name-only", "-z", "HEAD"), index=index_path).split(b"\0")
                original_staged_paths = {entry for entry in original_staged_paths if entry}
                staged_patch = _run(self.sandbox, ("diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", "--full-index", "HEAD"), index=index_path)
                current_hashes: dict[str, str | None] = {}
                for path, digest in plan.file_digests.items():
                    target, raw = _file_snapshot(self.sandbox, _path_parts(path))
                    current = _sha(raw) if raw is not None else None
                    if current != digest:
                        raise RuntimeError("selected file changed since preview")
                    current_hashes[path] = current
                confirmation = "确认提交以下精确 diff 块？\n" + "\n".join(
                    f"--- {path} [{plan.files[path].state}] ---\n" +
                    b"".join(plan.files[path].header + h for h in selected[path]).decode("utf-8", "strict")
                    for path in sorted(selected)) + "\n提交信息：" + message.strip()
                if len(confirmation.encode("utf-8")) > 1_500_000:
                    raise ValueError("exact patch is too large for a safe approval preview")
                self._plans.pop(plan_id, None)
                if not callable(approve) or approve(confirmation) is not True:
                    raise PermissionError("commit confirmation denied, cancelled, or unavailable")
                self._assert_binding()
                tempdir_parent = _canonical_no_links(Path(tempfile.gettempdir()), "system temp parent")
                tempdir = tempfile.mkdtemp(prefix=tempdir_prefix, dir=tempdir_parent)
                temp_index = Path(tempdir) / "index"
                empty_hooks = Path(tempdir) / "empty-hooks"
                empty_hooks.mkdir()
                _run(self.sandbox, ("read-tree", plan.head), index=temp_index)
                for path, chunks in selected.items():
                    patch = plan.files[path].header + b"".join(chunks)
                    _run(self.sandbox, ("apply", "--cached", "--unidiff-zero", "--whitespace=nowarn", "-"),
                         input_bytes=patch, index=temp_index)
                tree = _run(self.sandbox, ("write-tree",), index=temp_index).decode().strip()
                commit = _run(self.sandbox, ("-c", "user.name=My Agent", "-c", "user.email=my-agent@localhost",
                                             "commit-tree", "--no-gpg-sign", tree, "-p", plan.head, "-m", message.strip()),
                              index=temp_index, hooks=empty_hooks).decode().strip()
                # Carry forward unrelated staged entries; selected paths become equal to new HEAD.
                final_index = Path(tempdir) / "final-index"
                final_index.write_bytes(index_bytes)
                selected_paths = sorted(plan.files)
                _run(self.sandbox, ("reset", "-q", commit, "--", *selected_paths), index=final_index)
                final_index_bytes = final_index.read_bytes()
                staged_index = index_path.with_name(index_path.name + ".scoped-stage-" + uuid.uuid4().hex)
                _write_durable(staged_index, final_index_bytes)
                backup_index = index_path.with_name(index_path.name + ".scoped-backup-" + uuid.uuid4().hex)
                backup_identity = _write_durable(backup_index, index_bytes)
                journal, _operation_lock_path = self._recovery_paths()
                index_lock = Path(str(index_path) + ".lock")
                guard_token = uuid.uuid4().hex
                guard_stage = index_path.with_name(index_path.name + ".scoped-guard-" + guard_token)
                record = {"version": 2, "branch": "refs/heads/experiment/sandbox",
                          "old_head": plan.head, "new_head": commit,
                          "old_index_sha256": plan.index_digest,
                          "new_index_sha256": _sha(final_index_bytes),
                          "staged_index_size": len(final_index_bytes),
                          "staged_index_path": str(staged_index),
                          "backup_index_identity": list(backup_identity),
                          "backup_index_path": str(backup_index),
                          "backup_index_sha256": _sha(index_bytes),
                          "index_lock_token": guard_token,
                          "index_guard_stage": str(guard_stage),
                          "staged_paths_b64": [__import__("base64").b64encode(x).decode("ascii") for x in sorted(original_staged_paths)],
                          "staged_patch_sha256": _sha(staged_patch)}
                _write_journal(journal, record)
                _acquire_index_guard(index_lock, guard_stage, guard_token)
                if _head(self.sandbox) != plan.head or _sha(index_path.read_bytes()) != plan.index_digest:
                    raise RuntimeError("concurrent ref/index change before ref prepare")
                for path, digest in current_hashes.items():
                    _target, raw = _file_snapshot(self.sandbox, _path_parts(path))
                    if (_sha(raw) if raw is not None else None) != digest:
                        raise RuntimeError("selected file changed during commit preparation")
                self._assert_binding()
                if _head(self.sandbox) != plan.head or _sha(index_path.read_bytes()) != plan.index_digest:
                    raise RuntimeError("concurrent ref/index change before ref prepare")
                # Lock order: operation lock -> index.lock -> prepared ref -> index install -> ref commit.
                ref_attempted = True
                ref_tx = _PreparedRefUpdate(self.sandbox, "refs/heads/experiment/sandbox", plan.head, commit)
                _install_index(staged_index, index_path)
                if _sha(index_path.read_bytes()) != record["new_index_sha256"]:
                    return {"status": "unknown", "detail": "index replacement could not be verified; recovery journal retained"}
                ref_tx.commit()
                ref_tx = None
                # The first ref transaction is now published. Reacquire the ref
                # with expected=new -> new before final confirmation so an
                # inter-transaction ref move cannot be mistaken for our commit.
                final_confirmation_attempted = True
                final_ref_tx = _PreparedRefUpdate(
                    self.sandbox, "refs/heads/experiment/sandbox", commit, commit)
                try:
                    self._assert_binding()
                    final_head = _head(self.sandbox)
                    final_index_path, final_index, final_index_hash = _index_info(self.sandbox)
                    final_index_tree = _tree_from_index_copy(self.sandbox, final_index_path, final_index)
                    # The whole index tree intentionally differs from commit when
                    # unrelated pre-existing staged paths are preserved.
                    expected_final_tree = _run(self.sandbox, ("write-tree",), index=Path(tempdir) / "final-index").decode().strip()
                    final_staged_paths = _run(self.sandbox, ("diff", "--cached", "--name-only", "-z", commit), index=final_index_path).split(b"\0")
                    final_staged_paths = {entry for entry in final_staged_paths if entry}
                    final_staged_patch = _run(self.sandbox, ("diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", "--full-index", commit), index=final_index_path)
                except Exception:
                    return {"status": "unknown", "detail": "commit applied but final worktree/ref/index binding is uncertain; recovery journal retained"}
                if (final_head != commit or final_index_path != index_path
                        or final_index_hash != record["new_index_sha256"] or final_index_tree != expected_final_tree
                        or final_staged_paths != original_staged_paths or _sha(final_staged_patch) != _sha(staged_patch)):
                    return {"status": "unknown", "detail": "HEAD/index changed during finalization; recovery journal retained"}
                # Persist the confirmed phase before dropping the index guard.
                # If killed after this point, recovery can verify and finish cleanup.
                record["phase"] = "confirmed"
                _write_journal(journal, record)
                _release_index_guard(index_lock, record["index_lock_token"])
                journal.unlink(missing_ok=True)
                final_ref_tx.abort()  # Release the no-op CAS only after final checks and journal cleanup.
                final_ref_tx = None
                return {"status": "committed", "commit": commit, "tree": tree,
                        "selected_hunks": {path: sorted(selection[path]) for path in sorted(selection)}}
            except TimeoutError as exc:
                if ref_tx is not None and not ref_tx.closed:
                    ref_tx.abort()
                if final_ref_tx is not None and not final_ref_tx.closed:
                    final_ref_tx.abort()
                if final_confirmation_attempted:
                    return {"status": "unknown", "detail": "final ref CAS could not be confirmed; journal and index guard retained"}
                if ref_attempted:
                    outcome = self._uncertain_commit_result(journal, commit, tree)
                    if outcome.get("status") == "aborted_recovered":
                        outcome["detail"] += f"; cause={str(exc)[:240]}"
                    return outcome
                if journal is not None and journal.exists():
                    try:
                        self._recover()
                    except Exception:
                        return {"status": "unknown", "detail": "pre-ref transaction cleanup is unresolved; journal retained"}
                return {"status": "rejected", "error": "Git timed out before ref update; no commit was attempted"}
            except Exception as exc:
                if ref_tx is not None and not ref_tx.closed:
                    ref_tx.abort()
                if final_ref_tx is not None and not final_ref_tx.closed:
                    final_ref_tx.abort()
                if final_confirmation_attempted:
                    return {"status": "unknown", "detail": "final ref CAS could not be confirmed; journal and index guard retained"}
                if ref_attempted:
                    outcome = self._uncertain_commit_result(journal, commit, tree)
                    if outcome.get("status") == "aborted_recovered":
                        outcome["detail"] += f"; cause={str(exc)[:240]}"
                    return outcome
                if journal is not None and journal.exists():
                    try:
                        self._recover()
                    except Exception:
                        return {"status": "unknown", "detail": "pre-ref transaction cleanup is unresolved; journal retained"}
                return {"status": "rejected", "error": str(exc)[:500]}
            finally:
                if ref_tx is not None and not ref_tx.closed:
                    ref_tx.abort()
                if final_ref_tx is not None and not final_ref_tx.closed:
                    final_ref_tx.abort()
                if tempdir and tempdir_parent is not None:
                    _safe_rmtree_created_temp(tempdir, tempdir_parent, tempdir_prefix)
