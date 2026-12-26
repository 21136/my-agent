from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_scope import add_host_root, empty_host_scope, save_host_scope
from tests.isolation_helpers import temporary_agent_paths
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry


def test_create_directory_through_executor():
    with temporary_agent_paths(copy_tool_dirs=('common/create_directory',)) as paths, tempfile.TemporaryDirectory() as td:
        desktop = Path(td) / 'desktop'
        desktop.mkdir()
        scope = empty_host_scope()
        add_host_root(paths, scope, host_id='desktop', directory=desktop, label='Desktop', read=True, write=True)
        save_host_scope(paths, scope)
        decisions = []
        executor = ToolExecutor(registry=ToolRegistry.load(paths), session=ExecutorSession(allowed_evolved={'create_directory'}),
                                confirm_fn=lambda preview, allow: decisions.append(allow) or 'y')

        def create(name, preview=False):
            return executor.run('run_evolved', {'tool_name':'create_directory', 'arguments':{'path':'host:desktop/'+name}, 'dry_run':preview})

        assert create('测试', True).ok
        assert not (desktop/'测试').exists()
        decisions.clear()
        result = create('测试')
        assert result.ok and result.data['created'], result.error
        assert decisions == [False]
        assert (desktop/'测试').is_dir() and not list((desktop/'测试').iterdir())
        assert create('测试').data['already_exists']
        (desktop/'冲突').write_text('keep')
        for bad in ('冲突', '../outside', 'NUL', 'a/b', 'x:y', '', '.env'):
            assert not create(bad).ok, bad
        assert (desktop/'冲突').read_text() == 'keep'
        assert not (desktop/'a').exists()
        save_host_scope(paths, empty_host_scope())
        assert not create('未授权').ok
        assert not (desktop/'未授权').exists()
