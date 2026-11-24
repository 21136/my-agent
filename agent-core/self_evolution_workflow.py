"""Host route selection for the dedicated evolution conversation."""
from __future__ import annotations

import json
from dataclasses import dataclass


_SOURCE_READ = 'inspect_experiment_source'
_SOURCE_WRITE = 'edit_experiment_source'
_CATALOG = {
    'discuss': (),
    'inspect': ('inspect_experiment_lanes', _SOURCE_READ),
    'preview': (_SOURCE_READ, _SOURCE_WRITE),
    'revise': (_SOURCE_READ, _SOURCE_WRITE),
    'evolve': ('evolve',),
    'sync_committed': ('sync_selected',),
    'rebuild': ('rebuild_sandbox',),
    'commit': ('preview_sandbox_commit', 'commit_sandbox_changes'),
    'recover': ('recover_sandbox_commit',),
    'promote_legacy': ('promote_last_candidate',),
}


@dataclass(frozen=True)
class Workflow:
    action: str
    reply: str = ''
    direct: str = ''


def catalog_names(action: str) -> frozenset[str]:
    return frozenset(_CATALOG.get(action, ()))


def trusted_context(messages: list[dict], latest: str) -> str:
    """Bounded reference context; omit tool calls, attachments and the current turn."""
    prior = []
    skipped_current = False
    for row in reversed(messages[-32:]):
        if not isinstance(row, dict) or row.get('role') not in {'user', 'assistant'}:
            continue
        content = row.get('content')
        if not isinstance(content, str) or not content.strip():
            continue
        if not skipped_current and row['role'] == 'user' and content == latest:
            skipped_current = True
            continue
        prior.append({'role': row['role'], 'text': content[:500]})
        if len(prior) == 7:
            break
    return json.dumps(prior[::-1], ensure_ascii=False)


def select_workflow(intent, receipt, *, legacy_candidate: bool = False, external_candidates=()) -> Workflow:
    action = getattr(intent, 'action', 'invalid')
    if action == 'clarify':
        return Workflow(action, getattr(intent, 'question', '') or '你想先在实验版试用，还是处理已有改动？')
    if action == 'handoff':
        commit = getattr(intent, 'target_id', '')
        matches = [item for item in external_candidates if getattr(item, 'commit', None) == commit]
        if len(matches) != 1:
            return Workflow('clarify', '我没有找到唯一匹配的外部候选。请说出候选标题；两区都没有修改。')
        return Workflow('handoff', direct='handoff_external')
    if action == 'test':
        target_id = getattr(intent, 'target_id', '')
        receipt_id = getattr(receipt, 'receipt_id', None) if receipt is not None else None
        stable_commit = getattr(receipt, 'stable_commit', None) if receipt is not None else None
        if (not isinstance(target_id, str) or not isinstance(receipt_id, str) or not receipt_id
                or (target_id and target_id != receipt_id) or stable_commit is not None):
            return Workflow('clarify', '我没有找到唯一匹配的、尚未合入的实验预览回执。请说明要测试哪项刚修改的预览？')
        return Workflow('test', direct='test_preview')
    if action == 'revert':
        target_id = getattr(intent, 'target_id', '')
        receipt_id = getattr(receipt, 'receipt_id', None) if receipt is not None else None
        stable_commit = getattr(receipt, 'stable_commit', None) if receipt is not None else None
        if (not isinstance(target_id, str) or not target_id or target_id != receipt_id
                or not isinstance(stable_commit, str) or not stable_commit):
            return Workflow('clarify', '你要撤回哪一项已经合入稳定版的改动？我没有找到匹配的已合入回执。')
        return Workflow('revert', direct='revert_preview')
    if action == 'revise' and (receipt is None or receipt.stable_commit):
        return Workflow('clarify', '你想接着改哪一项？说一下功能名就可以。')
    if action in {'promote', 'publish'}:
        if receipt is not None:
            if receipt.stable_commit:
                return Workflow(action, '这批预览改动已经合入过，不会重复合入。')
            return Workflow(action, direct='promote_preview')
        if legacy_candidate:
            return Workflow('promote_legacy')
        return Workflow('clarify', '你想把哪项实验改动放到正式版？我没有找到可对应的记录。')
    if action == 'sync':
        kind = getattr(intent, 'sync_kind', '')
        if kind == 'adopted':
            if receipt is None or not receipt.stable_commit:
                return Workflow('clarify', '我没查到这项改动的合入回执。你想同步的是正式版的哪项改动？')
            return Workflow(action, direct='sync_preview')
        if kind == 'committed':
            return Workflow('sync_committed')
        return Workflow('clarify', '你想把正式版的哪项改动带到实验版？')
    if action in _CATALOG and action not in {'sync_committed', 'promote_legacy'}:
        return Workflow(action)
    return Workflow('blocked', '这次没有确认该走哪一步，两区都没改。你可以换一句话说想看到的结果。')


_GUIDANCE = {
    'preview': '本轮只做实验预览。先在相关源码范围搜索界面上的词。用搜索命中的 offset_bytes 精确读取，不要猜偏移；如果大文件定位不到，用 path_prefix 缩小范围或换词。要在默认用户看得见的主界面修改，不能只改隐藏、兼容或非默认的控件。优先核对渲染实际调用的顶栏/主导航组件，再看兼容侧栏。找到紧邻的控件后同时定位事件绑定，勿只写样子；可以建立同一功能需要的少量文件。在还有可用工具时不要以“下一步我再读/再写”结束；这轮就完成可用实现，遇到硬阻塞才说明。不要建议用户补工具名。',
    'revise': '本轮只调整宿主绑定的上一个预览，不得扩大到其他任务。先定位现在的实现，保留无关代码。',
    'revert': '本轮只为宿主精确绑定的已合入回执准备完整撤回预览。不要直接改稳定区，不要触碰无关功能；如果回执、目标或撤回范围不清楚就停止并澄清。',
    'test': '本轮只对宿主精确绑定的、刚才已经编辑完成的实验预览运行定向回归；不得重新实现、扩大范围、合入稳定区或检查/执行真实外部 MCP 服务。没有唯一匹配的未合入预览回执时停止并澄清。此路由不开放写入或测试命令工具。',
    'inspect': '本轮只检查，不写入。',
    'handoff': '本轮只处理本轮唯一匹配的外部候选；宿主会展示服务提供的完整验证说明与精确差异，并在单独确认后执行。不要要求用户提供提交号，也不要改走实验预览或其他操作。',
    'evolve': '本轮明确要求独立候选及验证；不合入稳定区。',
    'sync_committed': '本轮只允许把已指定的稳定区改动带到实验区。不得反向或全量同步。',
    'discuss': '本轮只讨论。没有执行工具，不得声称已经写入或验证。',
}


def workflow_guidance(action: str) -> str:
    return _GUIDANCE.get(action, '')
