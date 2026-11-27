from __future__ import annotations

import os
import stat
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from host_tools import run_host_copy_move
from tests.isolation_helpers import temporary_agent_paths


class HostCopyMoveReliabilityTests(unittest.TestCase):
    def _roots(self, paths: object, base: Path, *, source_write: bool = True):
        source_root = base / "source"
        dest_root = base / "dest"
        source_root.mkdir()
        dest_root.mkdir()
        config = empty_host_scope()
        add_host_root(paths, config, host_id="src", directory=source_root,
                      label="source", read=True, write=source_write)
        add_host_root(paths, config, host_id="dst", directory=dest_root,
                      label="destination", read=True, write=True)
        save_host_scope(paths, config)
        return source_root, dest_root

    def test_move_requires_write_authorization_for_source_root(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-auth-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp), source_write=False)
            source = source_root / "file.txt"
            source.write_text("keep", encoding="utf-8")

            copied = run_host_copy_move(
                {"operation": "copy", "source": "host:src/file.txt", "dest": "host:dst/file.txt"},
                paths=paths,
            )
            self.assertTrue(copied["ok"], copied)
            (dest_root / "file.txt").unlink()

            result = run_host_copy_move(
                {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt"},
                paths=paths,
            )

            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "permission_denied")
            self.assertTrue(source.is_file())
            self.assertFalse((dest_root / "file.txt").exists())

    def test_cross_device_readonly_source_cleanup_failure_reports_partial_without_cleanup(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-readonly-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "locked.txt"
            destination = dest_root / "locked.txt"
            source.write_text("preserve both copies", encoding="utf-8")
            source.chmod(stat.S_IREAD)
            real_unlink = Path.unlink

            def deny_readonly_source(path: Path, *args, **kwargs):
                if path == source and not (path.stat().st_mode & stat.S_IWRITE):
                    raise PermissionError(13, "Access is denied", str(path))
                return real_unlink(path, *args, **kwargs)

            with mock.patch("host_tools._same_filesystem", return_value=False), \
                 mock.patch.object(Path, "unlink", new=deny_readonly_source):
                result = run_host_copy_move(
                    {"operation": "move", "source": "host:src/locked.txt", "dest": "host:dst/locked.txt"},
                    paths=paths,
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result.get("operation_state"), "partial")
            self.assertEqual(result.get("failure_stage"), "source_cleanup")
            self.assertEqual(result.get("error_kind"), "filesystem_permission")
            self.assertIn("Host-scope authorization passed", result.get("recovery_advice", ""))
            self.assertEqual(result.get("source_state"), "present")
            self.assertEqual(result.get("dest_state"), "present_unverified")
            self.assertEqual(source.read_text(encoding="utf-8"), "preserve both copies")
            self.assertEqual(destination.read_text(encoding="utf-8"), "preserve both copies")
            self.assertFalse(source.stat().st_mode & stat.S_IWRITE)

    def test_cross_device_copy_failure_reports_both_paths_without_claiming_no_change(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-copy-error-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "file.txt"
            destination = dest_root / "file.txt"
            source.write_text("complete source", encoding="utf-8")

            def partial_copy(_source: Path, target: Path):
                target.write_text("partial", encoding="utf-8")
                raise OSError("simulated destination write failure")

            with mock.patch("host_tools._same_filesystem", return_value=False), \
                 mock.patch("host_tools.shutil.copy2", side_effect=partial_copy):
                result = run_host_copy_move(
                    {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt"},
                    paths=paths,
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result.get("operation_state"), "partial")
            self.assertEqual(result.get("failure_stage"), "destination_copy")
            self.assertEqual(result.get("source_state"), "present")
            self.assertEqual(result.get("dest_state"), "present_unverified")
            self.assertEqual(source.read_text(encoding="utf-8"), "complete source")
            self.assertEqual(destination.read_text(encoding="utf-8"), "partial")

    def test_same_device_move_and_skip_conflict_preserve_existing_target(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-same-device-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "file.txt"
            destination = dest_root / "file.txt"
            source.write_text("source", encoding="utf-8")
            destination.write_text("existing", encoding="utf-8")

            skipped = run_host_copy_move(
                {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt", "on_conflict": "skip"},
                paths=paths,
            )
            self.assertTrue(skipped["ok"])
            self.assertTrue(skipped["skipped"])
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            self.assertEqual(destination.read_text(encoding="utf-8"), "existing")

            moved = run_host_copy_move(
                {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt", "on_conflict": "rename"},
                paths=paths,
            )
            self.assertTrue(moved["ok"], moved)
            self.assertFalse(source.exists())
            self.assertEqual((dest_root / "file-1.txt").read_text(encoding="utf-8"), "source")

    def test_overwrite_conflict_replaces_only_the_requested_destination(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-overwrite-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "file.txt"
            destination = dest_root / "file.txt"
            source.write_text("new content", encoding="utf-8")
            destination.write_text("old content", encoding="utf-8")

            result = run_host_copy_move(
                {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt", "on_conflict": "overwrite"},
                paths=paths,
            )

            self.assertTrue(result["ok"], result)
            self.assertFalse(source.exists())
            self.assertEqual(destination.read_text(encoding="utf-8"), "new content")

    def test_failure_reports_resolved_rename_destination_not_original_argument(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-resolved-dest-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "file.txt"
            source.write_text("new", encoding="utf-8")
            requested = dest_root / "file.txt"
            requested.write_text("existing", encoding="utf-8")
            actual = dest_root / "file-1.txt"

            with mock.patch("host_tools._same_filesystem", return_value=True), \
                 mock.patch("host_tools.shutil.move", side_effect=PermissionError("simulated move failure")):
                result = run_host_copy_move(
                    {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt", "on_conflict": "rename"},
                    paths=paths,
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result.get("dest_absolute"), actual.as_posix())
            self.assertEqual(result.get("host_dst_rel"), "file-1.txt")
            self.assertTrue(requested.is_file())
            self.assertFalse(actual.exists())

    def test_overwrite_failure_reports_removed_preexisting_destination(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-overwrite-failure-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "file.txt"
            destination = dest_root / "file.txt"
            source.write_text("source preserved", encoding="utf-8")
            destination.write_text("old target", encoding="utf-8")

            with mock.patch("host_tools._same_filesystem", return_value=False), \
                 mock.patch("host_tools.shutil.copy2", side_effect=OSError("copy failed before creating target")):
                result = run_host_copy_move(
                    {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt", "on_conflict": "overwrite"},
                    paths=paths,
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result.get("operation_state"), "partial")
            self.assertEqual(result.get("destination_original_state"), "present")
            self.assertEqual(result.get("destination_conflict_state"), "removed_by_overwrite")
            self.assertEqual(result.get("dest_state"), "missing")
            self.assertIn("pre-existing destination was removed", result.get("recovery_advice", ""))
            self.assertEqual(source.read_text(encoding="utf-8"), "source preserved")
            self.assertFalse(destination.exists())

    def test_copytree_aggregate_error_returns_partial_state_instead_of_escaping(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-copytree-error-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "folder"
            source.mkdir()
            (source / "file.txt").write_text("source remains", encoding="utf-8")
            destination = dest_root / "folder"

            def partial_tree_copy(_source: Path, target: Path, **_kwargs):
                target.mkdir()
                (target / "partial.txt").write_text("partial tree", encoding="utf-8")
                raise shutil.Error([("child.txt", str(target), "simulated aggregate copy error")])

            with mock.patch("host_tools._same_filesystem", return_value=False), \
                 mock.patch("host_tools.shutil.copytree", side_effect=partial_tree_copy):
                result = run_host_copy_move(
                    {"operation": "move", "source": "host:src/folder", "dest": "host:dst/folder"},
                    paths=paths,
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result.get("failure_stage"), "destination_copy")
            self.assertEqual(result.get("error_kind"), "filesystem_error")
            self.assertEqual(result.get("operation_state"), "partial")
            self.assertEqual(result.get("source_state"), "present")
            self.assertEqual(result.get("dest_state"), "present_unverified")
            self.assertEqual((source / "file.txt").read_text(encoding="utf-8"), "source remains")
            self.assertEqual((destination / "partial.txt").read_text(encoding="utf-8"), "partial tree")

    def test_cross_device_move_completes_only_after_copy_and_source_removal(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory(prefix="host-move-cross-device-") as tmp:
            source_root, dest_root = self._roots(paths, Path(tmp))
            source = source_root / "file.txt"
            destination = dest_root / "file.txt"
            source.write_text("move me", encoding="utf-8")

            with mock.patch("host_tools._same_filesystem", return_value=False):
                result = run_host_copy_move(
                    {"operation": "move", "source": "host:src/file.txt", "dest": "host:dst/file.txt"},
                    paths=paths,
                )

            self.assertTrue(result["ok"], result)
            self.assertFalse(source.exists())
            self.assertEqual(destination.read_text(encoding="utf-8"), "move me")


if __name__ == "__main__":
    unittest.main()
