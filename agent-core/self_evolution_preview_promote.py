"""Promote one recorded desktop/src preview delta onto the current stable HEAD."""
from __future__ import annotations

import difflib
import json
import re
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
from types import MappingProxyType
from typing import Callable

from self_evolution_protection import guard_model_paths

from self_evolution_stable_promote import StablePromoter, _Blocked, _Cancelled, _Drift

_MAX_FILES = 2048
_MAX_CHANGED_FILES = 16
_MAX_FILE_BYTES = 1 * 1024 * 1024
_MAX_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_SUMMARY = 32 * 1024


def _valid_path(path: object) -> bool:
    if type(path) is not str or len(path) > 180 or not path.startswith("desktop/src/"):
        return False
    parts = path.split("/")
    return (all(part not in ("", ".", "..") for part in parts)
            and "\\" not in path and "\x00" not in path
            and PurePosixPath(path).suffix.lower() in {".ts", ".tsx", ".js", ".mjs", ".css", ".json", ".html", ".svg"})


_TSCHECK = r'''
const fs = require("node:fs");
const path = require("node:path");
const ts = require(process.argv[1]);
const root = path.resolve(process.argv[2]);
const modules = path.resolve(process.argv[3]);
const configPath = path.join(root, "tsconfig.json");
const configRead = ts.readConfigFile(configPath, ts.sys.readFile);
if (configRead.error) process.exit(21);
const config = configRead.config;
if (!config || config.compilerOptions?.noEmit !== true ||
    JSON.stringify(config.include) !== JSON.stringify(["src"]) || config.references) process.exit(22);
const parsed = ts.parseJsonConfigFileContent(config, ts.sys, root, undefined, configPath);
if (parsed.errors.length) process.exit(23);
const host = ts.createCompilerHost(parsed.options);
const tempNodeModules = [path.join(root, "node_modules"), path.join(path.dirname(root), "node_modules")];
function remap(input) {
  const absolute = path.resolve(input);
  for (const candidate of tempNodeModules) {
    const rel = path.relative(candidate, absolute);
    if (rel === "" || (!rel.startsWith(".." + path.sep) && rel !== ".." && !path.isAbsolute(rel)))
      return path.join(modules, rel);
  }
  return absolute;
}
let bytes = 0;
const dependencyCache = new Map();
const read = host.readFile.bind(host), exists = host.fileExists.bind(host);
host.readFile = input => {
  const mapped = remap(input);
  if (mapped === path.resolve(modules) || mapped.startsWith(path.resolve(modules) + path.sep)) {
    if (dependencyCache.has(mapped)) return dependencyCache.get(mapped);
    if (dependencyCache.size >= 12000) throw new Error("dependency file-count bound exceeded");
    const info = fs.lstatSync(mapped);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error("dependency is not a regular file");
    bytes += info.size;
    if (info.size > 16777216 || bytes > 536870912) throw new Error("dependency byte bound exceeded");
    const content = read(mapped);
    dependencyCache.set(mapped, content);
    return content;
  }
  return read(mapped);
};
host.fileExists = input => exists(remap(input));
const dir = host.directoryExists?.bind(host);
if (dir) host.directoryExists = input => { const p = remap(input); return dir(p); };
const dirs = host.getDirectories?.bind(host);
if (dirs) host.getDirectories = input => dirs(remap(input));
const realpath = host.realpath?.bind(host);
if (realpath) host.realpath = input => realpath(remap(input));
const program = ts.createProgram(parsed.fileNames, parsed.options, host);
const diagnostics = ts.getPreEmitDiagnostics(program);
if (diagnostics.length) {
  const text = ts.formatDiagnostics(diagnostics.slice(0, 40), {
    getCanonicalFileName: x => x, getCurrentDirectory: () => root, getNewLine: () => "\n"
  });
  process.stderr.write(text.slice(0, 12000));
  process.exit(1);
}
process.stdout.write("desktop TypeScript check passed\n");
'''


class FixedDesktopVerifier:
    """Type-check isolated baseline and candidate snapshots with the lock-pinned compiler."""

    def __init__(self, stable_root: Path, promoter: StablePromoter,
                 baseline_snapshot: Mapping[str, bytes | None] | None = None):
        self.stable_root = stable_root
        self.promoter = promoter
        self.baseline_snapshot = baseline_snapshot

    def _verify_snapshot(self, snapshot: Mapping[str, bytes | None], desktop: Path, modules: Path,
                         typescript: Path, compiler_module: Path, node: str, env: dict[str, str],
                         expected_version: str) -> bool:
        total = 0
        required = {"desktop/tsconfig.json", "desktop/package-lock.json"}
        for path, content in snapshot.items():
            supported_source = (path.startswith(("desktop/src/", "desktop/electron/", "desktop/launcher/", "desktop/scripts/"))
                                and PurePosixPath(path).suffix.lower() in
                                {".ts", ".tsx", ".js", ".mjs", ".mts", ".json"})
            if (path not in required and not supported_source) or content is None:
                return False
            relative = PurePosixPath(path).relative_to("desktop")
            target = desktop.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            total += len(content)
            if len(content) > _MAX_FILE_BYTES or total > _MAX_TOTAL_BYTES:
                return False
            target.write_bytes(content)
        if not required.issubset(snapshot):
            return False
        lock = json.loads(snapshot["desktop/package-lock.json"].decode("utf-8", "strict"))
        version = lock["packages"]["node_modules/typescript"]["version"]
        if type(version) is not str or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            return False
        if version != expected_version:
            return False
        try:
            result = subprocess.run([node, str(typescript), "--version"], cwd=desktop, env=env, shell=False,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
            if result.returncode != 0 or result.stdout.strip() != f"Version {version}".encode("ascii"):
                return False
            result = subprocess.run([node, "-e", _TSCHECK, str(compiler_module), str(desktop), str(modules)],
                                    cwd=desktop, env=env, shell=False, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=180, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and b"desktop TypeScript check passed" in result.stdout

    def __call__(self, snapshot: Mapping[str, bytes | None]) -> bool:
        try:
            temp = tempfile.TemporaryDirectory(prefix="preview-desktop-verify-")
            with temp:
                temp_root = Path(temp.name)
                modules = self.stable_root / "desktop" / "node_modules"
                typescript = modules / "typescript" / "bin" / "tsc"
                compiler_module = modules / "typescript" / "lib" / "typescript.js"
                if not modules.is_dir() or not typescript.is_file() or not compiler_module.is_file():
                    return False
                node = shutil.which("node")
                if not node:
                    return False
                env = {"PATH": os.path.dirname(node), "HOME": str(temp_root), "TMPDIR": str(temp_root),
                       "TEMP": str(temp_root), "TMP": str(temp_root), "CI": "1"}
                for key in ("SYSTEMROOT", "WINDIR", "PATHEXT"):
                    if key in os.environ:
                        env[key] = os.environ[key]
                candidate_lock = json.loads(snapshot["desktop/package-lock.json"].decode("utf-8", "strict"))
                version = candidate_lock["packages"]["node_modules/typescript"]["version"]
                if type(version) is not str or not re.fullmatch(r"\d+\.\d+\.\d+", version):
                    return False
                if self.baseline_snapshot is not None:
                    baseline_desktop = temp_root / "baseline" / "desktop"
                    if not self._verify_snapshot(self.baseline_snapshot, baseline_desktop, modules, typescript,
                                                 compiler_module, node, env, version):
                        return False
                candidate_desktop = temp_root / "candidate" / "desktop"
                return self._verify_snapshot(snapshot, candidate_desktop, modules, typescript,
                                             compiler_module, node, env, version)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
            return False


class _PreviewPromoter(StablePromoter):
    def _project_recorded(self, root: Path, head: str, changes: dict[str, tuple[bytes | None, bytes | None]]):
        projected = {}
        self._new_paths = set()
        for path, (base, after) in changes.items():
            if after is None:
                raise _Blocked("desktop preview deletions are not enabled; the shared recovery transaction preserves existing behavior")
            if base is None:
                tracked = self._git(root, "ls-tree", "-z", head, "--", path).split(b"\x00", 1)[0]
                if tracked:
                    raise _Blocked("recorded new-file target already exists in stable HEAD")
                self._new_paths.add(path)
                projected[path] = ("100644", after)
                continue
            mode, current = self._committed_blob(root, head, path)
            if base == after:
                continue
            result = self._merge(root, path, base, current, after)
            if result != current:
                projected[path] = (mode, result)
        return projected

    def _desktop_snapshot(self, root: Path, head: str, projected: dict[str, tuple[str, bytes]]):
        paths_raw = self._git(root, "ls-tree", "-r", "-z", "--full-tree", head, "--", "desktop")
        entries = {}
        seen_casefold = set()
        for record in paths_raw.split(b"\x00"):
            if not record:
                continue
            try:
                meta, raw_path = record.split(b"\t", 1)
                mode_raw, kind_raw, oid_raw = meta.split(b" ", 2)
                path = raw_path.decode("utf-8", "strict")
                mode, kind, oid = mode_raw.decode("ascii"), kind_raw.decode("ascii"), oid_raw.decode("ascii")
            except (ValueError, UnicodeDecodeError) as exc:
                raise _Blocked("desktop verifier tree contains malformed metadata") from exc
            if path not in {"desktop/tsconfig.json", "desktop/package-lock.json"} and not (
                    path.startswith(("desktop/src/", "desktop/electron/", "desktop/launcher/", "desktop/scripts/"))
                    and PurePosixPath(path).suffix.lower() in {".ts", ".tsx", ".js", ".mjs", ".mts", ".json"}):
                continue
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise _Blocked("desktop verifier input must contain regular files only")
            folded = path.casefold()
            if folded in seen_casefold:
                raise _Blocked("desktop verifier tree contains case-alias paths")
            seen_casefold.add(folded)
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid):
                raise _Blocked("desktop verifier tree contains an invalid object id")
            entries[path] = (mode, oid)
        if len(entries) + len(set(projected) - set(entries)) > _MAX_FILES:
            raise _Blocked("desktop verifier snapshot contains too many files")

        required_oids = sorted({oid for path, (_mode, oid) in entries.items() if path not in projected})
        blobs = {}
        if required_oids:
            request = b"".join(oid.encode("ascii") + b"\n" for oid in required_oids)
            response = self._git(root, "cat-file", "--batch", input_bytes=request)
            offset = 0
            total_blob_bytes = 0
            for requested_oid in required_oids:
                header_end = response.find(b"\n", offset)
                if header_end < 0:
                    raise _Blocked("desktop blob batch returned a truncated header")
                fields = response[offset:header_end].split(b" ")
                if len(fields) != 3 or fields[0].decode("ascii", "ignore") != requested_oid or fields[1] != b"blob":
                    raise _Blocked("desktop blob batch returned an unexpected object")
                try:
                    size = int(fields[2])
                except ValueError as exc:
                    raise _Blocked("desktop blob batch returned an invalid size") from exc
                offset = header_end + 1
                if size < 0 or size > _MAX_FILE_BYTES or offset + size >= len(response):
                    raise _Blocked("desktop blob batch exceeded its per-file or framing limit")
                data = response[offset:offset + size]
                if response[offset + size:offset + size + 1] != b"\n":
                    raise _Blocked("desktop blob batch returned malformed framing")
                offset += size + 1
                total_blob_bytes += size
                if total_blob_bytes > _MAX_TOTAL_BYTES:
                    raise _Blocked("desktop verifier snapshot exceeds its aggregate size limit")
                try:
                    data.decode("utf-8", "strict")
                except UnicodeDecodeError as exc:
                    raise _Blocked("desktop verifier source must be UTF-8 text") from exc
                blobs[requested_oid] = data
            if offset != len(response):
                raise _Blocked("desktop blob batch returned trailing data")

        snapshot: dict[str, bytes | None] = {}
        total = 0
        for path, (_mode, oid) in entries.items():
            data = projected[path][1] if path in projected else blobs[oid]
            total += len(data)
            if total > _MAX_TOTAL_BYTES:
                raise _Blocked("desktop verifier snapshot exceeds its aggregate size limit")
            snapshot[path] = data
        for path, (_mode, content) in projected.items():
            if path not in snapshot:
                total += len(content)
                if total > _MAX_TOTAL_BYTES:
                    raise _Blocked("desktop verifier snapshot exceeds its aggregate size limit")
                snapshot[path] = content
            else:
                total += len(content) - len(snapshot[path] or b"")
                if total > _MAX_TOTAL_BYTES:
                    raise _Blocked("desktop verifier snapshot exceeds its aggregate size limit")
                snapshot[path] = content
        return snapshot



def _summary(projected: Mapping[str, tuple[str, bytes]], stable_contents: Mapping[str, bytes],
            added_paths: set[str] | None = None) -> str:
    chunks = []
    added_paths = added_paths or set()
    for path in sorted(projected):
        before = stable_contents[path].decode("utf-8", "strict").splitlines(keepends=True)
        after = projected[path][1].decode("utf-8", "strict").splitlines(keepends=True)
        old_name = "/dev/null" if path in added_paths else "stable/" + path
        chunks.extend(difflib.unified_diff(before, after, fromfile=old_name,
                                           tofile="candidate/" + path, n=3, lineterm="\n"))
    summary = "".join(chunks)
    if not summary or len(summary.encode("utf-8")) > _MAX_SUMMARY:
        raise _Blocked("exact approval diff is empty or exceeds the display bound")
    return summary


def promote_preview(
    stable_root: Path,
    changes: dict[str, tuple[bytes | None, bytes | None]],
    *,
    verify: Callable[[Mapping[str, bytes | None]], bool | object] | None = None,
    approve: Callable[[str], bool],
    cancelled: Callable[[], bool],
) -> dict[str, str | None]:
    """Verify, approve, then transactionally promote an exact desktop source delta.

    ``changes`` binds each path to the recorded full-file before/after bytes. The
    before bytes are the three-way merge base and may include sandbox-only dirt.
    """
    result = {"status": "failed", "detail": "promotion failed", "commit": None}
    try:
        if not callable(approve) or not callable(cancelled):
            raise _Blocked("approve and cancelled must be callable")
        if type(changes) is not dict or not changes or len(changes) > _MAX_CHANGED_FILES:
            raise _Blocked("changes must be a non-empty bounded path mapping")
        normalized = {}
        casefolded = set()
        guard_model_paths(changes.keys(), operation="promote preview candidate")
        total = 0
        for path, pair in changes.items():
            if not _valid_path(path) or type(pair) is not tuple or len(pair) != 2:
                raise _Blocked("preview includes an unsupported path or delta shape")
            folded = path.casefold()
            if folded in casefolded:
                raise _Blocked("preview paths contain a case-alias collision")
            casefolded.add(folded)
            before, after = pair
            for content in pair:
                if content is not None:
                    if not isinstance(content, bytes) or len(content) > _MAX_FILE_BYTES:
                        raise _Blocked("preview content must be bounded bytes or None")
                    try:
                        content.decode("utf-8", "strict")
                    except UnicodeDecodeError as exc:
                        raise _Blocked("desktop preview content must be UTF-8 text") from exc
                    total += len(content)
            normalized[path] = (before, after)
        if total > _MAX_TOTAL_BYTES:
            raise _Blocked("preview delta exceeds its aggregate size limit")
        promoter = _PreviewPromoter(Path(stable_root), policy=None)
        root = promoter._root()
        _, expected_branch, _ = promoter._stable_state(root)
        head, branch, git_dir = promoter._stable_state(root)
        if branch != expected_branch:
            raise _Blocked("stable branch changed during preview promotion")
        if any(git_dir.glob("stable-promote-recovery-*/journal.json")):
            raise _Blocked("stable promotion has unresolved recovery material")
        projected = promoter._project_recorded(root, head, normalized)
        if not projected:
            return {"status": "no_change", "detail": "recorded preview delta is already present", "commit": None}
        additions = tuple(sorted(getattr(promoter, "_new_paths", ())))
        snapshot = promoter._snapshot(root, git_dir, head, branch, tuple(sorted(projected)), allow_missing=additions)
        dirty = promoter._working_projection(root, head, projected, snapshot["working"], allow_missing=additions)
        candidate = promoter._desktop_snapshot(root, head, projected)
        verifier = verify if verify is not None else FixedDesktopVerifier(
            root, promoter, baseline_snapshot=promoter._desktop_snapshot(root, head, {}))
        if cancelled():
            raise _Cancelled()
        try:
            verification = verifier(MappingProxyType(dict(candidate)))
        except Exception as exc:
            return {"status": "failed", "detail": "desktop verification failed: " + promoter._safe_detail(exc), "commit": None}
        passed = verification if type(verification) is bool else getattr(verification, "passed", False)
        if passed is not True:
            return {"status": "failed", "detail": "fixed desktop verification did not pass", "commit": None}
        if cancelled():
            raise _Cancelled()
        stable_contents = {}
        for path in projected:
            try:
                stable_contents[path] = promoter._committed_blob(root, head, path)[1]
            except _Blocked:
                if path not in additions:
                    raise
                stable_contents[path] = b""
        approval_text = _summary(projected, stable_contents, set(additions))
        try:
            approved = approve(approval_text)
        except Exception as exc:
            return {"status": "blocked", "detail": "approval callback failed: " + promoter._safe_detail(exc), "commit": None}
        if approved is not True:
            return {"status": "blocked", "detail": "exact preview promotion was not approved", "commit": None}
        if cancelled():
            raise _Cancelled()
        commit = promoter._commit_if_current(root, git_dir, head, branch, projected, dirty, snapshot, cancelled)
        return {"status": "promoted", "detail": "verified exact desktop preview delta promoted", "commit": commit}
    except _Cancelled:
        return {"status": "blocked", "detail": "promotion cancelled", "commit": None}
    except _Drift as exc:
        return {"status": "blocked", "detail": StablePromoter._safe_detail(exc), "commit": None}
    except _Blocked as exc:
        return {"status": "blocked", "detail": StablePromoter._safe_detail(exc), "commit": None}
    except Exception as exc:
        return {"status": "failed", "detail": StablePromoter._safe_detail(exc), "commit": None}
