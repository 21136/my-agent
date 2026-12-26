"""Small process-local cache for safe, incremental directory enumeration."""
from __future__ import annotations

import os
import stat
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    name: str
    mode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    device: int
    inode: int

    @property
    def is_symlink(self) -> bool:
        return stat.S_ISLNK(self.mode)

    @property
    def is_directory(self) -> bool:
        return stat.S_ISDIR(self.mode)

    @property
    def is_regular_file(self) -> bool:
        return stat.S_ISREG(self.mode)

    @classmethod
    def from_stat(cls, name: str, info: os.stat_result) -> "DirectoryEntry":
        return cls(name, info.st_mode, info.st_size, info.st_mtime_ns,
                   info.st_ctime_ns, info.st_dev, info.st_ino)


@dataclass(frozen=True, slots=True)
class _DirectorySnapshot:
    signature: tuple[int, int, int, int, int]
    entries: tuple[DirectoryEntry, ...]


def _directory_signature(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_mode


def _entry_matches(current: DirectoryEntry, cached: DirectoryEntry) -> bool:
    if current.name != cached.name or current.mode != cached.mode:
        return False
    if (current.size, current.mtime_ns, current.ctime_ns) != (cached.size, cached.mtime_ns, cached.ctime_ns):
        return False
    # Windows DirEntry.stat may omit stable file IDs; use them only when both
    # observations provide IDs. Size and timestamps still detect normal changes.
    return not (current.device and cached.device and
                (current.device, current.inode) != (cached.device, cached.inode))


class DirectoryIndex:
    """LRU directory snapshots; unchanged directories avoid scandir enumeration.

    Directory metadata detects additions and removals. Cached child metadata detects
    file changes even where the filesystem does not update the parent directory time.
    """

    def __init__(self, max_directories: int = 128, max_entries: int = 20_000) -> None:
        if max_directories < 1 or max_entries < 1:
            raise ValueError("directory index bounds must be positive")
        self.max_directories = max_directories
        self.max_entries = max_entries
        self._cache: OrderedDict[str, _DirectorySnapshot] = OrderedDict()
        self._entry_count = 0
        self._lock = threading.RLock()

    @staticmethod
    def _key(directory: Path) -> str:
        return os.path.normcase(str(directory.resolve(strict=True)))

    @staticmethod
    def _matches(directory: Path, snapshot: _DirectorySnapshot) -> bool:
        try:
            info = directory.stat(follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or _directory_signature(info) != snapshot.signature:
                return False
            for cached in snapshot.entries:
                child = directory / cached.name
                current = child.stat(follow_symlinks=False)
                if not _entry_matches(DirectoryEntry.from_stat(cached.name, current), cached):
                    return False
            return True
        except OSError:
            return False

    def list_directory(self, directory: Path) -> tuple[tuple[DirectoryEntry, ...], bool]:
        """Return entries and whether the cached snapshot was reused."""
        key = self._key(directory)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None and self._matches(directory, cached):
                self._cache.move_to_end(key)
                return cached.entries, True

            entries: list[DirectoryEntry] = []
            with os.scandir(directory) as iterator:
                for item in iterator:
                    try:
                        entries.append(DirectoryEntry.from_stat(item.name, item.stat(follow_symlinks=False)))
                    except OSError:
                        # Omit raced-away entries. A later request will observe the
                        # changed directory signature or will enumerate it again.
                        continue
            signature = _directory_signature(directory.stat(follow_symlinks=False))
            snapshot = _DirectorySnapshot(signature, tuple(entries))
            old = self._cache.pop(key, None)
            if old is not None:
                self._entry_count -= len(old.entries)
            if len(snapshot.entries) <= self.max_entries:
                self._cache[key] = snapshot
                self._entry_count += len(snapshot.entries)
                while (len(self._cache) > self.max_directories or
                       self._entry_count > self.max_entries):
                    _, evicted = self._cache.popitem(last=False)
                    self._entry_count -= len(evicted.entries)
            return snapshot.entries, False

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._entry_count = 0

    @property
    def cached_directories(self) -> int:
        with self._lock:
            return len(self._cache)

    @property
    def cached_entries(self) -> int:
        with self._lock:
            return self._entry_count


IMAGE_DIRECTORY_INDEX = DirectoryIndex()

