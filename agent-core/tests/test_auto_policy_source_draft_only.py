from __future__ import annotations

import json
from pathlib import Path

import pytest

from self_evolution_auto import AutoPolicy


def _policy_fixture(tmp_path: Path, editable_files: list[str]) -> tuple[Path, Path]:
    source_root = tmp_path / "my-agent-main" / ".worktrees" / "sandbox"
    source_root.mkdir(parents=True)
    target_root = tmp_path / "my-agent-auto-target"
    target_root.mkdir()
    policy_path = tmp_path / "auto-policy.json"
    policy_path.write_text(json.dumps({
        "schema": "self-evolution-auto.v1",
        "target_root": str(target_root),
        "model_id": "configured-test-model",
        "test_image": "sha256:" + "1" * 64,
        "editable_files": editable_files,
        "verification_files": [
            "agent-core/execution_lifecycle.py",
            "agent-core/tests/test_execution_lifecycle.py",
        ],
        "tests": ["agent-core/tests/test_execution_lifecycle.py"],
        "max_attempts": 2,
        "test_timeout_sec": 30,
    }), encoding="utf-8")
    return policy_path, source_root


def test_source_draft_only_strips_legacy_protected_editable_path(tmp_path: Path) -> None:
    policy_path, source_root = _policy_fixture(
        tmp_path, ["agent-core/execution_lifecycle.py"],
    )

    policy = AutoPolicy.load(
        policy_path, source_root=source_root, source_draft_only=True,
    )

    assert policy.editable_files == ()


def test_default_policy_load_still_rejects_legacy_protected_editable_path(tmp_path: Path) -> None:
    policy_path, source_root = _policy_fixture(
        tmp_path, ["agent-core/execution_lifecycle.py"],
    )

    with pytest.raises(ValueError):
        AutoPolicy.load(policy_path, source_root=source_root)


def test_source_draft_only_still_rejects_illegal_paths(tmp_path: Path) -> None:
    policy_path, source_root = _policy_fixture(
        tmp_path, ["agent-core/../secret.py"],
    )

    with pytest.raises(ValueError):
        AutoPolicy.load(
            policy_path, source_root=source_root, source_draft_only=True,
        )
