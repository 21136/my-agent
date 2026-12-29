from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from host_scope import HostScopeConfigError, add_host_root, empty_host_scope, load_host_scope, save_host_scope
from host_scope_api import dispatch_host_scope_message
from tests.isolation_helpers import temporary_agent_paths


class HostExecuteAuthorizationTests(unittest.TestCase):
    def test_legacy_root_defaults_execute_to_false(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "host"
            root.mkdir()
            from host_scope import parse_host_scope_payload
            config = parse_host_scope_payload({"version": 1, "host_roots": [{
                "id": "host", "path": str(root), "label": "host", "added_at": "2026-01-01T00:00:00Z",
                "read": True, "write": True,
            }]})
            self.assertFalse(config.host_roots[0].execute)

    def test_enable_requires_explicit_confirmation_and_write_authority(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            host = Path(temp) / "host"
            host.mkdir()
            with temporary_agent_paths() as paths:
                config = empty_host_scope()
                add_host_root(paths, config, host_id="docs", directory=host, label="Docs", write=True)
                save_host_scope(paths, config)
                read_only = Path(temp) / "read-only"
                read_only.mkdir()
                add_host_root(paths, config, host_id="readonly", directory=read_only, label="Read only")
                from host_scope import set_host_root_execute
                with self.assertRaises(HostScopeConfigError):
                    set_host_root_execute(paths, config, "readonly", execute=True)
                with self.assertRaises(HostScopeConfigError):
                    dispatch_host_scope_message(paths, {
                        "type": "host_scope.set_execute", "host_id": "docs", "execute": True,
                    })
                state = dispatch_host_scope_message(paths, {
                    "type": "host_scope.set_execute", "host_id": "docs", "execute": True, "confirmed": True,
                })
                self.assertTrue(state["roots"][0]["execute"])
                state = dispatch_host_scope_message(paths, {
                    "type": "host_scope.write", "host_id": "docs", "write": False,
                })
                self.assertFalse(state["roots"][0]["write"])
                self.assertFalse(state["roots"][0]["execute"])
                self.assertFalse(load_host_scope(paths).host_roots[0].execute)

    def test_repath_revokes_execute_and_legacy_serialization_is_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            host = Path(temp) / "host"
            replacement = Path(temp) / "replacement"
            host.mkdir(); replacement.mkdir()
            with temporary_agent_paths() as paths:
                config = empty_host_scope()
                add_host_root(paths, config, host_id="docs", directory=host, label="Docs", write=True)
                save_host_scope(paths, config)
                dispatch_host_scope_message(paths, {
                    "type": "host_scope.set_execute", "host_id": "docs", "execute": True, "confirmed": True,
                })
                state = dispatch_host_scope_message(paths, {
                    "type": "host_scope.repath", "host_id": "docs", "path": str(replacement),
                })
                self.assertFalse(state["roots"][0]["execute"])
                stored = json.loads((paths.data / "host_scope.json").read_text(encoding="utf-8"))
                self.assertIn("execute", stored["host_roots"][0])


if __name__ == "__main__":
    unittest.main()
