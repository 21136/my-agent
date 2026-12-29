"""Focused routing and post-approval checks, with no writes to real sessions."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.executor import ToolExecutor
from turn_undo_guard import undo_precondition


def test_undo_rechecks_after_approval_in_executor_thread(tmp_path):
    target = tmp_path / 'draft.txt'
    target.write_bytes(b'agent')

    async def simulate():
        token = undo_precondition.set(lambda: target.read_bytes() == b'agent')
        try:
            target.write_bytes(b'user edit during approval')
            result = await asyncio.to_thread(ToolExecutor._execute_with_recovery, SimpleNamespace(), 'run_evolved', {})
            assert not result.ok
            assert target.read_bytes() == b'user edit during approval'
        finally:
            undo_precondition.reset(token)
        assert undo_precondition.get() is None

    asyncio.run(simulate())


def test_review_serializes_mutations_and_rejects_ask_and_busy(monkeypatch):
    import server
    lock = asyncio.Lock()
    monkeypatch.setattr(server, 'TURN_LOCK', lock)
    results = []
    async def dispatch(*args):
        assert lock.locked()
        results.append('dispatched')
    handler = SimpleNamespace(_dispatch_inline=lambda *_: False, managed_readonly_context=None,
                              paths=SimpleNamespace(_fixed_code_root=None), _uses_dedicated_evolution_chat=lambda:False,
                              _dispatch=dispatch)
    bridge = SimpleNamespace(emit=results.append)
    meta = SimpleNamespace(turn_mode='ask')
    repl = SimpleNamespace(session=SimpleNamespace(meta=meta))
    async def call():
        await server.WsSessionHandler._handle_incoming(handler, {'type':'project.turn.undo','request_id':'test'}, repl, bridge)
    async def simulate():
        await call()
        assert results[-1]['ok'] is False
        meta.turn_mode = 'agent'
        async with lock:
            await call()
            assert results[-1]['ok'] is False
        await call()
        assert results[-1] == 'dispatched'
        handler.managed_readonly_context = object()
        await call()
        assert results[-1]['ok'] is False
    asyncio.run(simulate())
