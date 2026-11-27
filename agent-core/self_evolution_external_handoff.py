"""Explicit, immutable-ref handoff for narrowly scoped external Python commits."""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import unicodedata
from typing import Callable, Mapping

from self_evolution_stable_promote import (
    StablePromoter,
    _Blocked,
    _Cancelled,
    _Drift,
)

_REF_PREFIX = "refs/my-agent/handoff/"
_MAX_FILES = 64
_MAX_CANDIDATES = 128
_MAX_FILE_BYTES = 1 * 1024 * 1024
_MAX_TOTAL_BYTES = 4 * 1024 * 1024
_MAX_APPROVAL_BYTES = 2 * 1024 * 1024
_MAX_TITLE_BYTES = 240
_MAX_DIAGNOSTIC_BYTES = 512
EXTERNAL_HANDOFF_REVIEW_PREFIX = "MY_AGENT_EXTERNAL_HANDOFF_REVIEW_V1\n"
_SHA_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SOURCE_PATH = re.compile(r"agent-core/[A-Za-z0-9_][A-Za-z0-9_.-]*\.py\Z")
_TEST_PATH = re.compile(r"agent-core/tests/test_[A-Za-z0-9_][A-Za-z0-9_.-]*\.py\Z")
_BLOCKED_NAMES = {
    "__init__.py", "conftest.py", "sitecustomize.py", "usercustomize.py",
    "test_host_handoff_compile.py",
}


@dataclass(frozen=True, slots=True)
class SafeCandidate:
    commit: str
    title: str


@dataclass(frozen=True, slots=True)
class ExternalHandoffResult:
    status: str
    detail: str
    commit: str | None = None
    retain_review: bool = False


def _promoter(root: Path) -> StablePromoter:
    # Reuse StablePromoter's bounded Git runner and protected transaction helpers.
    return StablePromoter(root, policy=None)


def _git(promoter: StablePromoter, root: Path, *args: str, check: bool = True) -> bytes:
    return promoter._git(root, *args, check=check)


def _reject_invisible(text: str, *, allow_lines: bool) -> None:
    for index, char in enumerate(text):
        if char == "\r" and (index + 1 >= len(text) or text[index + 1] != "\n"):
            raise _Blocked("candidate text contains a bare carriage return")
        category = unicodedata.category(char)
        if char == "\t" and allow_lines:
            continue
        if char in "\r\n" and allow_lines:
            continue
        if category in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}:
            raise _Blocked("candidate text contains control or invisible characters")
        codepoint = ord(char)
        if 0xFE00 <= codepoint <= 0xFE0F or 0xE0100 <= codepoint <= 0xE01EF:
            raise _Blocked("candidate text contains invisible variation selectors")


def _valid_path(path: str) -> bool:
    if not isinstance(path, str) or "\\" in path or "\x00" in path:
        return False
    if not (_SOURCE_PATH.fullmatch(path) or _TEST_PATH.fullmatch(path)):
        return False
    name = PurePosixPath(path).name
    if name in _BLOCKED_NAMES:
        return False
    stem = name.split(".", 1)[0].casefold()
    return stem not in {"con", "prn", "aux", "nul", "conin$", "conout$",
                        *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def _commit_oid(promoter: StablePromoter, root: Path, commit: object) -> str:
    if not isinstance(commit, str) or not _SHA_RE.fullmatch(commit):
        raise _Blocked("candidate must be named by a full lowercase commit ID")
    resolved = _git(promoter, root, "rev-parse", "--verify", f"{commit}^{{commit}}").decode("ascii", "strict").strip()
    if resolved != commit:
        raise _Blocked("candidate ID does not resolve to the same full commit")
    return resolved


def _title(promoter: StablePromoter, root: Path, commit: str) -> str:
    raw = _git(promoter, root, "show", "-s", "--format=%s", commit)
    try:
        title = raw.decode("utf-8", "strict")
        if title.endswith("\n"):
            title = title[:-1]
    except UnicodeDecodeError as exc:
        raise _Blocked("candidate title is not plain UTF-8") from exc
    return _checked_title(title)


def _checked_title(title: str) -> str:
    if not title or len(title.encode("utf-8")) > _MAX_TITLE_BYTES or "\n" in title or "\r" in title:
        raise _Blocked("candidate title is empty or exceeds the safe display bound")
    _reject_invisible(title, allow_lines=False)
    return title


def _named_candidate(promoter: StablePromoter, root: Path, commit: object) -> SafeCandidate:
    oid = _commit_oid(promoter, root, commit)
    ref = _REF_PREFIX + oid
    target = _git(promoter, root, "show-ref", "--verify", "--hash", ref, check=False).decode("ascii", "strict").strip()
    if target != oid:
        raise _Blocked("candidate has no matching immutable local handoff ref")
    if _git(promoter, root, "cat-file", "-t", oid).strip() != b"commit":
        raise _Blocked("handoff ref does not name a commit")
    return SafeCandidate(oid, _title(promoter, root, oid))


def _validate_commit(promoter: StablePromoter, root: Path, commit: str, stable_head: str | None = None):
    lines = _git(promoter, root, "rev-list", "--parents", "-n", "1", commit).decode("ascii", "strict").split()
    if len(lines) != 2 or lines[0] != commit:
        raise _Blocked("external handoff must be one non-merge commit")
    parent = lines[1]
    if stable_head is not None:
        try:
            _git(promoter, root, "merge-base", "--is-ancestor", parent, stable_head)
        except Exception as exc:
            raise _Blocked("candidate parent is not an ancestor of local stable HEAD") from exc
    title = _title(promoter, root, commit)
    raw = _git(promoter, root, "diff-tree", "--no-commit-id", "--name-status", "-r", "-z",
               "--no-renames", parent, commit)
    fields = raw.split(b"\x00")
    changes = []
    while fields and fields[-1] == b"":
        fields.pop()
    if len(fields) % 2:
        raise _Blocked("candidate diff metadata is malformed")
    if len(fields) // 2 > _MAX_FILES:
        raise _Blocked("candidate changes too many files")
    seen: set[str] = set()
    total = 0
    for index in range(0, len(fields), 2):
        try:
            status = fields[index].decode("ascii", "strict")
            path = fields[index + 1].decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise _Blocked("candidate diff metadata is not plain UTF-8") from exc
        if status not in {"A", "M"} or not _valid_path(path):
            raise _Blocked("candidate may only add or modify scoped ordinary Python files")
        if path.casefold() in seen:
            raise _Blocked("candidate contains duplicate or case-alias paths")
        seen.add(path.casefold())
        old = _tree_entry(promoter, root, parent, path) if status == "M" else None
        new = _tree_entry(promoter, root, commit, path)
        if status == "M" and old is None:
            raise _Blocked("modified candidate path is absent from its parent")
        if new is None or new[0] != "100644" or (old is not None and old[0] != "100644"):
            raise _Blocked("candidate files must be normal non-executable regular files")
        for blob in (old[1] if old else b"", new[1]):
            if len(blob) > _MAX_FILE_BYTES:
                raise _Blocked("candidate file exceeds the per-file size bound")
            try:
                text = blob.decode("utf-8", "strict")
            except UnicodeDecodeError as exc:
                raise _Blocked("candidate files must be plain UTF-8") from exc
            _reject_invisible(text, allow_lines=True)
            if any(char == "\r" and (index + 1 >= len(text) or text[index + 1] != "\n")
                   for index, char in enumerate(text)):
                raise _Blocked("candidate files may not contain bare carriage returns")
            total += len(blob)
        if total > _MAX_TOTAL_BYTES:
            raise _Blocked("candidate files exceed the aggregate size bound")
        changes.append((status, path, old[1] if old else None, new[1]))
    if not changes:
        raise _Blocked("external handoff commit has no file changes")
    return parent, title, changes


def _tree_entry(promoter: StablePromoter, root: Path, commit: str, path: str):
    output = _git(promoter, root, "ls-tree", "-z", commit, "--", path)
    records = [item for item in output.split(b"\x00") if item]
    if not records:
        return None
    if len(records) != 1:
        raise _Blocked("candidate tree contains ambiguous path metadata")
    try:
        meta, found = records[0].split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii", "strict").split(" ")
        found_path = found.decode("utf-8", "strict")
    except (ValueError, UnicodeDecodeError) as exc:
        raise _Blocked("candidate tree metadata is malformed") from exc
    if found_path != path or kind != "blob":
        raise _Blocked("candidate tree entry is not a regular blob")
    data = _git(promoter, root, "cat-file", "blob", oid)
    return mode, data


def _file_diff(path: str, operation: str, before: bytes | None, after: bytes) -> str:
    old_lines = (before or b"").decode("utf-8", "strict").splitlines(keepends=True)
    new_lines = after.decode("utf-8", "strict").splitlines(keepends=True)
    parts = difflib.unified_diff(
        old_lines, new_lines,
        fromfile="/dev/null" if operation == "added" else f"a/{path}",
        tofile=f"b/{path}", n=3, lineterm="\n",
    )
    output: list[str] = []
    for line in parts:
        if line.endswith("\n"):
            output.append(line)
        else:
            output.extend((line + "\n", "\\ No newline at end of file\n"))
    result = "".join(output)
    if not result:
        raise _Blocked("candidate projection has no displayable diff")
    _reject_invisible(result, allow_lines=True)
    return result


def _review_document(
    commit: str,
    title: str,
    files: Mapping[str, tuple[str, bytes | None, bytes]],
) -> str:
    _checked_title(title)
    if not _SHA_RE.fullmatch(commit) or not files or len(files) > _MAX_FILES:
        raise _Blocked("external review identity or file set is invalid")
    rows = []
    for path in sorted(files):
        operation, before, after = files[path]
        if not _valid_path(path) or operation not in {"added", "modified"}:
            raise _Blocked("external review contains an unsupported file")
        if (operation == "added") != (before is None):
            raise _Blocked("external review operation does not match its trusted projection")
        rows.append({"path": path, "operation": operation,
                     "diff": _file_diff(path, operation, before, after)})
    payload = {"commit": commit, "title": title, "check": "isolated_syntax_only", "files": rows}
    document = EXTERNAL_HANDOFF_REVIEW_PREFIX + json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    )
    if len(document.encode("utf-8")) > _MAX_APPROVAL_BYTES:
        raise _Blocked("exact approval diff exceeds the display bound")
    return document


def _review_files(projected: Mapping[str, tuple[str, bytes]], baseline: Mapping[str, bytes]):
    return {
        path: ("modified" if path in baseline else "added", baseline.get(path), content)
        for path, (_mode, content) in projected.items()
    }


def _safe_diagnostic(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    safe = []
    for char in text:
        category = unicodedata.category(char)
        if category.startswith("C") or category in {"Zl", "Zp"}:
            safe.append(" ")
        else:
            safe.append(char)
    compact = " ".join("".join(safe).split())
    encoded = compact.encode("utf-8")
    if len(encoded) > _MAX_DIAGNOSTIC_BYTES:
        compact = encoded[:_MAX_DIAGNOSTIC_BYTES].decode("utf-8", "ignore")
    return compact or "isolated syntax check passed"


def list_external_candidates(stable_root: str | os.PathLike[str]) -> tuple[SafeCandidate, ...]:
    promoter = _promoter(Path(stable_root))
    try:
        root = promoter._root()
        head, _branch, _git_dir = promoter._stable_state(root)
        output = _git(promoter, root, "for-each-ref", "--count", str(_MAX_CANDIDATES + 1),
                      "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(subject)", _REF_PREFIX[:-1])
        rows = [row for row in output.splitlines() if row]
        if len(rows) > _MAX_CANDIDATES:
            raise _Blocked("handoff ref count exceeds the bounded listing limit")
        candidates = []
        for row in rows:
            if not row:
                continue
            try:
                raw_ref, raw_oid, raw_type, raw_title = row.split(b"\x00", 3)
                ref = raw_ref.decode("ascii", "strict")
                oid = raw_oid.decode("ascii", "strict")
                object_type = raw_type.decode("ascii", "strict")
                title = _checked_title(raw_title.decode("utf-8", "strict"))
            except (ValueError, UnicodeDecodeError, _Blocked):
                continue
            if not _SHA_RE.fullmatch(oid) or ref != _REF_PREFIX + oid or object_type != "commit":
                continue
            candidates.append(SafeCandidate(oid, title))
        return tuple(sorted(candidates, key=lambda item: (item.title.casefold(), item.commit)))
    except Exception as exc:
        raise ValueError(StablePromoter._safe_detail(exc)) from exc


def pin_external_candidate(stable_root: str | os.PathLike[str], commit: str) -> SafeCandidate:
    promoter = _promoter(Path(stable_root))
    try:
        root = promoter._root()
        head, _branch, _git_dir = promoter._stable_state(root)
        oid = _commit_oid(promoter, root, commit)
        candidate = SafeCandidate(oid, _title(promoter, root, oid))
        _validate_commit(promoter, root, oid, head)
        ref = _REF_PREFIX + oid
        existing = _git(promoter, root, "show-ref", "--verify", "--hash", ref, check=False).decode("ascii", "strict").strip()
        if existing:
            if existing != oid:
                raise _Blocked("handoff ref already exists with a different target")
            return candidate
        _git(promoter, root, "update-ref", ref, oid, "")
        return candidate
    except Exception as exc:
        raise ValueError(StablePromoter._safe_detail(exc)) from exc


def promote_external_candidate(
    stable_root: str | os.PathLike[str],
    full_commit: str,
    *,
    image: str,
    approve: Callable[[str], object],
    cancelled: Callable[[], bool],
    _verifier: Callable[..., object] | None = None,
) -> ExternalHandoffResult:
    promoter = _promoter(Path(stable_root))
    try:
        root = promoter._root()
        head, branch, git_dir = promoter._stable_state(root)
        if any(git_dir.glob("stable-promote-recovery-*/journal.json")):
            raise _Blocked("stable checkout has unresolved promotion recovery material")
        candidate = _named_candidate(promoter, root, full_commit)
        parent, title, changes = _validate_commit(promoter, root, candidate.commit, head)
        if title != candidate.title:
            raise _Blocked("candidate title changed after handoff pinning")
        projected: dict[str, tuple[str, bytes]] = {}
        baseline: dict[str, bytes] = {}
        additions: list[str] = []
        for status, path, base, candidate_bytes in changes:
            if status == "A":
                existing = _tree_entry(promoter, root, head, path)
                if existing is not None:
                    existing_mode, existing_bytes = existing
                    if existing_mode == "100644" and existing_bytes == candidate_bytes:
                        continue
                    raise _Blocked(f"new candidate path already exists in stable history: {path}")
                projected[path] = ("100644", candidate_bytes)
                additions.append(path)
                continue
            stable_mode, stable_bytes = promoter._committed_blob(root, head, path)
            source_mode = _tree_entry(promoter, root, candidate.commit, path)[0]
            if stable_mode != source_mode:
                raise _Blocked(f"stable file mode conflicts with candidate: {path}")
            baseline[path] = stable_bytes
            combined = promoter._merge(root, path, base or b"", stable_bytes, candidate_bytes)
            if combined != stable_bytes:
                projected[path] = (stable_mode, combined)
        if not projected:
            return ExternalHandoffResult("no_change", "candidate changes are already present on stable")
        baseline = {path: content for path, content in baseline.items() if path in projected}
        total = sum(len(content) for _mode, content in projected.values())
        if total > _MAX_TOTAL_BYTES:
            raise _Blocked("projected handoff exceeds the aggregate size bound")
        snapshot = promoter._snapshot(root, git_dir, head, branch, tuple(sorted(projected)),
                                      allow_missing=tuple(sorted(additions)))
        dirty = promoter._working_projection(root, head, projected, snapshot["working"],
                                             allow_missing=tuple(sorted(additions)))
        if cancelled is None or not callable(cancelled) or cancelled():
            raise _Cancelled()
        if _verifier is None:
            from self_evolution_external_verify import verify_external_projection
            verifier = verify_external_projection
        else:
            verifier = _verifier
        try:
            verification = verifier(image, baseline, {path: content for path, (_mode, content) in projected.items()},
                                    cancelled=cancelled)
        except Exception as exc:
            return ExternalHandoffResult("failed", "isolated syntax verification failed: " + _safe_diagnostic(exc))
        if getattr(verification, "passed", False) is not True:
            return ExternalHandoffResult("failed", "isolated syntax verification did not pass: " +
                                         _safe_diagnostic(getattr(verification, "summary", "verification failed")))
        if cancelled():
            raise _Cancelled()
        verification_detail = _safe_diagnostic(getattr(verification, "summary", "isolated syntax check passed"))
        approval_text = _review_document(candidate.commit, title, _review_files(projected, baseline))
        if not callable(approve):
            raise _Blocked("final approval callback is unavailable")
        try:
            approved = approve(approval_text)
        except Exception as exc:
            return ExternalHandoffResult("blocked", "final approval was not completed: " + _safe_diagnostic(exc))
        if approved is not True:
            return ExternalHandoffResult("blocked", "exact projected diff was not approved")
        if cancelled():
            raise _Cancelled()
        # The ref is the authority, not a remembered SHA alone; recheck after user interaction.
        _named_candidate(promoter, root, candidate.commit)
        stable_commit = promoter._commit_if_current(root, git_dir, head, branch, projected, dirty, snapshot, cancelled)
        return ExternalHandoffResult("promoted", "verified external handoff promoted", stable_commit)
    except _Cancelled:
        return ExternalHandoffResult("blocked", "external handoff cancelled")
    except _Drift as exc:
        return ExternalHandoffResult("blocked", StablePromoter._safe_detail(exc), retain_review=True)
    except _Blocked as exc:
        return ExternalHandoffResult("blocked", StablePromoter._safe_detail(exc))
    except Exception as exc:
        return ExternalHandoffResult("failed", StablePromoter._safe_detail(exc))
