import json
import pytest
from chat_workspace import resolve_turn_files, save_receipts
from host_scope import HostRoot, HostScopeConfig, save_host_scope
from session import create_new
from tests.isolation_helpers import temporary_agent_paths


@pytest.fixture
def env():
    with temporary_agent_paths() as paths:
        session = create_new(paths, conversation_id='_workspace_follow')
        yield session, paths.workspace / '剧本'


def turn(session, text, config=None):
    return resolve_turn_files(text, session=session, paths=session.paths,
                              config=config or HostScopeConfig(), existing_items=[])


def test_folder_followup_and_verified_history(env):
    session, root = env
    episode = root / '第一集'
    episode.mkdir(parents=True)
    for i in (1, 2):
        (episode / f'{i}.png').write_bytes(b'fixture')
    assert turn(session, str(root))[0].items == []
    result, note = turn(session, '看看第一集')
    assert len(result.selection) == 2 and str(root) in note
    assert not turn(session, '今天天气如何')[0].selection
    assert not turn(session, '不要看第一集')[0].selection
    records = [dict(path='第一集/1.png', model='fixture', status='responded', batch=1),
               dict(path='第一集/2.png', model='fixture', status='failed', batch=2)]
    assert save_receipts(session, dict(directory_root=root, receipts=records)) == (1, 2)
    result, note = turn(session, '上次看过哪些图片')
    assert not result.selection and 'responded' in note and 'failed' in note
    assert 'fixture' not in json.loads((session.session_dir / 'chat_workspace.json').read_text('utf-8'))
    session.meta.project_id = 'other'
    assert not turn(session, '看看第一集')[0].selection
    session.meta.project_id = ''
    turn(session, '解除目录绑定')
    assert not turn(session, '看看第一集')[0].selection


def test_host_followup_revocation(env, tmp_path):
    session, _ = env
    config = HostScopeConfig(host_roots=[HostRoot(id='desktop', path=tmp_path, label='Desktop',
        added_at='2026-01-01T00:00:00Z', read=True, write=False)])
    save_host_scope(session.paths, config)
    root = tmp_path / '剧本'
    root.mkdir()
    (root / '01.png').write_bytes(b'fixture')
    turn(session, f'{root} 你直接看吧', config)
    assert turn(session, '看看第一集', config)[0].selection
    save_host_scope(session.paths, HostScopeConfig())
    assert not turn(session, '看看第一集')[0].selection
