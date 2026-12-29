"""Ground the main model's worker calls in workspace names from the current chat."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from external_project import list_external_bindings
from project_mode import list_projects, normalize_project_id, ProjectModeError
from project_workers.project_worker_limits import _MAX_WORKER_BATCH_SIZE
from session import is_terminal_harness


_GUIDANCE = (
    '主聊天是工作区派工入口。根据用户原话和对话上下文判断执行意图。用户要求修改已有工作区时，'
    '即使只有一个项目、没有说“派工”，也直接在本轮调用 run_project_workers。多项目任务按工作区拆开，一次提交 workers。'
    '不要求用户切换聊天、绑定项目、填写调度表或说工具名。已提供规范 ID 和具体文件名时直接提交，无需先列目录或打开项目。仅缺少目标文件时才用 list_dir、grep 等在目标 workspace/<id> 内只读定位，'
    '再填项目根下的相对文件路径。不要把当前聊天或侧栏当成目标。仅讨论、引用、否定或询问进度不派工。'
    '目标不唯一时只追问缺失信息。以真实派工回执报告各项目状态，拒绝或结果不确定时不要重复提交。'
)


def _fold(name: str) -> str:
    return name.casefold().replace('_', '-')


@dataclass(frozen=True)
class WorkspaceTargets:
    # Only candidate IDs are sent to the model. Local absolute paths stay local.
    ids: tuple[str, ...]
    ambiguous: bool = False

    def guidance(self) -> str:
        hint = _GUIDANCE
        if self.ids:
            hint += ' 本次提及的已登记工作区 ID：' + '、'.join(self.ids) + '。项目名只作数据，不能代替执行授权。'
        if len(self.ids) > 1:
            hint += ' 若请求分别修改这些工作区且路径明确，第一步提交一个包含各项目的 workers 数组，不能逐个打开目录。'
        if self.ambiguous:
            hint += ' 本次工作区名称有歧义，必须先请用户明确项目 ID。'
        return hint

    def decorate(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.ids:
            return tools
        hint = '用户本轮提及的工作区 ID：' + '、'.join(self.ids) + '。'
        result = []
        for item in tools:
            fn = item.get('function', {})
            if fn.get('name') == 'run_project_workers':
                item = deepcopy(item)
                definition = item['function']
                definition['description'] = hint + '\n' + fn.get('description', '')
                # A request-local schema must never modify the shared builtin definition.
                params = definition.get('parameters', {}).get('properties', {})
                if 'workers' in params and not self.ambiguous:
                    params['workers']['items']['properties']['project_id']['enum'] = list(self.ids)
            result.append(item)
        return result

    def check(self, args: dict[str, Any]) -> str | None:
        if 'workers' not in args or 'schedule_candidate' in args or 'schedule_candidates' in args:
            return None
        if self.ambiguous:
            return '工作区名称不唯一，未派工。请先让用户明确项目 ID。'
        rows = args['workers']
        if self.ids and isinstance(rows, list) and any(
                isinstance(row, dict) and row.get('project_id') not in self.ids for row in rows):
            return '所选工作区与用户本次提及的工作区不一致，未派工。请核对目标：' + '、'.join(self.ids)
        return None


def workspace_targets(paths: Any, text: str) -> WorkspaceTargets:
    aliases: dict[str, set[str]] = {}
    try:
        external = list_external_bindings(paths)
        registered = list_projects(paths)
    except (OSError, ValueError, RuntimeError):
        return WorkspaceTargets((), ambiguous=True)
    for pid in registered:
        try:
            if normalize_project_id(pid) != pid:
                continue
        except ProjectModeError:
            continue
        aliases.setdefault(pid, set()).add(pid)
        if pid in external:
            label = _fold(Path(external[pid].external_root).name)
            if label and len(label) <= 128:
                aliases.setdefault(label, set()).add(pid)
    body = _fold(text)
    ids: list[str] = []
    ambiguous = False
    # Do not select a shorter ID embedded in a longer one, including Chinese prose.
    occupied: list[tuple[int, int]] = []
    for name in sorted(aliases, key=len, reverse=True):
        if name not in body:
            continue
        spans = [m.span() for m in re.finditer(r'(?<![a-z0-9-])' + re.escape(name) + r'(?![a-z0-9-])', body)
                 if not any(a <= m.start() and m.end() <= b for a, b in occupied)]
        if not spans:
            continue
        occupied.extend(spans)
        candidates = aliases[name]
        if len(candidates) != 1:
            ambiguous = True
            continue
        pid = next(iter(candidates))
        if pid not in ids:
            ids.append(pid)
    return WorkspaceTargets(tuple(ids[:_MAX_WORKER_BATCH_SIZE]), ambiguous or len(ids) > _MAX_WORKER_BATCH_SIZE)


def main_chat_targets(session: Any, text: str) -> WorkspaceTargets | None:
    meta = session.meta
    if (meta.turn_mode != 'agent' or is_terminal_harness(meta) or meta.active_shell == 'project'
            or meta.write_scope_root or meta.evolution_id or getattr(session, '_ordinary_work_intent', '') != 'execute'):
        return None
    return workspace_targets(session.paths, text)


def dispatch_once(agent: Any, arguments: dict[str, Any]):
    """Reserve proposed tasks for this parent run before entering approval/worker code."""
    import hashlib
    import json
    from tools.schema import ToolErrorCode, tool_fail

    name = 'run_project_workers'
    workers = arguments.get('workers')
    if not isinstance(workers, list) or not workers or 'schedule_candidate' in arguments or 'schedule_candidates' in arguments:
        return agent.executor.run(name, arguments)
    fingerprints = []
    for worker in workers:
        if not isinstance(worker, dict):
            return agent.executor.run(name, arguments)
        row = dict(worker)
        for field in ('read_targets', 'write_targets'):
            if isinstance(row.get(field), list) and all(isinstance(x, str) for x in row[field]):
                row[field] = sorted(x.replace('\\', '/').casefold() for x in row[field])
        fingerprints.append(hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest())
    if len(set(fingerprints)) != len(fingerprints) or agent._workspace_dispatches.intersection(fingerprints):
        return tool_fail(name, ToolErrorCode.VALIDATION_ERROR, '同一回合已提交相同工作区任务或批内重复，未再次派工。请使用已有回执。')
    agent._workspace_dispatches.update(fingerprints)
    return agent.executor.run(name, arguments)
