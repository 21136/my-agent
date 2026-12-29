"""Pure, read-only scheduling preview over an authorized overview projection."""
from __future__ import annotations

import re
from typing import Any

from project_workers.project_worker_limits import schedule_dispatch_batch_max

_ELIGIBLE = frozenset({"queued", "pending"})
_CANDIDATE_IDENTITY = ("project_id", "item_id", "requirement_id", "priority")
_FILE_REF = re.compile(
    r"(?<![\w/.])([A-Za-z0-9_./-]+\.(?:md|txt|json|py|ts|tsx|js|jsx|css|html|yaml|yml))(?![\w/.])",
)


def schedule_candidate_identity(row: Any) -> tuple[str, str, str, int] | None:
    if type(row) is not dict:
        return None
    project_id, item_id, requirement_id, priority = (row.get(key) for key in _CANDIDATE_IDENTITY)
    if (type(project_id) is not str or not project_id.strip()
            or type(item_id) is not str or not item_id.strip()
            or type(requirement_id) is not str or not requirement_id.strip()
            or type(priority) is not int or isinstance(priority, bool) or not 0 <= priority <= 5):
        return None
    return (project_id.strip(), item_id.strip(), requirement_id.strip(), priority)


def preview_contains_candidate(preview: Any, candidate: Any) -> bool:
    identity = schedule_candidate_identity(candidate)
    if identity is None or type(preview) is not dict:
        return False
    return any(schedule_candidate_identity(row) == identity for row in preview.get("candidates", ()))


_WRITE_BASENAMES = frozenset({
    "notes.md", "result.md", "output.md", "changelog.md", "notes.txt",
})


def _pick_write_target(refs: list[str]) -> str:
    """Prefer explicit write-oriented filenames; otherwise first mention (primary edit target)."""
    for ref in refs:
        base = ref.rsplit("/", 1)[-1].casefold()
        if base in _WRITE_BASENAMES or base.startswith("notes"):
            return ref
    return refs[0]


def _suggest_targets(task_text: Any) -> tuple[list[str], list[str]]:
    if type(task_text) is not str or not task_text.strip():
        return (["PROJECT.md", "README.md"], ["NOTES.md"])
    refs: list[str] = []
    for match in _FILE_REF.findall(task_text):
        if match in refs or len(match) > 240 or ".." in match or match.startswith(("/","\\")):
            continue
        if any(part in ("", ".", "..") for part in match.replace("\\", "/").split("/")):
            continue
        refs.append(match)
    if refs:
        write = _pick_write_target(refs)
        reads = refs[:6]
        return (reads, [write])
    return (["PROJECT.md", "README.md"], ["NOTES.md"])


def build_schedule_preview(groups: Any) -> dict[str, Any]:
    """Describe ready and blocked requirements without changing work-record state.

    Input must be the exact structured projection already authorized by the host.
    The preview deliberately remains bounded: omissions are reported and never
    treated as evidence that unseen dependencies are satisfied.
    """
    if type(groups) is not list:
        return {"state": "unavailable", "candidates": [], "blocked": [],
                "limitations": ["authorized_projection_unavailable"]}

    known: dict[tuple[str, str, str], dict[str, Any]] = {}
    item_requirements: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    omissions: list[str] = []
    for group in groups:
        if type(group) is not dict or group.get("kind") != "project":
            continue
        project_id = group.get("id")
        if type(project_id) is not str:
            continue
        if group.get("omitted_item_count", 0):
            omissions.append(f"{project_id}:omitted_items")
        for item in group.get("items", []):
            if type(item) is not dict:
                continue
            item_id = item.get("item_id")
            if type(item_id) is not str:
                continue
            requirements_by_id: dict[str, dict[str, Any]] = {}
            for req in item.get("requirements", []):
                if type(req) is not dict or type(req.get("requirement_id")) is not str:
                    continue
                key = (project_id, item_id, req["requirement_id"])
                priority = item.get("priority", 3)
                known[key] = {"project_id": project_id, "item_id": item_id,
                              "requirement_id": req["requirement_id"], "status": req.get("status"),
                              "text": req.get("text") if type(req.get("text")) is str else "",
                              "dependencies": req.get("depends_on"),
                              "dependency_refs": req.get("depends_on_refs", []),
                              "has_schedule_claim_field": "schedule_claim" in req,
                              "schedule_claim": req.get("schedule_claim"),
                              "priority_valid": type(priority) is int and 0 <= priority <= 5,
                              "priority": priority if type(priority) is int and 0 <= priority <= 5 else 3}
                requirements_by_id[req["requirement_id"]] = req
            item_requirements[(project_id, item_id)] = requirements_by_id
            if item.get("omitted_requirement_count", 0):
                omissions.append(f"{project_id}:{item_id}:omitted_requirements")

    candidates = []
    blocked = []
    for row in known.values():
        if row["status"] not in _ELIGIBLE:
            continue
        reasons = []
        if not row["priority_valid"]:
            reasons.append("优先级无效，无法确认调度顺序")
        if not row["has_schedule_claim_field"]:
            reasons.append("claim 状态字段缺失，无法确认要求可运行")
        elif row["schedule_claim"] is not None:
            # Any persisted claim, including an uncertain or malformed one, is a durable
            # exclusion marker. A read-only picker must never retry it.
            reasons.append("已存在持久调度 claim（可能仍在运行或结果未知），禁止自动重派")
        req_text = row.get("text")
        if type(req_text) is not str or not req_text.strip() or len(req_text.strip()) > 1200:
            reasons.append("要求原文缺失或超出调度表单上限，无法预填启动")
        dependencies = row["dependencies"]
        if type(dependencies) is not list or any(type(dep) is not str for dep in dependencies):
            reasons.append("依赖信息无效")
        else:
            requirements = item_requirements.get((row["project_id"], row["item_id"]), {})
            for dependency in dependencies:
                dep = requirements.get(dependency)
                if dep is None:
                    reasons.append(f"依赖 {dependency} 不在已授权预览中，状态无法核实")
                elif dep.get("status") != "completed":
                    reasons.append(f"依赖 {dependency} 状态为 {dep.get('status', '未知')}，尚未完成")
        refs = row["dependency_refs"]
        if (type(refs) is not list or any(
                type(ref) is not dict or set(ref) != {"item_id", "requirement_id"}
                or type(ref.get("item_id")) is not str or not ref["item_id"]
                or type(ref.get("requirement_id")) is not str or not ref["requirement_id"]
                for ref in refs)):
            reasons.append("跨事项依赖信息无效")
        else:
            for ref in refs:
                dep = known.get((row["project_id"], ref["item_id"], ref["requirement_id"]))
                if dep is None:
                    reasons.append(f"跨事项依赖 {ref['item_id']}/{ref['requirement_id']} 不在已授权预览中，状态无法核实")
                elif dep["status"] != "completed":
                    reasons.append(f"跨事项依赖 {ref['item_id']}/{ref['requirement_id']} 尚未完成")
        candidate = {key: row[key] for key in _CANDIDATE_IDENTITY}
        req_text = row.get("text")
        if reasons:
            # The UI protocol bounds each blocked row; preserve a truthful total
            # without turning a long dependency list into an invalid WS frame.
            if len(reasons) > 32:
                hidden = len(reasons) - 31
                reasons = reasons[:31] + [f"另有 {hidden} 条阻塞原因未显示"]
            blocked.append({**candidate, "reasons": reasons})
        else:
            read_targets, write_targets = _suggest_targets(req_text)
            candidates.append({
                **candidate,
                "task": req_text.strip() if type(req_text) is str and req_text.strip() else "",
                "suggested_read_targets": read_targets,
                "suggested_write_targets": write_targets,
            })

    # If any authorized page is incomplete, visible queue entries cannot be
    # advertised as runnable: an omitted row may be a higher-priority task or
    # a dependency. Keep the visible identities as blocked display rows only.
    if omissions:
        blocked.extend({**row, "reasons": ["概况分页有省略，无法确认完整优先级与依赖"]}
                       for row in candidates)
        candidates = []

    # Higher explicit priority first; deterministic identity tie-breakers. This is
    # a display order only and does not alter the persisted queue.
    ordering = lambda row: (-row["priority"], row["project_id"], row["item_id"], row["requirement_id"])
    candidates.sort(key=ordering)
    blocked.sort(key=ordering)
    limitations = [
        "只读预览；不会启动任务或修改事项状态",
        "仅基于本次提供的已授权项目投影；不完整投影会明确报告",
        "候选不代表运行授权或满足启动门槛；实际启动仍须通过当前运行与需求文本校验",
    ]
    if omissions:
        limitations.append("部分项目事项或要求被概况分页省略，不能据此确认完整调度顺序")
    return {"state": "visible", "candidates": candidates, "blocked": blocked,
            "limitations": limitations, "omissions": omissions}


_BATCH_LIMIT = schedule_dispatch_batch_max()


def _pick_schedule_batch(
    preview: Any, *, enabled: Any, limit: Any, distinct_projects: bool,
) -> tuple[dict[str, Any], ...]:
    if enabled is not True:
        raise PermissionError("schedule batch picking requires explicit user-turn opt-in")
    if type(limit) is not int or not 1 <= limit <= _BATCH_LIMIT:
        raise ValueError(f"schedule batch limit must be 1..{_BATCH_LIMIT}")
    if (type(preview) is not dict or preview.get("state") != "visible"
            or preview.get("omissions") or type(preview.get("candidates")) is not list):
        raise ValueError("complete authorized schedule preview is required for batch picking")
    candidates = preview["candidates"]
    required = set(_CANDIDATE_IDENTITY)
    if any(type(row) is not dict or not required <= set(row) or schedule_candidate_identity(row) is None
            for row in candidates):
        raise ValueError("schedule preview candidate shape or priority is invalid")
    identities = [(row["project_id"], row["item_id"], row["requirement_id"]) for row in candidates]
    if len(set(identities)) != len(identities):
        raise ValueError("schedule preview contains duplicate task identities")
    ordered = sorted(candidates, key=lambda row: (
        -row["priority"], row["project_id"], row["item_id"], row["requirement_id"],
    ))
    if distinct_projects:
        selected = []
        seen_projects: set[str] = set()
        for row in ordered:
            if row["project_id"] in seen_projects:
                continue
            seen_projects.add(row["project_id"])
            selected.append(row)
            if len(selected) >= limit:
                break
    else:
        selected = ordered[:limit]
    return tuple({key: row[key] for key in _CANDIDATE_IDENTITY} for row in selected)


def pick_schedule_batch(preview: Any, *, enabled: Any, limit: Any = _BATCH_LIMIT) -> tuple[dict[str, Any], ...]:
    """Select the global priority prefix after explicit per-turn opt-in."""
    return _pick_schedule_batch(preview, enabled=enabled, limit=limit, distinct_projects=False)


def pick_distinct_project_schedule_batch(
    preview: Any, *, enabled: Any, limit: Any = _BATCH_LIMIT,
) -> tuple[dict[str, Any], ...]:
    """Select the highest-priority candidate per project after explicit opt-in."""
    return _pick_schedule_batch(preview, enabled=enabled, limit=limit, distinct_projects=True)
