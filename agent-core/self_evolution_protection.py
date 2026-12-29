"""Host-owned write boundary for model-driven self evolution.

Inspection and proposal generation may read every source path that the caller
already exposes. Model initiated writes, patches, and publication must pass
this boundary so control-plane code remains operator-owned.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Iterable


@dataclass(frozen=True, slots=True)
class ProtectionDecision:
    allowed: bool
    path: str
    category: str | None = None
    reason: str = ""


class ProtectedEvolutionPath(PermissionError, ValueError):
    """Raised when a model write targets host-owned control-plane code."""

    def __init__(self, decision: ProtectionDecision):
        self.decision = decision
        super().__init__(decision.reason)


_EXACT: dict[str, str] = {
    "stop_control.py": "stop control",
    "goal_checkpoint.py": "stop and goal control",
    "goal_acceptance.py": "stop and goal acceptance control",
    "goal_checkpoint.py": "stop and goal checkpoint control",
    "execution_lifecycle.py": "stop and lifecycle control",
    "goal_runtime.py": "stop and goal control",
    "runtime_guards.py": "runtime stop guards",
    "approval_preferences.py": "permission policy",
    "boundaries.py": "permission boundaries",
    "host_scope.py": "permission scope",
    "host_scope_api.py": "permission scope",
    "host_scope_cli.py": "permission scope",
    "write_policy.py": "write permission policy",
    "file_guard.py": "write permission guard",
    "tool_execution_safety.py": "tool permission guard",
    "project_memory.py": "user data memory",
    "dialogue_recall.py": "user data memory",
    "day_journal.py": "user data memory",
    "day_journal_api.py": "user data memory",
    "day_journal_events.py": "user data memory",
    "day_journal_directory.py": "user data memory",
    "managed_store.py": "user data memory",
    "release_manager.py": "release and rollback control",
    "self_change.py": "release and rollback control",
    "incident_repair_publish.py": "release and rollback control",
    "self_evolution_auto_runner.py": "experiment verification",
    "self_evolution_verification.py": "experiment verification",
    "self_evolution_preview_test.py": "experiment verification",
    "self_evolution_preview_test_evidence.py": "experiment verification",
    "project_verify.py": "experiment verification",
    "experiment_cases.py": "experiment validation fixtures",
    "experiment_functions.py": "experiment validation functions",
    "experiment_review.py": "experiment validation review",
    "self_evolution_protection.py": "self-evolution protection policy",
    "self_evolution_auto.py": "self-evolution orchestration and patch policy",
    "self_evolution_auto_git.py": "experiment publication broker",
    "self_evolution_draft_check.py": "local verification",
    "self_evolution_draft_apply.py": "controlled adoption",
    "draft-check.cjs": "local verification",
    "self_evolution_draft.py": "isolated source boundary",
    "self_evolution_source_tools.py": "experiment source write boundary",
    "self_evolution_candidate_tools.py": "candidate write boundary",
    "self_evolution_worker.py": "candidate worker control",
    "self_evolution_host.py": "trusted evolution host control",
    "self_evolution_external_handoff.py": "release and rollback control",
    "self_evolution_preview_receipts.py": "release and rollback control",
}

_PREFIXES: tuple[tuple[str, str], ...] = (
    ("self_evolution_merge", "release and rollback control"),
    ("self_evolution_selected_sync", "release and rollback control"),
    ("self_evolution_preview_test", "experiment verification"),
    ("self_evolution_stable_promote", "release and rollback control"),
    ("self_evolution_selected_sync_git", "release and rollback control"),
    ("self_evolution_preview_promote", "release and rollback control"),
    ("self_evolution_preview_sync", "release and rollback control"),
    ("self_evolution_auto_baseline", "experiment verification"),
)


def _normalize(path: str) -> str:
    if type(path) is not str or not path or "\\" in path or "\x00" in path:
        raise ValueError("evolution path must be a non-empty POSIX relative path")
    if path.startswith("/") or path.endswith("/"):
        raise ValueError("evolution path must be relative and canonical")
    normalized = path
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError("evolution path must be relative and canonical")
    return pure.as_posix()


def decision_for_model_write(path: str, *, operation: str = "write") -> ProtectionDecision:
    rel = _normalize(path)
    name = rel.rsplit("/", 1)[-1].casefold()
    parts = tuple(part.casefold() for part in rel.split("/"))
    if "self_evolution_support" in parts and name == "__init__.py":
        category = "self-evolution package initialization"
    elif "day_journal" in parts:
        category = "user data memory"
    else:
        category = "fixed experiment tests" if any(part in {"tests", "test", "__tests__"} for part in parts[:-1]) or name.startswith("test_") or name.endswith("_test.py") else _EXACT.get(name)
    if category is None:
        stem = name.removesuffix(".py")
        for prefix, label in _PREFIXES:
            if stem.startswith(prefix):
                category = label
                break
    if category is None:
        return ProtectionDecision(True, rel)
    return ProtectionDecision(
        False,
        rel,
        category,
        f"model {operation} is blocked for host-owned {category}: {rel}; request an operator review or submit a suggestion",
    )


def guard_model_write(path: str, *, operation: str = "write") -> str:
    decision = decision_for_model_write(path, operation=operation)
    if not decision.allowed:
        raise ProtectedEvolutionPath(decision)
    return decision.path


def guard_model_paths(paths: Iterable[str], *, operation: str = "write") -> tuple[str, ...]:
    normalized = tuple(guard_model_write(path, operation=operation) for path in paths)
    if len({path.casefold() for path in normalized}) != len(normalized):
        raise ValueError("model write paths contain a case-insensitive duplicate")
    return normalized


def suggestion_for(path: str) -> dict[str, str]:
    """Return a safe suggestion envelope; it never authorizes a write."""
    rel = _normalize(path)
    decision = decision_for_model_write(rel, operation="edit")
    if decision.allowed:
        return {"status": "allowed", "path": rel, "suggestion": "Use the normal reviewed experiment workflow."}
    return {"status": "suggestion_only", "path": rel, "category": decision.category or "protected",
            "suggestion": "Describe the desired behavior and ask the operator to review the host-owned change."}


