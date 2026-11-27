from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from paths import AgentPaths
from tests.isolation_helpers import temporary_agent_paths
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry


def _setup(paths: AgentPaths, tmp: Path):
    host = tmp / "host"
    host.mkdir()
    source = paths.workspace / "_drops" / "proof.txt"
    source.parent.mkdir(parents=True)
    source.write_text("attachment", encoding="utf-8")
    cfg = empty_host_scope()
    add_host_root(paths, cfg, host_id="desk", directory=host, label="Desktop", read=True, write=True)
    save_host_scope(paths, cfg)
    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"copy_move"}, workspace_evolved_approved=True)
    return host, source, registry, session


def test_executor_requires_each_host_destination_confirmation_even_after_workspace_approval():
    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, source, registry, session = _setup(paths, Path(td))
        calls = []
        executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda _preview, allow: calls.append(allow) or "y")

        payloads = (
            {"operation": "copy", "source": "workspace/_drops/proof.txt", "dest": "host:desk/DeepSeek图集/人设图/proof.txt"},
            {"operation": "copy", "source": "workspace/_drops/proof.txt", "destination": "host:desk/DeepSeek图集/人设图/proof-copy.txt"},
        )
        for payload in payloads:
            result = executor.run("run_evolved", {"tool_name": "copy_move", "arguments": payload})
            assert result.ok, result.error

        assert len(calls) == 2
        assert calls == [False, False]
        assert (host / "DeepSeek图集" / "人设图" / "proof.txt").read_text(encoding="utf-8") == "attachment"
        assert (host / "DeepSeek图集" / "人设图" / "proof-copy.txt").read_text(encoding="utf-8") == "attachment"
        assert source.exists()


def test_executor_rejects_stale_binding_after_confirmation_before_copy():
    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, source, registry, session = _setup(paths, Path(td))
        calls = []

        def approve_after_replacing_source(_preview, allow):
            calls.append(allow)
            source.unlink()
            source.write_text("replacement", encoding="utf-8")
            return "y"

        executor = ToolExecutor(registry=registry, session=session, confirm_fn=approve_after_replacing_source)
        result = executor.run("run_evolved", {
            "tool_name": "copy_move",
            "arguments": {"operation": "copy", "source": "workspace/_drops/proof.txt", "dest": "host:desk/DeepSeek图集/人设图/proof.txt"},
        })

        assert not result.ok
        assert result.error is not None
        assert result.error.code == "host_confirmation_stale"
        assert calls == [False]
        assert not (host / "DeepSeek图集" / "人设图" / "proof.txt").exists()



def test_executor_normalizes_src_alias_before_host_binding_confirmation_and_copy():
    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, source, registry, session = _setup(paths, Path(td))
        calls = []
        executor = ToolExecutor(
            registry=registry,
            session=session,
            confirm_fn=lambda preview, allow: calls.append((preview, allow)) or "y",
        )

        result = executor.run("run_evolved", {
            "tool_name": "copy_move",
            "arguments": {
                "operation": "copy",
                "src": "workspace/_drops/proof.txt",
                "dest": "host:desk/script/proof.txt",
            },
        })

        assert result.ok, result.error
        assert len(calls) == 1 and calls[0][1] is False
        assert "Source: agent workspace (workspace/_drops/proof.txt)" in calls[0][0]
        assert (host / "script" / "proof.txt").read_text(encoding="utf-8") == "attachment"
        assert source.exists()


def test_executor_rejects_conflicting_src_and_source_before_confirmation():
    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, source, registry, session = _setup(paths, Path(td))
        calls = []
        executor = ToolExecutor(
            registry=registry,
            session=session,
            confirm_fn=lambda _preview, allow: calls.append(allow) or "y",
        )

        result = executor.run("run_evolved", {
            "tool_name": "copy_move",
            "arguments": {
                "operation": "copy",
                "source": "workspace/_drops/proof.txt",
                "src": "workspace/_drops/not-the-same.txt",
                "dest": "host:desk/script/proof.txt",
            },
        })

        assert not result.ok
        assert result.error is not None
        assert result.error.code == "validation_error"
        assert "source and src conflict" in result.error.message
        assert calls == []
        assert not (host / "script" / "proof.txt").exists()
        assert source.read_text(encoding="utf-8") == "attachment"


@pytest.mark.parametrize(
    ("turn_mode", "write_scope_root"),
    (("agent", ""), ("ask", ".worktrees/sandbox")),
)
def test_json_string_src_is_normalized_before_evolution_scope_decision(
    monkeypatch, turn_mode, write_scope_root,
):
    import json
    from evolution import policy

    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        _host, _source, registry, session = _setup(paths, Path(td))
        session.evolution_id = "bound-evolution"
        session.turn_mode = turn_mode
        session.write_scope_root = write_scope_root
        observed = []
        original_decision = policy.evolution_tool_decision

        def capture_decision(evolution_id, tool_name, arguments):
            observed.append((evolution_id, tool_name, arguments))
            return original_decision(evolution_id, tool_name, arguments)

        monkeypatch.setattr(policy, "evolution_tool_decision", capture_decision)
        executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda *_: "y")
        result = executor.run("run_evolved", {
            "tool_name": "copy_move",
            "arguments": json.dumps({
                "operation": "copy",
                "src": "host:desk/source.txt",
                "dest": "host:desk/script/copy.txt",
            }),
        })

        assert len(observed) == 1
        policy_args = observed[0][2]["arguments"]
        assert policy_args["source"] == "host:desk/source.txt"
        assert policy_args["dest"] == "host:desk/script/copy.txt"
        assert "src" not in policy_args
        assert not result.ok
        assert result.error is not None and result.error.code == "permission_denied"


@pytest.mark.parametrize(("write_scope_root", "allowed"), (("", True), (".worktrees/sandbox", False)))
def test_json_string_src_host_payload_respects_scope_and_reaches_child_canonicalized(write_scope_root, allowed):
    import json

    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, _source, registry, session = _setup(paths, Path(td))
        session.turn_mode = "agent"
        session.write_scope_root = write_scope_root
        source = host / "source.txt"
        source.write_text("host attachment", encoding="utf-8")
        observed_validation = []
        confirms = []
        executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda _preview, allow: confirms.append(allow) or "y")
        original_validate = executor.validate

        def capture_validate(tool_name, arguments):
            observed_validation.append(arguments)
            return original_validate(tool_name, arguments)

        executor.validate = capture_validate
        result = executor.run("run_evolved", {
            "tool_name": "copy_move",
            "arguments": json.dumps({
                "operation": "copy",
                "src": "host:desk/source.txt",
                "dest": "host:desk/script/json-copy.txt",
            }),
        })

        assert observed_validation[0]["arguments"] == {
            "operation": "copy",
            "source": "host:desk/source.txt",
            "dest": "host:desk/script/json-copy.txt",
        }
        assert "src" not in observed_validation[0]["arguments"]
        if allowed:
            assert result.ok, result.error
            assert confirms == [False]
            assert (host / "script" / "json-copy.txt").read_text(encoding="utf-8") == "host attachment"
        else:
            assert not result.ok and result.error is not None
            assert result.error.code == "path_denied"
            assert confirms == []
            assert not (host / "script" / "json-copy.txt").exists()
        assert source.read_text(encoding="utf-8") == "host attachment"


@pytest.mark.parametrize("field", ["source", "dest"])
@pytest.mark.parametrize("invalid", [pytest.param(..., id="missing"), None, "", "   ", 17, []])
@pytest.mark.parametrize("dry_run", [False, True])
def test_executor_reports_invalid_copy_move_endpoints_as_recoverable_validation(field, invalid, dry_run):
    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, source, registry, session = _setup(paths, Path(td))
        secret = "secret-path-must-not-be-echoed"
        payload = {
            "operation": "copy",
            "source": f"host:desk/{secret}",
            "dest": f"host:desk/{secret}-output",
            "dry_run": dry_run,
        }
        if invalid is ...:
            del payload[field]
        else:
            payload[field] = invalid
        calls = []
        executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda *_: calls.append(True) or "y")
        result = executor.run("run_evolved", {"tool_name": "copy_move", "arguments": payload})

        assert not result.ok
        assert result.error is not None
        assert result.error.code == "validation_error"
        message = result.error.message
        assert "source" in message and "src" in message
        assert "dest" in message and "destination" in message
        assert "not executed" in message.lower()
        assert "retry" in message.lower()
        assert secret not in message
        assert calls == []
        assert list(host.iterdir()) == []
        assert source.read_text(encoding="utf-8") == "attachment"


def test_executor_keeps_host_path_denial_for_valid_endpoint_arguments():
    with temporary_agent_paths(copy_tool_dirs=("common/copy_move",)) as paths, tempfile.TemporaryDirectory() as td:
        host, source, registry, session = _setup(paths, Path(td))
        calls = []
        executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda *_: calls.append(True) or "y")
        result = executor.run("run_evolved", {
            "tool_name": "copy_move",
            "arguments": {"operation": "copy", "source": "workspace/_drops/proof.txt", "dest": "host:unapproved/private.txt"},
        })
        assert not result.ok and result.error is not None
        assert result.error.code == "host_target_denied"
        assert calls == [] and list(host.iterdir()) == []
        assert source.read_text(encoding="utf-8") == "attachment"
