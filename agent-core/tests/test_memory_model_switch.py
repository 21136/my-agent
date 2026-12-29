from __future__ import annotations

import os
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from context import session_memory_event
from llm_role_model_preferences import dispatch_llm_role_models_message
from session import create_new
from tests.isolation_helpers import make_temp_agent_paths


class SessionMemoryModelSwitchTests(unittest.TestCase):
    """Keep the session memory meter aligned with the selected main model."""

    def setUp(self) -> None:
        self.paths = make_temp_agent_paths(self)
        self.session = create_new(
            self.paths,
            conversation_id=f"_memory-model-{secrets.token_hex(4)}",
        )

    def _select_role_model(self, role: str, model: str) -> None:
        events = dispatch_llm_role_models_message(
            self.paths,
            {"type": "llm_role_models.set", "role": role, "model": model},
        )
        self.assertEqual(events[0]["status"], "ok")

    def _token_limit(self) -> int:
        return session_memory_event(self.session)["token_limit"]

    def test_explicit_main_role_switch_changes_session_memory_limit(self) -> None:
        # These registry entries deliberately have different context windows.
        with patch.dict(os.environ, {"LLM_CONTEXT_LIMIT": ""}, clear=False):
            self._select_role_model("main", "gpt-5.6-luna")
            self.assertEqual(self._token_limit(), 372_000)

            self._select_role_model("main", "gpt-6-luna")
            self.assertEqual(self._token_limit(), 1_000_000)

    def test_subagent_model_selection_does_not_change_main_memory_limit(self) -> None:
        with patch.dict(os.environ, {"LLM_CONTEXT_LIMIT": ""}, clear=False):
            self._select_role_model("main", "gpt-5.6-luna")
            before = self._token_limit()

            self._select_role_model("subagent", "gpt-6-luna")
            self.assertEqual(self._token_limit(), before)
            self.assertEqual(before, 372_000)

    def test_context_limit_environment_override_takes_precedence(self) -> None:
        self._select_role_model("main", "gpt-5.6-luna")
        with patch.dict(os.environ, {"LLM_CONTEXT_LIMIT": "12345"}, clear=False):
            self.assertEqual(self._token_limit(), 12_345)


if __name__ == "__main__":
    unittest.main()
