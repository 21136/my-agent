"""Local, project-scoped tool outcomes. Never retain inputs, outputs or model prose."""
from __future__ import annotations

import hashlib
import json
import time

from file_guard import atomic_write_text
from work_records import _file_lock

# Only these internal labels may enter storage or a tool description.
_GUIDE = {
    'not_found': '先列出已授权的父目录，核实实际名称和相对路径。',
    'validation_error': '先核对工具参数类型和必填字段。',
    'file_too_large': '先检查大小，按需要分段读取。',
    'binary_file': '先确认文件类型，不把二进制文件当作文本。',
    'network_error': '先核对连接状态和服务可用性。',
    'timeout': '先核对上次请求是否生效，特别是可能产生副作用的操作。',
    'verification_failed': '先核对目标现状和验收条件，再决定是否修改。',
    'execution_error': '先核实执行环境和前置依赖。',
    'unknown': '先核对前置条件和上次执行结果。',
}
_TOOLS = frozenset(('read_file','list_dir','grep','glob_file_search','codebase_search',
                    'write_text','patch_file','append_text','run_command','web_search',
                    'fetch_url','vision_batch','run_evolved','verify_related_changes'))
_DAYS = 30 * 86400


def _scope(session):
    meta, paths = session.meta, session.paths
    if (paths._fixed_code_root is not None or paths._managed_readonly_context is not None
            or meta.evolution_id or meta.harness != 'desktop'):
        return None
    fields = [meta.active_shell, meta.project_id, meta.project_root, meta.write_scope_root]
    return hashlib.sha256(json.dumps(fields, default=str).encode()).hexdigest()


def _read(path):
    if path.is_symlink():
        raise ValueError('unexpected experience file')
    if not path.exists():
        return []
    if path.stat().st_size > 500000:
        raise ValueError('oversized experience file')
    rows = json.loads(path.read_text(encoding='utf8'))
    if not isinstance(rows, list) or len(rows)>1024:
        raise ValueError('invalid experience file')
    now = int(time.time())
    for scope, name, code, recovered, stamp in rows:
        if (not isinstance(scope,str) or name not in _TOOLS or code not in (*_GUIDE,'ok')
                or recovered not in (*_TOOLS,'') or type(stamp) is not int):
            raise ValueError('invalid experience row')
    return [r for r in rows if now-_DAYS <= r[4] <= now]


def record(session, trace, state):
    """One observation per tool per completed turn, not per retry."""
    scope = _scope(session)
    if not scope or state not in ('settled','failed'):
        return
    last, failed, helper, recovery = {}, set(), {}, {}
    for name, ok, _, *extra in trace:
        if name not in _TOOLS:
            continue
        if ok:
            if name in failed:
                recovery[name] = helper.get(name,'')
                failed.remove(name)
            if name in ('list_dir','read_file','grep','glob_file_search'):
                for other in failed:
                    helper[other] = name
            last[name] = 'ok'
        else:
            failed.add(name)
            helper.pop(name,None)
            code = extra[0] if extra else ''
            last[name] = code if code in _GUIDE else 'unknown'
    if not last:
        return
    path = session.paths.data / 'tool-experience.json'
    with _file_lock(path.with_suffix('.lock'), 1.0):
        rows = _read(path)
        for name, code in last.items():
            rows.append([scope,name,code,recovery.get(name,'') if code=='ok' else '',int(time.time())])
        atomic_write_text(path,json.dumps(rows[-1024:]),backup=False,agent_root=session.paths.agent_root)


def _hint(rows, scope, name):
    recent = [r for r in rows if r[0]==scope and r[1]==name][-8:]
    # A resolved streak resets the failure window, without erasing recovery evidence.
    boundary = 0
    for i in range(1, len(recent)):
        if recent[i-1][2] == recent[i][2] == 'ok':
            boundary = i+1
    helpers = [r[3] for r in reversed(recent) if r[3]]
    recent = recent[boundary:]
    failures = []
    for _, _, code, helper, _ in reversed(recent):
        if code != 'ok':
            failures.append(code)
    if len(failures)<2:
        return ''
    code = next((c for c in failures if failures.count(c)>=2), 'unknown')
    advice = _GUIDE[code]
    repeated = next((h for h in helpers if helpers.count(h)>=2), None)
    if repeated:
        advice += f'过去多次在调用 {repeated} 后此工具恢复成功，相关性不代表因果。'
    return (f'历史参考：近{len(recent)}轮使用中有{len(failures)}轮最后一次调用失败。'
            f'{advice}不要原样重试或扩大授权。')


def hint(session, tool_name):
    scope = _scope(session)
    return _hint(_read(session.paths.data / 'tool-experience.json'),scope,tool_name) if scope else ''


def annotate(session, tools):
    """Only decorate already available tools; never mutate registry definitions."""
    scope = _scope(session)
    if not scope or not tools:
        return tools
    rows = _read(session.paths.data / 'tool-experience.json')
    result = list(tools)
    budget = 400
    for i, spec in enumerate(tools):
        fn = spec.get('function', {})
        advice = _hint(rows, scope, fn.get('name'))
        if advice and len(advice)<=budget:
            budget -= len(advice)
            result[i] = {**spec, 'function':{**fn,'description':fn.get('description','')+'\n'+advice}}
    return result
