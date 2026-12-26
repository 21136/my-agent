from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from self_evolution_protection import (ProtectedEvolutionPath, decision_for_model_write,
                                       guard_model_paths, suggestion_for)


@pytest.mark.parametrize("path", [
    "agent-core/stop_control.py",
    "agent-core/goal_checkpoint.py",
    "agent-core/goal_acceptance.py",
    "agent-core/approval_preferences.py",
    "agent-core/project_memory.py",
    "agent-core/release_manager.py",
    "agent-core/self_evolution_auto_runner.py",
    "agent-core/self_evolution_preview_promote.py",
    "agent-core/tests/test_goal_checkpoint.py",
    "agent-core/self_evolution_auto_git.py",
])
def test_model_write_is_blocked_for_host_owned_control_plane(path):
    decision = decision_for_model_write(path)
    assert decision.allowed is False
    with pytest.raises(ProtectedEvolutionPath):
        guard_model_paths([path])


def test_normal_experiment_source_remains_writable():
    assert guard_model_paths(["agent-core/example_feature.py"]) == ("agent-core/example_feature.py",)


def test_read_and_suggestion_remain_available_for_protected_path():
    result = suggestion_for("agent-core/stop_control.py")
    assert result["status"] == "suggestion_only"
    assert result["category"] == "stop control"


def test_path_traversal_and_absolute_paths_are_rejected():
    for path in ("agent-core/../release_manager.py", "/agent-core/stop_control.py", "agent-core/stop_control.py/"):
        with pytest.raises(ValueError):
            decision_for_model_write(path)



def test_automatic_patch_rejects_protected_goal_and_stop_paths():
    from self_evolution_auto import _patch

    for protected in (
        "agent-core/goal_checkpoint.py",
        "agent-core/goal_acceptance.py",
        "agent-core/stop_control.py",
    ):
        with pytest.raises(ProtectedEvolutionPath):
            _patch({
                "action": "edit", "message": "change control",
                "edits": [{"path": protected, "before": "old", "after": "new"}],
            }, {protected: "old"})


def test_preview_publication_entry_rejects_protected_control_path():
    from self_evolution_preview_promote import promote_preview

    verify_calls = []
    result = promote_preview(
        Path("/not-opened"),
        {"agent-core/stop_control.py": (b"before", b"after")},
        verify=lambda _candidate: verify_calls.append(True) or True,
        approve=lambda _summary: True,
        cancelled=lambda: False,
    )
    assert result["status"] == "failed"
    assert not verify_calls
