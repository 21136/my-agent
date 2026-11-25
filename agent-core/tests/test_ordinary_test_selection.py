"""Focused tests for deterministic ordinary Python test selection."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from ordinary_test_selection import choose_python_test_files


class OrdinaryTestSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def touch(self, relative: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# test\n", encoding="utf-8")

    def test_explicit_changed_test_file_is_selected(self) -> None:
        self.touch("packages/a/tests/test_widget.py")

        selected = choose_python_test_files(
            self.root, ["packages/a/tests/test_widget.py"]
        )

        self.assertEqual(selected, ("packages/a/tests/test_widget.py",))

    def test_source_selects_exact_nested_conventional_test(self) -> None:
        self.touch("packages/a/src/widget.py")
        self.touch("packages/a/tests/test_widget.py")
        self.touch("packages/b/tests/test_widget.py")

        selected = choose_python_test_files(self.root, ["packages/a/src/widget.py"])

        self.assertEqual(selected, ("packages/a/tests/test_widget.py",))

    def test_deleted_source_still_selects_existing_conventional_test(self) -> None:
        self.touch("agent-core/tests/test_retired_module.py")

        selected = choose_python_test_files(
            self.root, ["agent-core/retired_module.py"]
        )

        self.assertEqual(selected, ("agent-core/tests/test_retired_module.py",))

    def test_ambiguous_equally_conventional_candidates_are_skipped(self) -> None:
        self.touch("src/a/test_widget.py")
        self.touch("src/a/widget_test.py")

        selected = choose_python_test_files(self.root, ["src/a/widget.py"])

        self.assertEqual(selected, ())

    def test_unsafe_or_non_python_changed_paths_are_ignored(self) -> None:
        self.touch("tests/test_widget.py")

        selected = choose_python_test_files(
            self.root,
            ["../tests/test_widget.py", str(self.root / "tests/test_widget.py"), "widget.js"],
        )

        self.assertEqual(selected, ())

    def test_symlink_test_file_is_never_returned(self) -> None:
        outside = self.root.parent / (self.root.name + "-outside.py")
        outside.write_text("# outside\n", encoding="utf-8")
        link = self.root / "tests" / "test_external.py"
        link.parent.mkdir()
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable")
        try:
            selected = choose_python_test_files(
                self.root, ["tests/test_external.py"]
            )
            self.assertEqual(selected, ())
        finally:
            outside.unlink(missing_ok=True)

    def test_result_is_stable_deduplicated_and_bounded(self) -> None:
        for index in range(40):
            self.touch(f"tests/test_module_{index}.py")
        changed = [f"tests/test_module_{index}.py" for index in reversed(range(40))]

        selected = choose_python_test_files(self.root, changed)
        forward = choose_python_test_files(
            self.root, [f"tests/test_module_{index}.py" for index in range(40)]
        )

        self.assertEqual(selected, forward)
        self.assertEqual(selected, tuple(sorted(set(selected))))
        self.assertEqual(len(selected), 32)
        expected = tuple(sorted(f"tests/test_module_{index}.py" for index in range(40))[:32])
        self.assertEqual(selected, expected)


if __name__ == "__main__":
    unittest.main()
