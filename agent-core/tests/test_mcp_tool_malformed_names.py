from __future__ import annotations

import sys
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from test_mcp_tool_integration import CALL, SERVER, mcp_operation, setup_executor


@pytest.mark.parametrize("field", ["server", "tool"])
def test_malformed_utf8_mcp_names_fail_closed_before_confirmation(
    field, setup_executor, monkeypatch, mcp_operation,
):
    import mcp_client

    ctx = setup_executor
    malformed_name = "bad\ud800"
    configured_server = {**SERVER, "name": malformed_name} if field == "server" else {
        **SERVER, "tools": [malformed_name],
    }
    monkeypatch.setattr(
        mcp_client, "load_mcp_config",
        lambda _root: {"enabled": True, "servers": [configured_server]},
    )
    result = ctx.executor.run("mcp", {**CALL, field: malformed_name})

    assert not result.ok
    assert ctx.prompts == []
    assert ctx.launches == []
    assert ctx.events == []
