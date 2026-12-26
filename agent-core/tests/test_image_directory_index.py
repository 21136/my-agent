from __future__ import annotations

import os
from pathlib import Path

import pytest

from image_directory_index import DirectoryIndex


def test_unchanged_directory_reuses_snapshot_without_scandir(tmp_path, monkeypatch):
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.png").write_bytes(b"a")
    index = DirectoryIndex()
    first, reused = index.list_directory(folder)
    assert not reused and [entry.name for entry in first] == ["a.png"]

    def forbidden(_path):
        raise AssertionError("unchanged directory was enumerated again")

    monkeypatch.setattr(os, "scandir", forbidden)
    second, reused = index.list_directory(folder)
    assert reused and second == first


def test_addition_and_deletion_invalidate_directory_snapshot(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.png").write_bytes(b"a")
    index = DirectoryIndex()
    index.list_directory(folder)

    (folder / "b.png").write_bytes(b"b")
    added, reused = index.list_directory(folder)
    assert not reused and {entry.name for entry in added} == {"a.png", "b.png"}

    (folder / "a.png").unlink()
    deleted, reused = index.list_directory(folder)
    assert not reused and [entry.name for entry in deleted] == ["b.png"]


def test_child_metadata_change_invalidates_even_if_parent_time_is_unchanged(tmp_path, monkeypatch):
    folder = tmp_path / "folder"
    folder.mkdir()
    image = folder / "a.png"
    image.write_bytes(b"a")
    index = DirectoryIndex()
    index.list_directory(folder)
    before = folder.stat()

    image.write_bytes(b"changed-size")
    os.utime(folder, ns=(before.st_atime_ns, before.st_mtime_ns))
    changed, reused = index.list_directory(folder)
    assert not reused and changed[0].size == len(b"changed-size")


def test_lru_and_entry_limits_remain_bounded(tmp_path):
    index = DirectoryIndex(max_directories=2, max_entries=3)
    folders = []
    for number in range(4):
        folder = tmp_path / str(number)
        folder.mkdir()
        (folder / "a.png").write_bytes(b"a")
        folders.append(folder)

    for folder in folders:
        index.list_directory(folder)
        assert index.cached_directories <= 2
        assert index.cached_entries <= 3

    tiny = DirectoryIndex(max_directories=4, max_entries=1)
    (folders[0] / "b.png").write_bytes(b"b")
    tiny.list_directory(folders[0])
    assert tiny.cached_directories == 0
    assert tiny.cached_entries == 0


def test_symlink_entry_is_indexed_without_following_it(tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    folder = tmp_path / "folder"
    folder.mkdir()
    link = folder / "linked.png"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    entries, reused = DirectoryIndex().list_directory(folder)
    assert not reused and len(entries) == 1
    assert entries[0].is_symlink
    assert entries[0].size == 0
