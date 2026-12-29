"""Source-only drafts for the dedicated evolution host, independent of the shared preview."""
from pathlib import Path
import re
import uuid

from self_evolution_sandbox_rebuild import _canonical_no_links, _git, _is_source, _registered_sandbox, _safe_file


def draft_path(stable: Path, key: str, *, create=False) -> Path:
    if str(uuid.UUID(key)) != key or uuid.UUID(key).version != 4:
        raise ValueError('invalid draft identity')
    _registered_sandbox(stable)
    parent = stable / '.worktrees' / 'evolution-drafts'
    if create:
        parent.mkdir(exist_ok=True)
    _canonical_no_links(parent, 'draft parent')
    root = parent / key
    if create:
        root.mkdir(mode=0o700)
    return _canonical_no_links(root, 'draft root')


def _sources(stable):
    names = _git(stable, 'ls-files', '--cached', '--others', '--exclude-standard', '-z')
    for rel in sorted(set(names.decode('utf8').split('\0'))):
        # Desktop tests are available to the verifier, not to the source editor.
        probe = 'desktop/src/' + rel[14:] if rel.startswith('desktop/tests/') else rel
        if not _is_source(probe) or re.search(r'(?i)(?:api[_-]?key|private[_-]?key|credentials?|password|secret)', rel):
            continue
        if any(p.startswith('.') for p in rel.split('/')):
            continue
        src = _safe_file(stable, rel, missing_ok=True)
        if src is None:
            continue
        st = src.stat()
        if st.st_nlink > 1 or st.st_size > 2 * 1024**2:
            raise ValueError('源码存在硬链接或超过单文件限制：' + rel)
        yield rel, (st.st_size, st.st_mtime_ns, st.st_ino)


def create_draft(stable: Path, key: str, cancelled) -> Path:
    """Publish a readiness marker last. Never replace another draft or copy Git metadata."""
    if cancelled():
        raise RuntimeError('cancelled')
    root = draft_path(stable, key, create=True)
    manifest = dict(_sources(stable))
    if not manifest or len(manifest) > 12000 or sum(s[0] for s in manifest.values()) > 96 * 1024**2:
        raise ValueError('源码快照为空或超出容量限制')
    for rel, (size, _, _) in manifest.items():
        if cancelled():
            raise RuntimeError('cancelled')
        src = _safe_file(stable, rel)
        with src.open('rb') as stream:
            data = stream.read(size + 1)
        if len(data) != size or b'\x00' in data:
            raise ValueError('源码不是文本或已变化：' + rel)
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        _canonical_no_links(target.parent, 'draft directory')
        with target.open('xb') as stream:
            stream.write(data)
    if cancelled() or dict(_sources(stable)) != manifest:
        raise RuntimeError('复制期间源码发生变化或已取消')
    with (root / '.ready').open('xb') as stream:
        stream.write(key.encode('ascii'))
    return root


def open_draft(stable: Path, key: str) -> Path:
    root = draft_path(stable, key)
    with _safe_file(root, '.ready').open('rb') as stream:
        if stream.read(37) != key.encode('ascii'):
            raise ValueError('incomplete draft')
    return root
