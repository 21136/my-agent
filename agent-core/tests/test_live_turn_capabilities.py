from agent import Agent
from host_scope import add_host_root, empty_host_scope, save_host_scope, set_host_root_execute
from tests.isolation_helpers import temporary_agent_paths
from tests.test_agent_semantic_intent_routes import _new_session, _response, _ScriptedMainModel
from tools.schema import tool_ok
from turn_evidence import ExecutionEvidence
import sys


def test_live_permission_and_receipts_in_parent_loop(tmp_path):
    with temporary_agent_paths(copy_tool_dirs=('common/create_file','common/run_command')) as paths:
        (tmp_path/'测试').mkdir()
        config = empty_host_scope()
        add_host_root(paths, config, host_id='desktop', directory=tmp_path, label='桌面', write=True)
        save_host_scope(paths, config)
        session = _new_session(paths, 'live-capability', mode='agent')
        path = 'host:desktop/测试/check.py'
        command = ('& ' if sys.platform=='win32' else '') + f'"{sys.executable}" check.py'
        llm = _ScriptedMainModel([
            _response(tool='run_evolved', arguments={'tool_name':'create_file', 'arguments':{'path':path,'content':'print(12345)'}}),
            _response(tool='read_file', arguments={'path':path}),
            _response(tool='run_command',arguments={'working_dir':'host:desktop/测试','command':command}),
            _response(text='检查结束。')])
        def confirm(*args):
            set_host_root_execute(paths,config,'desktop',execute=True)
            save_host_scope(paths,config)
            return 'y'
        agent = Agent.create(session,llm=llm,confirm_fn=confirm)
        agent.executor.session.allowed_evolved={'create_file','run_command'}
        agent.run_turn('在桌面测试目录创建并验证脚本',spawn_explore=False)
        prompts = ['\n'.join(str(m['content']) for m in c['messages'] if m['role']=='system') for c in llm.calls]
        assert 'desktop(读✓/写✓/执行—)' in prompts[0] and 'create_file' in prompts[0]
        assert 'desktop(读✓/写✓/执行✓)' in prompts[1] and '改动目标1个' in prompts[1]
        assert '随后回读1个' in prompts[2]
        assert '最近前台命令退出码[0]' in prompts[3]
        assert any(m.get('role')=='tool' and '12345' in m['content'] and 'stdout' in m['content'] for m in session.messages)


def test_preview_and_rewrite_do_not_reuse_exit_code():
    state=ExecutionEvidence('只写不要运行')
    state.observe('create_file',{'path':'a.py','dry_run':True},tool_ok('create_file',{}))
    assert '改动目标' not in state.summary()
    state.observe('run_command',{},tool_ok('run_command',{'exit_code':0}))
    state.observe('patch_file',{'path':'a.py'},tool_ok('patch_file',{}))
    assert '退出码[0]' not in state.summary() and '不主动追加' in state.summary()
