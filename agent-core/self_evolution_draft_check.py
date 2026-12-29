"""Local renderer checks. Only trusted host scripts run in Node; drafts are overlay data."""
from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone

from self_evolution_draft import open_draft
from self_evolution_preview_test_evidence import preview_revision
from self_evolution_sandbox_rebuild import _canonical_no_links, _safe_file, _is_source


def _run(stable, draft, out, files, cancelled, *, interactive=False):
    script = _safe_file(stable, 'desktop/scripts/draft-check.cjs')
    node = shutil.which('node')
    if not node:
        return False, '未找到 Node.js。'
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','HOME','USERPROFILE','LOCALAPPDATA',
        'APPDATA','PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMW6432','LANG','PATHEXT','COMSPEC'}}
    if interactive:
        env["YM_LOCAL_DRAFT_PREVIEW"] = "1"
    with subprocess.Popen([node, str(script), str(draft), str(out), json.dumps(files)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, cwd=stable, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
        deadline = time.monotonic() + (280 if interactive else 100)
        while True:
            if cancelled() or time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                return False, '本地检查已取消或超时。'
            try:
                stdout, _ = proc.communicate(timeout=.4)
                break
            except subprocess.TimeoutExpired:
                continue
    lines = stdout.decode('utf8', 'replace').splitlines()
    result = json.loads(lines[-1]) if lines else {}
    if not isinstance(result, dict):
        raise ValueError('invalid local report')
    ok = proc.returncode == 0 and result.get('ok') is True
    if ok:
        for name in ('day.png', 'night.png'):
            with _safe_file(out, name).open('rb') as stream:
                if stream.read(8) != b'\x89PNG\r\n\x1a\n':
                    raise ValueError('missing screenshot')
    return ok, str(result.get('summary') or '检查器没有返回有效结果。')[:1800]


def _diff(receipt):
    chunks = []
    for name, (a, b) in receipt.changes.items():
        if max(len(a or b''), len(b or b'')) > 1024 * 1024:
            chunks.append(name + ' 文件过大，请在采用前核对完整差异。')
            continue
        chunks.extend(difflib.unified_diff((a or b'').decode('utf8').splitlines(),
                      (b or b'').decode('utf8').splitlines(), 'a/'+name, 'b/'+name, lineterm=''))
    text = '\n'.join(chunks)
    return text if len(text) <= 32000 else text[:32000] + '\n…这里只显示部分差异。'


def check_draft(stable, store, receipt, cancelled, notify, *, interactive=False):
    if not receipt.isolated or not receipt.changes or cancelled():
        return False, '没有可验证的独立改动或操作已取消。'
    files = sorted(receipt.changes)
    if not all(_is_source(f) and f.startswith('desktop/src/') and f.endswith(('.ts','.css'))
               and receipt.changes[f][1] is not None for f in files):
        return False, '源码副本模式下，本地验证只支持桌面渲染层 TS 和 CSS 的新增或修改。未运行测试，请使用完整模式。'
    draft = open_draft(stable, receipt.receipt_id)
    store.validate_current(receipt)
    parent = draft / '.reports'
    parent.mkdir(exist_ok=True)
    _canonical_no_links(parent, 'report root')
    out = parent / str(uuid.uuid4())
    out.mkdir()
    steps = ['回执与副本文件一致', '使用当前稳定源码和副本改动进行类型检查及浏览器验收']
    notify('正在打开离线预览，关闭窗口后继续，最多试用三分钟。' if interactive else steps[-1])
    try:
        ok, summary = _run(stable, draft, out, files, cancelled, **({"interactive": True} if interactive else {}))
    except (OSError, ValueError, subprocess.SubprocessError):
        ok, summary = False, '检查器或截图不可用，无法确认通过。'
    store.validate_current(receipt)
    if cancelled():
        return False, '已取消本地检查。'
    steps.append('日夜截图已生成，自动检查通过' if ok else '未通过，禁止采用')
    report = dict(receipt_id=receipt.receipt_id, revision=preview_revision(receipt.changes),
                  created_at=datetime.now(timezone.utc).isoformat(), files=files, steps=steps,
                  ok=ok, summary=summary, diff=_diff(receipt))
    _canonical_no_links(out, 'report output')
    with (out / 'report.json').open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False)
    return ok, ('本地检查通过。' if ok else '本地检查未通过。') + summary
