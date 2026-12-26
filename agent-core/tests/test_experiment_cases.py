from __future__ import annotations

import io
import tarfile

import pytest

from experiment_cases import CASE_GUIDE, augment, compile_cases


def _archive(entries=(('agent-core/execution_lifecycle.py', b'# lifecycle\n'),)):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.PAX_FORMAT) as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = info.uid = info.gid = 0
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_compile_cases_is_deterministic_and_covers_multistep_lifecycle():
    cases = [{
        'name': 'stop_running_execution',
        'steps': [
            {'call': 'start_or_activate', 'args': {'mode': 'agent'},
             'assert': {'state': 'running', 'sequence': 1, 'mode': 'agent'}},
            {'call': 'request_stop', 'args': {'reason': 'user'},
             'assert': {'state': 'stopping', 'sequence': 2, 'cancel_requested': True, 'changed': True}},
            {'call': 'finish', 'args': {'finish_reason': 'stopped', 'ok': True},
             'assert': {'state': 'settled', 'sequence': 3, 'ok': True, 'changed': True}},
        ],
    }]
    source = compile_cases(cases)
    assert source == compile_cases(cases)
    assert 'ExecutionLifecycle' in source
    assert 'lifecycle.request_stop' in source
    assert 'lifecycle.finish' in source
    compile(source, '<generated>', 'exec')
    namespace = {}
    exec(compile(source, '<generated>', 'exec'), namespace)
    namespace['test_generated_case_000_stop_running_execution']()


def test_compile_rejects_code_unknown_methods_and_invalid_fields():
    base = {'name': 'safe_case', 'steps': [{'call': 'snapshot', 'args': {}, 'assert': {'state': None}}]}
    assert '声明式' in CASE_GUIDE
    mutations = [
        {'name': 'x);__import__("os")', 'steps': base['steps']},
        {'name': 'x', 'steps': [{'call': 'danger', 'args': {}, 'assert': {'state': 'running'}}]},
        {'name': 'x', 'steps': [{'call': 'snapshot', 'args': {'code': 'x'}, 'assert': {'state': None}}]},
        {'name': 'x', 'steps': [{'call': 'snapshot', 'args': {}, 'assert': {'__class__': 'x'}}]},
        {'name': 'x', 'steps': [{'call': 'snapshot', 'args': {}, 'assert': {}}]},
        {'name': 'x', 'steps': [{'call': 'finish', 'args': {'ok': True}, 'assert': {'state': 'settled'}}]},
    ]
    for case in mutations:
        with pytest.raises(ValueError):
            compile_cases([case])
    with pytest.raises(ValueError):
        compile_cases([base, base])


def test_augment_adds_exact_runner_path_and_preserves_members():
    original = _archive()
    source = compile_cases([{
        'name': 'queued',
        'steps': [{'call': 'enqueue', 'args': {'mode': 'agent'}, 'assert': {'state': 'queued', 'sequence': 1}}],
    }])
    result = augment(original, source)
    with tarfile.open(fileobj=io.BytesIO(result), mode='r:*') as tar:
        members = {member.name: tar.extractfile(member).read() for member in tar.getmembers()}
    assert members['agent-core/execution_lifecycle.py'] == b'# lifecycle\n'
    assert members['agent-core/tests/test_generated_experiment.py'] == source.encode()


@pytest.mark.parametrize('bad_archive', [b'', b'not tar'])
def test_augment_rejects_invalid_archives(bad_archive):
    with pytest.raises(ValueError):
        augment(bad_archive, 'pass\n')


def test_augment_rejects_duplicate_generated_path_and_unsafe_members():
    source = compile_cases([{'name': 'safe', 'steps': [{'call': 'snapshot', 'args': {}, 'assert': {'state': None}}]}])
    with pytest.raises(ValueError):
        augment(_archive((('agent-core/tests/test_generated_experiment.py', b'pass\n'),)), source)
    with pytest.raises(ValueError):
        augment(_archive((('agent-core/../escape.py', b'pass\n'),)), source)


def test_augment_does_not_execute_source():
    marker = 'SHOULD_NOT_EXIST_7f13'
    source = compile_cases([{'name': 'safe', 'steps': [{'call': 'snapshot', 'args': {}, 'assert': {'state': None}}]}])
    augmented = augment(_archive(), source)
    assert augmented
    with pytest.raises(ValueError):
        augment(_archive(), f"# experiment-cases-generated:v1\nfrom execution_lifecycle import ExecutionLifecycle\ndef test_generated_case_000_bad(): open({marker!r}, 'w').write('bad')\n")
    assert not __import__('pathlib').Path(marker).exists()


def test_augmented_archive_matches_runner_allowlist_contract():
    from self_evolution_auto_runner import DockerVerifier

    source = compile_cases([{'name': 'safe', 'steps': [
        {'call': 'snapshot', 'args': {}, 'assert': {'state': None}},
    ]}])
    archive = augment(_archive(), source)
    verifier = DockerVerifier(
        'sha256:' + '0' * 64,
        ('agent-core/tests/test_generated_experiment.py',),
        allowed_paths=(
            'agent-core/execution_lifecycle.py',
            'agent-core/tests/test_generated_experiment.py',
        ),
    )
    assert verifier._validate_archive(archive) == (
        'agent-core/execution_lifecycle.py',
        'agent-core/tests/test_generated_experiment.py',
    )
