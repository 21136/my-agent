from pathlib import Path
import sys
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_self_evolution_preview_sync import git, repos
from self_evolution_preview_receipts import PreviewReceiptStore


def scenario(repos, *, uploaded=False):
    stable, sandbox, _, _, _ = repos
    rel = 'desktop/src/example.ts'
    stable_source, sandbox_source = stable / rel, sandbox / rel
    for source in (stable_source, sandbox_source):
        source.parent.mkdir(parents=True)
    base = None if uploaded else (
        b'// header\r\n\r\nexport const feature = false;\r\n\r\n\r\n// keep this\n'
    )
    feature = (base or b'export const feature = false;\n').replace(b'false', b'true')
    if base is not None:
        stable_source.write_bytes(base)
        git(stable, 'add', rel)
        git(stable, 'commit', '-m', 'base code')
    stable_source.write_bytes(feature)
    sandbox_source.write_bytes(feature)
    git(stable, 'add', rel)
    git(stable, 'commit', '-m', 'release feature')
    store = PreviewReceiptStore(sandbox / 'data' / 'previews', sandbox)
    record = store.record('scope', 'Add feature', {rel: (base, feature)}, receipt_id=str(uuid.uuid4()))
    released = store.mark_promoted(record, git(stable, 'rev-parse', 'HEAD'))
    return stable, sandbox, rel, stable_source, sandbox_source, base, feature, store, released


def revert(stable, sandbox, store, released, *, cancelled=lambda: False):
    from self_evolution_preview_sync import prepare_reverted_preview

    return prepare_reverted_preview(stable, sandbox, released, store=store, cancelled=cancelled)


def test_withdrawal_binds_exact_release_and_preserves_later_mixed_ending_edits(repos):
    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)
    stable_edit = b'// independently changed stable\n' + feature
    experiment_edit = feature.replace(b'// keep this\n', b'// unrelated sandbox change\n')
    ss.write_bytes(stable_edit)
    git(stable, 'commit', '-m', 'later stable work', '--', rel)
    sb.write_bytes(experiment_edit)
    stable_head = git(stable, 'rev-parse', 'HEAD')

    outcome = revert(stable, sandbox, store, released)

    assert outcome['status'] == 'applied', outcome
    assert sb.read_bytes() == experiment_edit.replace(b'true', b'false')
    assert ss.read_bytes() == stable_edit
    assert git(stable, 'rev-parse', 'HEAD') == stable_head
    assert git(sandbox, 'diff', '--cached', '--name-only') == ''
    created = store.get('scope', outcome['receipt_id'])
    assert created.stable_commit is None and created.receipt_id != released.receipt_id
    assert created.changes == {rel: (experiment_edit, sb.read_bytes())}
    assert store.get('scope', released.receipt_id) == released


def test_withdrawal_previews_an_inverse_even_if_sandbox_is_already_old(repos):
    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)
    sb.write_bytes(base)
    result = revert(stable, sandbox, store, released)
    assert result['status'] == 'applied', result
    assert sb.read_bytes() == base and ss.read_bytes() == feature
    assert store.get('scope', result['receipt_id']).changes == {rel: (feature, base)}
    repeated = revert(stable, sandbox, store, released)
    assert repeated['status'] == 'refused', repeated
    assert store.latest('scope').receipt_id == result['receipt_id']


def test_withdrawal_blocks_overlapping_later_stable_change(repos):
    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)
    more_recent = feature.replace(b'true', b'window.flag')
    ss.write_bytes(more_recent)
    git(stable, 'commit', '-m', 'replace behavior after release', '--', rel)
    result = revert(stable, sandbox, store, released)
    assert result['status'] == 'conflict', result
    assert ss.read_bytes() == more_recent and sb.read_bytes() == feature
    assert store.latest('scope') is None


def test_withdrawal_refuses_staged_sandbox_path(repos):
    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)
    git(sandbox, 'add', rel)
    index = git(sandbox, 'diff', '--cached', '--raw')
    result = revert(stable, sandbox, store, released)
    assert result['status'] == 'refused', result
    assert ss.read_bytes() == sb.read_bytes() == feature
    assert git(sandbox, 'diff', '--cached', '--raw') == index
    assert store.latest('scope') is None


def test_withdrawal_preserves_other_conversation_active_preview(repos):
    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)
    p = feature + b'// another conversation\n'
    sb.write_bytes(p)
    other = store.record('other', 'another active preview', {rel: (feature, p)})
    result = revert(stable, sandbox, store, released)
    assert result['status'] == 'refused', result
    assert sb.read_bytes() == p
    store.validate_current(other)
    assert store.latest('scope') is None


def test_withdrawal_restores_owned_bytes_when_receipt_write_fails(repos, monkeypatch):
    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)

    def fail(_records):
        raise OSError('simulated receipt save failure')

    monkeypatch.setattr(store, '_save', fail)
    result = revert(stable, sandbox, store, released)
    assert result['status'] == 'refused', result
    assert ss.read_bytes() == sb.read_bytes() == feature
    assert store.latest('scope') is None
    assert not list(sandbox.glob('.preview-sync-journal-*'))


def test_withdrawal_rejects_forged_receipt_and_fails_closed_on_cancel(repos):
    from dataclasses import replace

    stable, sandbox, rel, ss, sb, base, feature, store, released = scenario(repos)
    forged = replace(released, title='forged')
    assert revert(stable, sandbox, store, forged)['status'] == 'refused'
    assert revert(stable, sandbox, store, released, cancelled=lambda: True)['status'] == 'cancelled'
    assert ss.read_bytes() == sb.read_bytes() == feature
    assert store.latest('scope') is None


def test_withdrawal_does_not_stage_a_whole_file_deletion_that_cannot_be_promoted(repos):
    stable, sandbox, rel, ss, sb, _, feature, store, released = scenario(repos, uploaded=True)
    result = revert(stable, sandbox, store, released)
    assert result['status'] == 'refused', result
    assert '删除整个文件' in result['detail']
    assert ss.read_bytes() == sb.read_bytes() == feature
    assert store.latest('scope') is None
