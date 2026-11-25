from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
from host_scope import add_host_root, empty_host_scope, save_host_scope
from paths import AgentPaths
from tools.builtin import read_file, run_evolved
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry
from agent import build_builtin_tool_definition
from host_text import normalize_host_path_arg

PATCH_MAIN = CORE.parent / "evolve" / "tools" / "coding" / "patch_file" / "main.py"
spec = importlib.util.spec_from_file_location("host_patch_file_main", PATCH_MAIN)
patch_main = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(patch_main)


@pytest.fixture
def host_env(tmp_path, monkeypatch):
    agent = tmp_path / "agent"
    host = tmp_path / "registered"
    agent.mkdir()
    host.mkdir()
    (agent / "evolve").mkdir()
    (agent / "evolve" / "_index.toml").write_text("", encoding="utf-8")
    paths = AgentPaths.from_root(agent)
    paths.data.mkdir(parents=True, exist_ok=True)
    config = empty_host_scope()
    add_host_root(paths, config, host_id="docs", directory=host, label="Docs", read=True, write=True)
    save_host_scope(paths, config)
    monkeypatch.setenv("MY_AGENT_ROOT", str(agent))
    return paths, host


@pytest.mark.parametrize("encoding,bom", [("utf-8", b"\xef\xbb\xbf"), ("gb18030", b"")])
def test_read_file_host_text_reports_content_and_raw_base_hash(host_env, encoding, bom):
    paths, host = host_env
    text = "\u7b2c\u4e00\u884c\r\n\u5f85\u66ff\u6362\u5185\u5bb9\r\n\u672b\u884c\r\n"
    raw = bom + text.encode(encoding)
    (host / "notes.txt").write_bytes(raw)

    result = read_file.run({"path": "host:docs/notes.txt", **({"encoding": "gb18030"} if encoding == "gb18030" else {})}, paths=paths)

    assert result.ok
    assert result.data["content"] == text
    assert result.data["base_hash"] == __import__("hashlib").sha256(raw).hexdigest()
    assert result.data["encoding"] == ("utf-8-sig" if bom else "gb18030")


def test_patch_file_host_preserves_encoding_bom_and_crlf(host_env):
    _paths, host = host_env
    text = "\u7b2c\u4e00\u884c\r\n\u5f85\u66ff\u6362\u5185\u5bb9\r\n\u672b\u884c\r\n"
    raw = b"\xef\xbb\xbf" + text.encode("utf-8")
    target = host / "notes.txt"
    target.write_bytes(raw)

    result = patch_main.run_patch({
        "path": "host:docs/notes.txt",
        "find": "\u5f85\u66ff\u6362\u5185\u5bb9",
        "replacement": "\u5df2\u66ff\u6362\u5185\u5bb9",
        "base_hash": __import__("hashlib").sha256(raw).hexdigest(),
        "encoding": "utf-8",
    })

    assert result["ok"] is True, result.get("error")
    assert target.read_bytes() == b"\xef\xbb\xbf" + "\u7b2c\u4e00\u884c\r\n\u5df2\u66ff\u6362\u5185\u5bb9\r\n\u672b\u884c\r\n".encode("utf-8")
    assert result["write_state"] == "applied"
    assert result["result_hash"] == __import__("hashlib").sha256(target.read_bytes()).hexdigest()







def test_executor_requires_visible_confirmation_and_binds_bytes(host_env, monkeypatch):
    paths, host = host_env
    target = host / "confirm.txt"
    original = b"before\r\nafter\r\n"
    target.write_bytes(original)
    preview_calls = []

    def approve(preview, _allow):
        preview_calls.append(preview)
        target.write_bytes(b"changed\r\nafter\r\n")
        return "y"

    # Add the actual evolved tool to the isolated agent tree, then exercise the
    # normal run_evolved executor path rather than calling implementation helpers.
    import shutil
    tool_dst = paths.evolve / "tools" / "coding" / "patch_file"
    tool_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CORE.parent / "evolve" / "tools" / "coding" / "patch_file", tool_dst)
    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"patch_file"}, turn_mode="agent", active_shell="project")
    executor = ToolExecutor(registry=registry, session=session, confirm_fn=approve)
    result = executor.run("run_evolved", {
        "tool_name": "patch_file",
        "arguments": {
            "path": "host:docs/confirm.txt", "find": "before", "replacement": "new",
            "base_hash": __import__("hashlib").sha256(original).hexdigest(),
        },
    })
    assert not result.ok
    assert "confirmation is stale" in result.error.message
    assert len(preview_calls) == 1
    assert "SHA-256" in preview_calls[0]
    assert target.read_bytes() == b"changed\r\nafter\r\n"


def test_coalesce_patch_fields_from_ordinary_tool_call():
    merged = run_evolved.coalesce_tool_arguments({
        "tool_name": "patch_file", "path": "host:docs/a.txt", "find": "a",
        "replacement": "b", "base_hash": "a" * 64, "encoding": "gb18030",
        "hunks": [{"find": "a", "replacement": "b"}], "arguments": {},
    })
    assert merged["path"] == "host:docs/a.txt"
    assert merged["base_hash"] == "a" * 64
    assert merged["encoding"] == "gb18030"
    assert merged["hunks"][0]["find"] == "a"


def test_executor_visible_confirmation_applies_exact_host_patch(host_env):
    paths, host = host_env
    target = host / "approved.txt"
    original = b"alpha\r\nbeta\r\n"
    target.write_bytes(original)
    import shutil
    tool_dst = paths.evolve / "tools" / "coding" / "patch_file"
    tool_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CORE.parent / "evolve" / "tools" / "coding" / "patch_file", tool_dst)
    previews = []
    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"patch_file"}, turn_mode="agent", active_shell="project", ordinary_visible_confirms_this_turn=1)
    executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda preview, _allow: previews.append(preview) or "y")
    result = executor.run("run_evolved", {
        "tool_name": "patch_file", "arguments": {
            "path": "host:docs/approved.txt", "find": "beta", "replacement": "gamma",
            "base_hash": __import__("hashlib").sha256(original).hexdigest(),
        },
    })
    assert result.ok, result.error
    assert target.read_bytes() == b"alpha\r\ngamma\r\n"
    assert len(previews) == 1 and "host:docs/approved.txt" in previews[0]


def test_model_visible_tool_schemas_expose_host_text_contract():
    read_schema = build_builtin_tool_definition("read_file")["function"]["parameters"]
    assert "encoding" in read_schema["properties"]
    assert "host:<id>" in read_schema["properties"]["path"]["description"]
    edit_schema = build_builtin_tool_definition("run_evolved")["function"]["parameters"]
    for key in ("path", "find", "replacement", "base_hash", "encoding", "hunks"):
        assert key in edit_schema["properties"]


def test_ask_mode_does_not_confirm_or_apply_host_patch(host_env):
    paths, host = host_env
    target = host / "ask.txt"
    original = b"old\n"
    target.write_bytes(original)
    import shutil
    tool_dst = paths.evolve / "tools" / "coding" / "patch_file"
    tool_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CORE.parent / "evolve" / "tools" / "coding" / "patch_file", tool_dst)
    confirmations = []
    registry = ToolRegistry.load(paths)
    session = ExecutorSession(allowed_evolved={"patch_file"}, turn_mode="ask", active_shell="project")
    executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda *args: confirmations.append(args) or "y")
    result = executor.run("run_evolved", {
        "tool_name": "patch_file", "arguments": {
            "path": "host:docs/ask.txt", "find": "old", "replacement": "new",
            "base_hash": __import__("hashlib").sha256(original).hexdigest(),
        },
    })
    assert not result.ok
    assert confirmations == []
    assert target.read_bytes() == original


def test_read_file_explicit_utf8_sig_accepts_utf8_bom(host_env):
    paths, host = host_env
    raw = b"\xef\xbb\xbf" + "\u4e2d\u6587\r\n".encode("utf-8")
    (host / "bom.txt").write_bytes(raw)
    result = read_file.run({"path": "host:docs/bom.txt", "encoding": "utf-8-sig"}, paths=paths)
    assert result.ok, result.error
    assert result.data["content"] == "\u4e2d\u6587\r\n"
    assert result.data["encoding"] == "utf-8-sig"
    assert result.data["base_hash"] == __import__("hashlib").sha256(raw).hexdigest()


def test_patch_mixed_newlines_preserves_unmodified_line_endings(host_env):
    _paths, host = host_env
    target = host / "mixed.txt"
    original = b"first\r\nreplace-me\nlast\r\n"
    target.write_bytes(original)
    result = patch_main.run_patch({
        "path": "host:docs/mixed.txt", "find": "replace-me", "replacement": "changed",
        "base_hash": __import__("hashlib").sha256(original).hexdigest(),
    })
    assert result["ok"] is True, result.get("error")
    assert target.read_bytes() == b"first\r\nchanged\nlast\r\n"


def test_host_line_range_uses_explicit_gb18030_decode(host_env):
    _paths, host = host_env
    target = host / "range.txt"
    original_text = "第一行\r\n待替换内容\n末行\r\n"
    original = original_text.encode("gb18030")
    target.write_bytes(original)
    result = patch_main.run_patch({
        "path": "host:docs/range.txt", "start_line": 2, "end_line": 2,
        "replacement": "已替换内容", "base_hash": __import__("hashlib").sha256(original).hexdigest(),
        "encoding": "gb18030",
    })
    assert result["ok"] is True, result.get("error")
    assert target.read_bytes() == "第一行\r\n已替换内容\n末行\r\n".encode("gb18030")


def test_host_multiline_anchor_matches_crlf_and_preserves_mixed_unedited_newlines(host_env):
    _paths, host = host_env
    target = host / "multiline.txt"
    original = b"keep\r\nfirst\r\nsecond\nkeep-too\r\n"
    target.write_bytes(original)
    result = patch_main.run_patch({
        "path": "host:docs/multiline.txt", "find": "first\nsecond", "replacement": "joined",
        "base_hash": __import__("hashlib").sha256(original).hexdigest(),
    })
    assert result["ok"] is True, result.get("error")
    assert target.read_bytes() == b"keep\r\njoined\nkeep-too\r\n"


def test_absolute_agent_root_path_keeps_existing_agent_resolution(host_env):
    paths, _host = host_env
    target = paths.agent_root / "ordinary.txt"
    target.write_text("agent scoped\n", encoding="utf-8")
    normalized = normalize_host_path_arg(paths, str(target), write=True)
    assert Path(normalized) == target.resolve()
    assert not normalized.startswith("host:")
    assert paths.resolve_under_agent(normalized, must_exist=True) == target.resolve()


def test_absolute_fixed_layout_evolve_path_keeps_fixed_host_resolution(tmp_path):
    from paths import AgentPaths
    code = tmp_path / "code"
    instance = tmp_path / "instance"
    evolve = code / "evolve"
    evolve.mkdir(parents=True)
    (evolve / "_index.core.toml").write_text("", encoding="utf-8")
    instance.mkdir()
    for child in ("data", "workspace", "profile"):
        (instance / child).mkdir()
    (evolve / "tool.py").write_text("print('ok')\n", encoding="utf-8")
    import json
    (instance / ".fixed-host-instance.json").write_text(json.dumps({
        "format": 1, "mode": "launcher_fixture_v1", "code_root": str(code.resolve()),
    }), encoding="utf-8")
    paths = AgentPaths.from_fixed_layout(code, instance)
    absolute = str(evolve / "tool.py")
    normalized = normalize_host_path_arg(paths, absolute, write=False)
    assert Path(normalized) == (evolve / "tool.py").resolve()
    assert paths.resolve_under_agent(normalized, must_exist=True) == (evolve / "tool.py").resolve()


def test_absolute_mapped_external_project_path_keeps_agentpaths_scope(host_env, tmp_path):
    from unittest.mock import patch
    from external_project import ExternalProjectError, apply_external_project, scan_external_project

    paths, _host = host_env
    external = tmp_path / "mapped-external"
    external.mkdir()
    (external / ".git").mkdir()
    target = external / "app.py"
    target.write_text("print('external')\n", encoding="utf-8")
    scan = scan_external_project(paths, str(external), project_id="mapped-ext")
    with patch("external_project._create_junction", side_effect=ExternalProjectError("force metadata fallback")):
        apply_external_project(paths, scan)

    normalized = normalize_host_path_arg(paths, str(target), write=True)
    assert Path(normalized) == target.resolve()
    assert paths.resolve_under_agent(normalized, must_exist=True) == target.resolve()
