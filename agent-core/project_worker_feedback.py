"""Fail-closed routing helpers for live, project-scoped worker feedback."""
from __future__ import annotations

from typing import Any, Iterable


def resolve_feedback_target(
    decision: Any, *, mapped_project_ids: Iterable[str], active_project_ids: Iterable[str],
) -> tuple[str | None, str | None]:
    """Resolve only a high-confidence exact project ID present in both trusted sets."""
    if type(decision) is not dict or decision.get("route") != "project_worker_feedback":
        return None, None
    project_id = decision.get("project_id")
    confidence = decision.get("confidence")
    if confidence != "high":
        return None, "router_uncertain"
    if type(project_id) is not str or not project_id or project_id in {"ambiguous", "none"}:
        return None, "project_ambiguous"
    if project_id not in set(mapped_project_ids) or project_id not in set(active_project_ids):
        return None, "project_not_authorized_or_active"
    return project_id, None
