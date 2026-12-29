from __future__ import annotations

"""Run receipt-bound, targeted preview regressions in the pinned local container."""

import ast
import hashlib
import os
import posixpath
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
from typing import Callable, Mapping

import self_evolution_selected_sync_git as _sync_git
from self_evolution_auto_runner import Verification
from self_evolution_selected_sync_verify import SelectedSyncVerifier
from self_evolution_sandbox_rebuild import _canonical_no_links, _registered_sandbox

_MAX_SCOPE = 40
_MAX_TESTS = 48
_MAX_DISCOVERY_FILES = 1200
_MAX_DISCOVERY_ENTRIES = 5000
_MAX_DISCOVERY_BYTES = 24 * 1024 * 1024
_MAX_SNAPSHOT_FILES = 256
_MAX_FILE_BYTES = 1 * 1024 * 1024
_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_MAX_IMPORT_DEPTH = 24
_IMAGE_RECIPE = "tools/selected-sync-verifier/Dockerfile"
_HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_CASE_SEGMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}\Z")
_ALLOWED_SUFFIXES = {".py", ".mjs", ".js", ".ts", ".css"}
_FORBIDDEN_PARTS = {
    ".git", ".venv", "venv", "node_modules", "data", "workspace", "profile",
    "secrets", "credentials", "__pycache__", "dist", "build",
}


class _Blocked(Exception):
    pass


def _result(status: str, detail: str, *, tests=(), sources=(), passed=None, failed=None, unmatched=(), failed_cases=()) -> dict:
    result = {
        "status": status,
        "detail": detail[:1200],
        "tests": tuple(tests),
        "source_paths": tuple(sources),
        "passed_count": passed,
        "failed_count": failed,
        "failed_cases": tuple(failed_cases)[:8],
    }
    if unmatched:
        result["unmatched_paths"] = tuple(unmatched)
    return result


def _cancelled(check: Callable[[], bool]) -> bool:
    try:
        return bool(check())
    except Exception as exc:
        raise _Blocked("无法安全确认取消状态。") from exc


def _normalize_scope_path(raw: object) -> str:
    if type(raw) is not str or "\\" in raw or "\x00" in raw:
        raise _Blocked("收据范围包含无效仓库路径。")
    try:
        rel = _sync_git._safe_rel(raw)
    except Exception as exc:
        raise _Blocked("收据范围包含不安全路径。") from exc
    path = PurePosixPath(rel)
    parts = path.parts
    sensitive_name = re.compile(r"(?:secret|credential|password|api[_-]?key|private[_-]?key|token)", re.I)
    if (len(rel) > 180 or len(parts) < 2 or parts[0] not in {"agent-core", "desktop"}
            or any(part.casefold() in _FORBIDDEN_PARTS or part.endswith(".") or sensitive_name.search(part) for part in parts)
            or path.suffix.lower() not in _ALLOWED_SUFFIXES):
        raise _Blocked(f"收据路径不在可测试源码白名单内：{rel}")
    if parts[0] == "agent-core":
        if path.suffix.lower() != ".py":
            raise _Blocked(f"后端测试范围只接受 Python 文件：{rel}")
    elif not (len(parts) >= 3 and parts[1] in {"src", "electron", "tests"}):
        raise _Blocked(f"桌面端测试范围必须位于 src、electron 或 tests：{rel}")
    if parts[0] == "desktop" and path.suffix.lower() == ".css" and (len(parts) < 3 or parts[1] != "src"):
        raise _Blocked(f"桌面端 CSS 测试范围必须位于 desktop/src：{rel}")
    if "/tests/" in f"/{rel}/" or parts[1] == "tests":
        allowed_test = ((rel.startswith("agent-core/tests/test_") and rel.endswith(".py"))
                        or (rel.startswith("desktop/tests/") and path.suffix.lower() in {".mjs", ".js", ".ts"}))
        if not allowed_test:
            raise _Blocked(f"收据测试路径不在固定白名单内：{rel}")
    return rel


def _file_identity(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_nlink", 1) > 1
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise _Blocked("源码或测试输入是链接或非普通文件，已拒绝。")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read_input(root: Path, rel: str) -> tuple[bytes | None, tuple | None]:
    try:
        rel = _normalize_scope_path(rel)
        path = _sync_git._safe_path(root, rel, allow_missing=True)
        before = _file_identity(path)
        if before is None:
            return None, None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            opened = os.fstat(descriptor)
            opened_identity = (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            if opened_identity != before:
                raise _Blocked("源码或测试文件在打开期间发生变化。")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                data = stream.read(_MAX_FILE_BYTES + 1)
        finally:
            os.close(descriptor)
        after = _file_identity(path)
        if after != before:
            raise _Blocked("源码或测试文件在读取期间发生变化。")
        if len(data) > _MAX_FILE_BYTES:
            raise _Blocked(f"源码或测试文件超过 {_MAX_FILE_BYTES} 字节上限。")
        return data, before
    except _Blocked:
        raise
    except (OSError, _sync_git.SyncError) as exc:
        raise _Blocked("无法安全读取源码或测试文件。") from exc


def _hash_matches(expected: object, content: bytes | None) -> bool:
    if expected is None:
        return content is None
    return type(expected) is str and bool(_HASH_RE.fullmatch(expected)) and content is not None and hashlib.sha256(content).hexdigest() == expected


def _python_module(rel: str) -> str:
    path = PurePosixPath(rel)
    inner = path.relative_to("agent-core")
    return ".".join(inner.with_suffix("").parts)


def _import_targets(rel: str, content: bytes) -> tuple[str, ...]:
    suffix = PurePosixPath(rel).suffix.lower()
    targets: list[str] = []
    if suffix == ".py":
        try:
            tree = ast.parse(content, filename=rel)
        except (SyntaxError, UnicodeDecodeError):
            return ()
        package = _python_module(rel).split(".")[:-1]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package[: max(0, len(package) - node.level + 1)]
                    module = ".".join(base + ([node.module] if node.module else []))
                else:
                    module = node.module or ""
                if module:
                    targets.append(module)
                targets.extend(f"{module}.{alias.name}" for alias in node.names if alias.name != "*")
    elif suffix in {".js", ".mjs", ".ts"}:
        text = content.decode("utf-8", errors="ignore")
        targets.extend(re.findall(r"(?:from\s*|import\s*\(|require\s*\()\s*['\"]([^'\"]+)['\"]", text))
    return tuple(targets)


def _module_file(root: Path, importing: str, module: str) -> str | None:
    importing = _normalize_scope_path(importing)
    if type(module) is not str or not module or "\\" in module or "\x00" in module:
        raise _Blocked("模块引用包含无效路径。")
    candidates: list[str] = []
    if importing.startswith("agent-core/"):
        if module.startswith("."):
            base = posixpath.dirname(importing)
            raw = posixpath.normpath(posixpath.join(base, module))
            candidates = [raw + ".py", raw + "/__init__.py"]
        else:
            dotted = module.replace(".", "/")
            candidates = [f"agent-core/{dotted}.py", f"agent-core/{dotted}/__init__.py"]
    elif importing.startswith("desktop/") and module.startswith("."):
        base = posixpath.dirname(importing)
        raw = posixpath.normpath(posixpath.join(base, module))
        suffix = PurePosixPath(raw).suffix.lower()
        if suffix == ".js":
            # TypeScript projects commonly write runtime .js specifiers that map to .ts sources.
            candidates = [raw, PurePosixPath(raw).with_suffix(".ts").as_posix()]
        elif suffix in {".mjs", ".ts", ".css"}:
            candidates = [raw]
        elif suffix:
            # Unsupported data/binary extensions are never imported into the snapshot.
            raise _Blocked("桌面端依赖扩展名不在固定源码白名单内。")
        else:
            candidates = [raw + suffix for suffix in (".mjs", ".js", ".ts", ".css")]
            candidates.extend(raw + f"/index{suffix}" for suffix in (".mjs", ".js", ".ts"))
    for candidate in candidates:
        # Normalize and enforce the fixed source/test lanes before any filesystem probe.
        normalized = _normalize_scope_path(posixpath.normpath(candidate))
        try:
            path = _sync_git._safe_path(root, normalized, allow_missing=True)
            if _file_identity(path) is not None:
                return normalized
        except _sync_git.SyncError:
            continue
    return None


def _test_lane_candidates(root: Path, lane: str) -> tuple[tuple[str, bytes], ...]:
    if lane == "python":
        rel_root = "agent-core/tests"
        directory = root / rel_root
        matches = lambda name: name.startswith("test_") and name.endswith(".py")
    else:
        rel_root = "desktop/tests"
        directory = root / rel_root
        matches = lambda name: re.search(r"\.test\.(?:mjs|js|ts)\Z", name) is not None
    if not directory.is_dir() or directory.is_symlink():
        return ()
    candidates: list[Path] = []
    entries = 0
    try:
        for candidate in directory.rglob("test_*.py" if lane == "python" else "*.test.*"):
            entries += 1
            if entries > _MAX_DISCOVERY_ENTRIES:
                raise _Blocked(f"测试发现超过 {_MAX_DISCOVERY_ENTRIES} 个文件系统条目；请缩小本次测试范围。")
            try:
                info = candidate.lstat()
            except OSError:
                continue
            if (stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
                    and not (getattr(info, "st_file_attributes", 0) & 0x400)
                    and matches(candidate.name)):
                candidates.append(candidate)
    except _Blocked:
        raise
    except OSError as exc:
        raise _Blocked("无法安全枚举相关回归测试。") from exc
    if len(candidates) > _MAX_DISCOVERY_FILES:
        raise _Blocked(f"测试发现超过 {_MAX_DISCOVERY_FILES} 个文件；请缩小本次测试范围。")
    discovered: list[tuple[str, bytes]] = []
    total = 0
    for candidate in sorted(candidates):
        rel = candidate.relative_to(root).as_posix()
        _normalize_scope_path(rel)
        data, _identity = _read_input(root, rel)
        if data is None:
            continue
        total += len(data)
        if total > _MAX_DISCOVERY_BYTES:
            raise _Blocked(f"测试发现内容超过 {_MAX_DISCOVERY_BYTES} 字节；请缩小本次测试范围。")
        discovered.append((rel, data))
    return tuple(discovered)


def _conventional_test_paths(source: str) -> tuple[str, ...]:
    path = PurePosixPath(source)
    stem = path.stem
    if source.startswith("agent-core/"):
        return (f"agent-core/tests/test_{stem}.py",)
    if source.startswith("desktop/"):
        return tuple(f"desktop/tests/{name}.test.{suffix}"
                     for name in (stem, f"test_{stem}") for suffix in ("mjs", "js", "ts"))
    return ()


def _related_tests(root: Path, scope: Mapping[str, bytes | None]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    changed_tests = {path for path in scope if "/tests/" in f"/{path}/"}
    chosen: set[str] = {path for path in changed_tests if scope[path] is not None}
    unmatched: set[str] = {path for path in changed_tests if scope[path] is None}
    source_paths = [path for path in scope if "/tests/" not in f"/{path}/"]
    discovery: dict[str, list[str]] = {"python": [], "desktop": []}
    for source in source_paths:
        direct = []
        for test_path in _conventional_test_paths(source):
            content, _ = _read_input(root, test_path)
            if content is not None:
                direct.append(test_path)
        if direct:
            chosen.update(direct)
        else:
            lane = "python" if source.startswith("agent-core/") else "desktop"
            discovery[lane].append(source)

    # Enumerate each missing-test lane once. Common edits with their conventional
    # test never walk the test tree, which keeps MCP and other focused runs fast.
    for lane, missing_sources in discovery.items():
        if not missing_sources:
            continue
        candidates = _test_lane_candidates(root, lane)
        for source in missing_sources:
            matches = [test_path for test_path, data in candidates
                       if _test_references_source(test_path, data, source)]
            if not matches:
                unmatched.add(source)
                continue
            chosen.update(matches)
            if len(chosen) > _MAX_TESTS:
                raise _Blocked(f"匹配到的相关测试超过 {_MAX_TESTS} 个；请缩小本次测试范围。")
    ordered = tuple(sorted(chosen))
    if len(ordered) > _MAX_TESTS:
        raise _Blocked(f"所选测试超过 {_MAX_TESTS} 个；请缩小本次测试范围。")
    return ordered, tuple(sorted(unmatched))


def _test_references_source(test_path: str, data: bytes, wanted: str) -> bool:
    wanted_path = wanted.replace("\\", "/").casefold()
    wanted_module = _python_module(wanted) if wanted.startswith("agent-core/") else ""
    wanted_stem = PurePosixPath(wanted).stem.casefold()
    if wanted.endswith(".py"):
        if any(target == wanted_module or target.endswith("." + wanted_module)
               or PurePosixPath(target).name.casefold() == wanted_stem
               for target in _import_targets(test_path, data)):
            return True
    text = data.decode("utf-8", errors="ignore").replace("\\", "/").casefold()
    if wanted_path in text:
        return True
    parent = posixpath.dirname(test_path)
    literals = re.findall(r"['\"]((?:\\.|[^'\"])*?)['\"]", text)
    for literal in literals:
        value = literal.replace("\\", "/").strip()
        if not value or value.startswith(("node:", "http:", "https:", "/")):
            continue
        resolved = posixpath.normpath(posixpath.join(parent, value)).casefold()
        if resolved == wanted_path:
            return True
        if resolved.rsplit(".", 1)[0] == wanted_path.rsplit(".", 1)[0]:
            return True
        if wanted_stem in {part.casefold() for part in PurePosixPath(value).parts}:
            return True
    return False

def _snapshot_inputs(
    root: Path, scope: Mapping[str, bytes | None], tests: tuple[str, ...], *, trusted_scope: set[str]
) -> tuple[dict[str, bytes], dict[str, tuple | None]]:
    pending = list(dict.fromkeys([*tests, *(path for path, data in scope.items() if data is not None and "/tests/" not in f"/{path}/")]))
    contents: dict[str, bytes] = {}
    identities: dict[str, tuple | None] = {}
    visited: set[str] = set()
    total = 0
    while pending:
        rel = pending.pop(0)
        if rel in visited:
            continue
        visited.add(rel)
        if len(visited) > _MAX_SNAPSHOT_FILES:
            raise _Blocked(f"关联源码快照超过 {_MAX_SNAPSHOT_FILES} 个文件；请缩小测试范围。")
        data, identity = _read_input(root, rel)
        if data is None:
            # A deleted scoped source is intentionally absent from the snapshot.
            if rel in scope and scope[rel] is None:
                identities[rel] = None
                continue
            raise _Blocked(f"选定的回归输入已消失：{rel}")
        if rel not in trusted_scope:
            try:
                baseline, _mode = _sync_git._tree_blob(root, "HEAD", rel)
            except Exception as exc:
                raise _Blocked(f"无法确认依赖文件 {rel} 的干净 HEAD 基线。") from exc
            if baseline is None or baseline.replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
                raise _Blocked(f"依赖文件 {rel} 含有未纳入本次收据的沙盒改动；请将其纳入预览收据或恢复到干净基线后重试。")
        total += len(data)
        if total > _MAX_TOTAL_BYTES:
            raise _Blocked(f"关联源码和测试快照超过 {_MAX_TOTAL_BYTES} 字节；请缩小测试范围。")
        contents[rel] = data
        identities[rel] = identity
        for target in _import_targets(rel, data):
            dependency = _module_file(root, rel, target)
            if dependency and dependency not in visited:
                pending.append(dependency)
    return contents, identities


def _operator_image_id(stable: Path, *, cancelled: Callable[[], bool]) -> str:
    """Inspect only the locally cached image built from the trusted committed recipe."""
    if _cancelled(cancelled):
        raise _Blocked("检查 Docker 镜像前已取消测试。")
    try:
        recipe = _sync_git._git(stable, "show", f"HEAD:{_IMAGE_RECIPE}")
    except Exception as exc:
        raise _Blocked("可信 operator 镜像配方不可用。") from exc
    if not 1 <= len(recipe) <= 8192:
        raise _Blocked("可信 operator 镜像配方大小无效。")
    tag = "my-agent-selected-sync:worker-" + hashlib.sha256(recipe).hexdigest()
    docker = shutil.which("docker")
    if not docker:
        raise _Blocked("Docker CLI 不可用；未在主机上运行测试。")
    endpoint = "npipe:////./pipe/dockerDesktopLinuxEngine" if os.name == "nt" else "unix:///var/run/docker.sock"
    allowed_env = {"PATH", "SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                   "TEMP", "TMP", "XDG_CONFIG_HOME", "PROGRAMDATA", "PROGRAMFILES", "COMSPEC", "PATHEXT"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed_env}
    try:
        inspected = subprocess.run(
            [os.path.abspath(docker), "--host", endpoint, "image", "inspect", "--format", "{{.Id}} {{.Os}}", tag],
            cwd=str(Path(docker).resolve().parent), env=env, shell=False, capture_output=True,
            text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _Blocked("本地 Docker 镜像检查失败；未下载镜像。") from exc
    fields = inspected.stdout.strip().split()
    if inspected.returncode != 0 or len(fields) != 2 or not re.fullmatch(r"sha256:[0-9a-f]{64}", fields[0]) or fields[1] != "linux":
        raise _Blocked("可信 operator 镜像未预先缓存；自动构建和拉取均已禁用。")
    return fields[0]


def _counts(summary: str) -> tuple[int | None, int | None]:
    python_passed_matches = re.findall(r"\b(\d+)\s+passed\b", summary)
    python_failed_matches = re.findall(r"\b(\d+)\s+failed\b", summary)
    python_passed = int(python_passed_matches[-1]) if python_passed_matches else None
    python_failed = int(python_failed_matches[-1]) if python_failed_matches else None

    tap_passed_match = re.search(r"(?m)^# pass\s+(\d+)\s*$", summary)
    tap_failed_match = re.search(r"(?m)^# fail\s+(\d+)\s*$", summary)
    tap_passed = int(tap_passed_match.group(1)) if tap_passed_match else None
    tap_failed = int(tap_failed_match.group(1)) if tap_failed_match else None

    if python_passed is not None and tap_passed is not None:
        passed = python_passed + tap_passed
    else:
        passed = python_passed if python_passed is not None else tap_passed
    if python_failed is not None and tap_failed is not None:
        failed = python_failed + tap_failed
    else:
        failed = python_failed if python_failed is not None else tap_failed
    return passed, failed


def _failed_cases(summary: str) -> tuple[str, ...]:
    """Extract at most eight identifier-only test names from runner output."""
    found: list[str] = []
    seen: set[str] = set()

    def add_candidate(candidate: str, *, has_file_prefix: bool = False) -> None:
        parts = candidate.split("::")
        if has_file_prefix:
            # Node IDs begin with a file path; deliberately discard it.
            parts = parts[1:]
        if not parts or len("::".join(parts)) > 180:
            return
        if not all(_SAFE_CASE_SEGMENT_RE.fullmatch(part) for part in parts):
            return
        identifier = "::".join(parts)
        if identifier not in seen and len(found) < 8:
            seen.add(identifier)
            found.append(identifier)

    for line in summary.splitlines():
        pytest_match = re.match(r"^FAILED\s+(.+?)\s+-\s+", line)
        if pytest_match:
            add_candidate(pytest_match.group(1), has_file_prefix=True)
            continue
        tap_match = re.match(r"^not ok\s+\d+(?:\.\d+)*\s+-\s+(.+?)\s*$", line)
        if tap_match:
            # TAP descriptions are arbitrary prose; accept only strict identifiers.
            add_candidate(tap_match.group(1))
    return tuple(found)

def _scope_is_current(root: Path, scope: Mapping[str, bytes | None]) -> bool:
    try:
        for rel, expected in scope.items():
            data, _identity = _read_input(root, rel)
            if not _hash_matches(expected, data):
                return False
        return True
    except _Blocked:
        return False


def run_preview_tests(
    stable_root: Path,
    changes: Mapping[str, str | None],
    *,
    cancelled: Callable[[], bool],
    draft_id: str | None = None,
) -> dict:
    """Run only hash-bound, source-related Python/Desktop regressions in local Docker.

    The mapping is supplied by the trusted persisted-preview receipt path. This
    function neither creates nor mutates receipts, files, Git state, or worktrees.
    """
    if not callable(cancelled):
        return _result("blocked", "必须提供取消回调。")
    if not isinstance(changes, Mapping) or not changes or len(changes) > _MAX_SCOPE:
        return _result("blocked", "收据测试范围为空或超过 40 个文件。")
    tests: tuple[str, ...] = ()
    sandbox: Path | None = None
    scope: dict[str, str | None] = {}
    scope_contents: dict[str, bytes | None] = {}
    try:
        stable = _canonical_no_links(Path(stable_root), "stable root")
        if draft_id is not None:
            from self_evolution_draft import open_draft
            sandbox = open_draft(stable, draft_id)
        else:
            sandbox = _registered_sandbox(stable)
            expected = _canonical_no_links(stable / ".worktrees" / "sandbox", "registered sandbox path")
            if sandbox != expected:
                raise _Blocked("登记的沙盒与 stable_root/.worktrees/sandbox 不一致。")
        if _cancelled(cancelled):
            return _result("cancelled", "检查测试范围前已取消。")
        for raw, digest in changes.items():
            rel = _normalize_scope_path(raw)
            if rel in scope:
                raise _Blocked("收据范围包含重复路径。")
            if digest is not None and (type(digest) is not str or not _HASH_RE.fullmatch(digest)):
                raise _Blocked(f"收据范围中的 SHA-256 无效：{rel}")
            data, _identity = _read_input(sandbox, rel)
            if not _hash_matches(digest, data):
                raise _Blocked(f"预览收据已过期：{rel} 与收据哈希不一致。请刷新收据后再测试。")
            scope[rel] = digest
            scope_contents[rel] = data
        tests, unmatched = _related_tests(sandbox, scope_contents)
        if unmatched:
            suggestion = "请为每个未匹配文件补充或指定回归测试后重试。"
            return _result("blocked", f"所选测试未覆盖全部变更路径。{suggestion}",
                           tests=tests, unmatched=unmatched)
        if not tests:
            return _result("blocked", "没有找到与本次范围相关的回归测试。请补充或指定测试文件后重试。",
                           unmatched=tuple(sorted(scope)))
        if _cancelled(cancelled):
            return _result("cancelled", "创建测试快照前已取消。")
        snapshot, identities = _snapshot_inputs(sandbox, scope_contents, tests, trusted_scope=set(scope))
        if not _scope_is_current(sandbox, scope):
            raise _Blocked("准备快照期间预览文件发生变化；请重新发起测试。")
        for rel, identity in identities.items():
            current, current_identity = _read_input(sandbox, rel)
            if current_identity != identity or (current is not None and snapshot.get(rel) != current):
                raise _Blocked(f"准备快照期间文件发生变化：{rel}")
        image = _operator_image_id(stable, cancelled=cancelled)
        verifier = SelectedSyncVerifier(image, tests, tests, timeout=300)
        if _cancelled(cancelled):
            return _result("cancelled", "隔离执行前已取消。", tests=tests)
        try:
            verifier.preflight()
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return _result("blocked", "本地 Docker 固定镜像或 Linux 引擎不可用；未在主机执行测试，请确认 Docker 后重试。",
                           tests=tests, sources=tuple(sorted(set(snapshot) - set(tests))))
        if _cancelled(cancelled):
            return _result("cancelled", "隔离执行前已取消。", tests=tests,
                           sources=tuple(sorted(set(snapshot) - set(tests))))
        verification = verifier._run_snapshot(snapshot, tests, lambda: _cancelled(cancelled))
        if not _scope_is_current(sandbox, scope):
            raise _Blocked("测试期间预览文件变更，结果已作废；请针对当前预览重试。")
        for rel, identity in identities.items():
            current, current_identity = _read_input(sandbox, rel)
            if current_identity != identity or (current is not None and snapshot.get(rel) != current):
                raise _Blocked(f"测试期间文件发生变化，结果已作废：{rel}")
        passed, failed = _counts(verification.summary)
        source_paths = tuple(sorted(set(snapshot) - set(tests)))
        if _cancelled(cancelled):
            return _result("cancelled", "隔离执行期间已取消。", tests=tests,
                           sources=source_paths, passed=passed, failed=failed)
        if verification.passed:
            count_note = f"{passed} 个用例通过。" if passed is not None else "所选测试集通过。"
            return _result("passed", f"隔离定向回归通过。{count_note}", tests=tests,
                           sources=source_paths, passed=passed, failed=failed)
        if verification.return_code is None:
            return _result("blocked", "隔离测试未能完成；请确认本地 Docker 可用后重试。",
                           tests=tests, sources=source_paths, passed=passed, failed=failed)
        summary = verification.summary
        missing_dependency = bool(re.search(r"(?i)(?:ModuleNotFoundError|ImportError).*?(?:No module named|cannot import name)", summary))
        collection_error = bool(re.search(r"(?im)^ERROR collecting\b", summary))
        no_tests_ran = bool(re.search(r"(?i)no tests ran", summary))
        has_collected_failures = failed is not None and failed > 0
        if not has_collected_failures and ((missing_dependency and collection_error) or no_tests_ran or verification.return_code == 5):
            return _result("blocked", "测试依赖不可用或没有收集到测试；请补齐固定镜像依赖或检查测试范围。",
                           tests=tests, sources=source_paths, passed=passed, failed=failed)
        detail = "隔离运行中的一个或多个定向回归失败。"
        if failed is not None:
            detail = f"隔离运行中 {failed} 个定向回归用例失败。"
        return _result("failed", detail, tests=tests, sources=source_paths, passed=passed, failed=failed,
                       failed_cases=_failed_cases(summary))
    except _Blocked as exc:
        return _result("cancelled" if "取消" in str(exc) else "blocked", str(exc), tests=tests)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        return _result("blocked", f"无法安全启动隔离定向测试（{type(exc).__name__}）。", tests=tests)

