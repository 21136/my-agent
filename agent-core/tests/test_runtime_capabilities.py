from __future__ import annotations
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runtime_capabilities as rc

def schema(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}

def _objects():
    session = SimpleNamespace(meta=SimpleNamespace(turn_mode="agent"), paths=object())
    executor = SimpleNamespace(session=SimpleNamespace(turn_mode="agent", ordinary_work_intent="read_only", blocked_tools=()))
    return session, executor

def test_summary_distinguishes_turn_mode_and_intent_and_load_tools(monkeypatch):
    monkeypatch.setattr(rc.shutil, "which", lambda n: "x" if n == "python" else None)
    session, executor = _objects()
    monkeypatch.setitem(sys.modules, "host_scope", SimpleNamespace(load_host_scope=lambda paths: SimpleNamespace(host_roots=[])))
    text = rc.runtime_capability_summary(session, executor, [schema("read_file"), {"type": "function", "function": {"name": "load_tools", "parameters": {"properties": {"names": {"items": {"enum": ["web_search", "show_images"]}}}}}}], [schema("read_file"), schema("web_search"), schema("load_tools")])
    assert "动手；工作意图：只读" in text
    assert "可见:read_file" in text and "按需可加载:show_images,web_search" in text
    assert "web_search未提供" in text
    assert "未运行" in text
    assert "不得外发" not in text and len(text) <= 600

def test_host_scope_is_reloaded_and_reflects_changed_permissions(monkeypatch):
    session, executor = _objects()
    snapshots = [
        SimpleNamespace(host_roots=[SimpleNamespace(id="docs", read=True, write=False, execute=False)]),
        SimpleNamespace(host_roots=[SimpleNamespace(id="docs", read=True, write=True, execute=True), SimpleNamespace(id="src", read=True, write=False, execute=False)]),
    ]
    calls = []
    def load(paths):
        calls.append(paths)
        return snapshots.pop(0)
    monkeypatch.setitem(sys.modules, "host_scope", SimpleNamespace(load_host_scope=load))
    first = rc.runtime_capability_summary(session, executor, [], [])
    second = rc.runtime_capability_summary(session, executor, [], [])
    assert calls == [session.paths, session.paths]
    assert "docs(读✓/写—/执行—)" in first
    assert "docs(读✓/写✓/执行✓)" in second and "src(读✓/写—/执行—)" in second

def test_host_scope_failure_fails_closed(monkeypatch):
    session, executor = _objects()
    monkeypatch.setitem(sys.modules, "host_scope", SimpleNamespace(load_host_scope=lambda _p: (_ for _ in ()).throw(OSError())))
    text = rc.runtime_capability_summary(session, executor, None, None)
    assert "读取异常，按未授权处理" in text

def test_malformed_inputs_degrade_safely():
    text = rc.runtime_capability_summary(None, None, object(), object())
    assert isinstance(text, str) and len(text) <= 600
