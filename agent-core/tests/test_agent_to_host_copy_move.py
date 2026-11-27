from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from host_tools import host_copy_move_confirmation_binding, normalize_copy_move_payload, run_host_copy_move
from paths import AgentPaths
from tests.isolation_helpers import temporary_agent_paths


class AgentToHostCopyMoveTests(unittest.TestCase):
    def test_workspace_attachment_can_copy_to_authorized_host_without_source_write(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            source = paths.workspace / "_drops" / "attachment.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"attachment")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
            save_host_scope(paths, cfg)

            result = run_host_copy_move(
                {"operation": "copy", "source": "workspace/_drops/attachment.png", "dest": "host:desk/DeepSeek图集/人设图/attachment.png"},
                paths=paths,
            )

            self.assertTrue(result["ok"], result)
            self.assertEqual((host / "DeepSeek图集" / "人设图" / "attachment.png").read_bytes(), b"attachment")
            self.assertTrue(source.exists())

    def test_copy_rejects_arbitrary_agent_root_source(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            source = paths.agent_root / "private.txt"
            source.write_text("not in workspace", encoding="utf-8")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
            save_host_scope(paths, cfg)

            result = run_host_copy_move(
                {"operation": "copy", "source": "private.txt", "dest": "host:desk/private.txt"},
                paths=paths,
            )

            self.assertFalse(result["ok"])
            self.assertIn("private.txt", result["error"])
            self.assertFalse((host / "private.txt").exists())

    def test_copy_rejects_entire_workspace_root(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            (paths.workspace / "file.txt").write_text("content", encoding="utf-8")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
            save_host_scope(paths, cfg)

            result = run_host_copy_move(
                {"operation": "copy", "source": "workspace", "dest": "host:desk/workspace"},
                paths=paths,
            )

            self.assertFalse(result["ok"])
            self.assertIn("entire workspace", result["error"])
            self.assertFalse((host / "workspace").exists())

    def test_skip_rename_and_no_overwrite_conflicts_for_workspace_to_host(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            source = paths.workspace / "_drops" / "proof.txt"
            source.parent.mkdir(parents=True)
            source.write_text("source", encoding="utf-8")
            destination = host / "proof.txt"
            destination.write_text("original", encoding="utf-8")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
            save_host_scope(paths, cfg)

            skipped = run_host_copy_move(
                {"operation": "copy", "source": "workspace/_drops/proof.txt", "dest": "host:desk/proof.txt"},
                paths=paths,
            )
            self.assertTrue(skipped["ok"], skipped)
            self.assertTrue(skipped["skipped"])
            self.assertEqual(destination.read_text(encoding="utf-8"), "original")

            renamed = run_host_copy_move(
                {"operation": "copy", "source": "workspace/_drops/proof.txt", "dest": "host:desk/proof.txt", "on_conflict": "rename"},
                paths=paths,
            )
            self.assertTrue(renamed["ok"], renamed)
            self.assertEqual((host / "proof-1.txt").read_text(encoding="utf-8"), "source")
            self.assertEqual(destination.read_text(encoding="utf-8"), "original")
            self.assertTrue(source.exists())

    def test_move_requires_agent_source_write_authorization(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            source = paths.workspace / "_drops" / "attachment.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"keep")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
            save_host_scope(paths, cfg)

            result = run_host_copy_move(
                {"operation": "move", "source": "workspace/_drops/attachment.png", "dest": "host:desk/DeepSeek图集/人设图/attachment.png"},
                paths=paths,
            )

            self.assertTrue(result["ok"], result)
            self.assertFalse(source.exists())
            self.assertEqual((host / "DeepSeek图集" / "人设图" / "attachment.png").read_bytes(), b"keep")

    def test_host_destination_denylist_and_write_scope_still_apply(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            source = paths.workspace / "_drops" / "secret.txt"
            source.parent.mkdir(parents=True)
            source.write_text("secret", encoding="utf-8")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=False)
            save_host_scope(paths, cfg)

            denied_write = run_host_copy_move(
                {"operation": "copy", "source": "workspace/_drops/secret.txt", "dest": "host:desk/secret.txt"},
                paths=paths,
            )
            self.assertFalse(denied_write["ok"])
            self.assertFalse((host / "secret.txt").exists())

            cfg.host_roots[0] = type(cfg.host_roots[0])(
                id="desk", path=host, label="Desktop", added_at=cfg.host_roots[0].added_at,
                read=True, write=True,
            )
            save_host_scope(paths, cfg)
            denied_path = run_host_copy_move(
                {"operation": "copy", "source": "workspace/_drops/secret.txt", "dest": "host:desk/.env"},
                paths=paths,
            )
            self.assertFalse(denied_path["ok"])
            self.assertFalse((host / ".env").exists())

    def test_destination_alias_normalizes_and_conflicting_aliases_are_rejected(self):
        normalized = normalize_copy_move_payload({
            "operation": "copy", "source": "workspace/file", "destination": "host:desk/file",
        })
        self.assertEqual(normalized["dest"], "host:desk/file")
        with self.assertRaisesRegex(ValueError, "dest and destination conflict"):
            normalize_copy_move_payload({
                "operation": "copy", "source": "workspace/file",
                "dest": "host:desk/a", "destination": "host:desk/b",
            })

    def test_confirmation_binding_detects_source_identity_change(self):
        with temporary_agent_paths() as paths, tempfile.TemporaryDirectory() as td:
            host = Path(td) / "host"
            host.mkdir()
            source = paths.workspace / "_drops" / "attachment.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"before")
            cfg = empty_host_scope()
            add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
            save_host_scope(paths, cfg)
            payload = {"operation": "copy", "source": "workspace/_drops/attachment.png", "dest": "host:desk/DeepSeek图集/人设图/attachment.png"}
            before = host_copy_move_confirmation_binding(payload, paths=paths)
            source.unlink()
            source.write_bytes(b"changed identity")
            after = host_copy_move_confirmation_binding(payload, paths=paths)
            self.assertNotEqual(before, after)


if __name__ == "__main__":
    unittest.main()

