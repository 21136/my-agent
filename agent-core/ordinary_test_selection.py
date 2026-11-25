"""Deterministic, bounded selection of focused Python test files."""

from __future__ import annotations

import re
import stat
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Iterable

_MAX_CHANGED_PATHS = 256
_MAX_SELECTED_TESTS = 32
_MAX_CANDIDATES_PER_SOURCE = 96
_MAX_SOURCE_DEPTH = 24
_REPARSE_POINT = 0x400
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def choose_python_test_files(root: Path, changed_paths: Iterable[str]) -> tuple[str, ...]:
    """Return safe, root-relative Python test paths related to changed paths.

    Explicit test files are included; source files map only to exact
    conventional test names and layouts. No test discovery by keyword,
    execution, or repository-wide fallback is performed.
    """
    try:
        resolved_root = Path(root).resolve(strict=True)
        if not resolved_root.is_dir():
            return ()
    except (OSError, RuntimeError, TypeError, ValueError):
        return ()

    selected: set[str] = set()
    try:
        changed = {
            path
            for raw_path in islice(iter(changed_paths), _MAX_CHANGED_PATHS)
            if (path := _normalize_relative_path(raw_path)) is not None
            and path.suffix.lower() == ".py"
        }
        for normalized in sorted(changed, key=lambda path: path.as_posix()):
            if _is_test_filename(normalized.name):
                if _safe_regular_file(resolved_root, normalized):
                    selected.add(normalized.as_posix())
            else:
                for candidate_group in _source_test_candidate_groups(normalized):
                    matches = [
                        candidate
                        for candidate in candidate_group
                        if _safe_regular_file(resolved_root, candidate)
                    ]
                    if matches:
                        if len(matches) == 1:
                            selected.add(matches[0].as_posix())
                        # If tied exact conventions exist, do not guess.
                        break
    except (OSError, RuntimeError, TypeError, ValueError):
        # Invalid or hostile iterables should not turn verification into a run.
        pass

    return tuple(sorted(selected)[:_MAX_SELECTED_TESTS])


def _normalize_relative_path(raw_path: object) -> PurePosixPath | None:
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        return None
    value = raw_path.replace("\\", "/")
    if value.startswith("/") or _DRIVE_PREFIX.match(value):
        return None
    path = PurePosixPath(value)
    if not path.parts or any(part in ("", ".", "..") for part in path.parts):
        return None
    if any(":" in part for part in path.parts):
        return None
    return path


def _is_test_filename(filename: str) -> bool:
    return (filename.startswith("test_") and filename.endswith(".py")) or filename.endswith(
        "_test.py"
    )


def _source_test_candidate_groups(
    source: PurePosixPath,
) -> tuple[tuple[PurePosixPath, ...], ...]:
    stem = source.stem
    names = (f"test_{stem}.py", f"{stem}_test.py")
    parent = source.parent
    groups: list[tuple[PurePosixPath, ...]] = []

    # At each specificity level, tied candidates are ambiguous and skipped.
    groups.append(tuple(parent / name for name in names))

    parent_parts = parent.parts
    depth = min(len(parent_parts), _MAX_SOURCE_DEPTH)
    for offset in range(depth):
        ancestor = PurePosixPath(*parent_parts[: len(parent_parts) - offset])
        groups.append(tuple(ancestor / "tests" / name for name in names))
        groups.append(tuple(ancestor / "test" / name for name in names))

    # Mirrored test trees: tests/<source-relative-directory>/test_<module>.py.
    groups.append(
        tuple(PurePosixPath("tests") / parent / name for name in names)
    )
    groups.append(tuple(PurePosixPath("test") / parent / name for name in names))

    # A root-level fallback is safe only for root-level source files; for nested
    # sources it could select an unrelated same-named module's test.
    if parent == PurePosixPath("."):
        groups.append(tuple(PurePosixPath("tests") / name for name in names))
        groups.append(tuple(PurePosixPath("test") / name for name in names))

    return tuple(groups[:_MAX_CANDIDATES_PER_SOURCE])


def _safe_regular_file(root: Path, relative: PurePosixPath) -> bool:
    """Reject symlinks/reparse points in every component and enforce containment."""
    current = root
    try:
        for index, part in enumerate(relative.parts):
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
            ):
                return False
            if index < len(relative.parts) - 1 and not stat.S_ISDIR(info.st_mode):
                return False
        if not stat.S_ISREG(info.st_mode):
            return False
        resolved = current.resolve(strict=True)
        return resolved == root or root in resolved.parents
    except (OSError, RuntimeError, ValueError):
        return False
