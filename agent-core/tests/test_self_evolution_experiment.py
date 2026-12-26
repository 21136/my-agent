from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from self_evolution_auto import AutoEvolution, AutoPolicy, PendingEvolution
from self_evolution_auto_runner import _parse_evidence


class Repo:
    def __init__(self):
        self.publishes = []

    def head(self):
        return "base"

    def source(self, base, paths):
        return {"agent-core/behavior.py": "def answer():\n    return 1\n"}

    def archive(self, tree, paths):
        return str(tree).encode()

    def prepare(self, base, changes):
        return "candidate-tree"

    def publish(self, base, tree, message):
        self.publishes.append((base, tree, message))
        return "a" * 40


class Verifier:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.runs = []

    def preflight(self):
        pass

    def run(self, archive, *, cancelled):
        self.runs.append(archive)
        value = next(self.outcomes)
        if isinstance(value, dict):
            return SimpleNamespace(passed=all(x == "passed" for x in value.values()), summary="evidence",
                                   return_code=int("failed" in value.values()), test_results=value, evidence_complete=True)
        return SimpleNamespace(passed=value, summary="legacy without detail")


def make_service(tmp_path, outcomes, responses, *, pending=None):
    root = tmp_path / "sandbox"
    root.mkdir(exist_ok=True)
    target = tmp_path / "target"
    target.mkdir(exist_ok=True)
    policy = AutoPolicy(target, tmp_path, "test-model", "sha256:" + "1" * 64,
                        ("agent-core/behavior.py",),
                        ("agent-core/behavior.py", "agent-core/tests/test_behavior.py"),
                        ("agent-core/tests/test_behavior.py",), 1, 10)
    repo, verifier = Repo(), Verifier(outcomes)
    answers = iter(responses)

    def complete(messages, model_id):
        return json.dumps(next(answers))

    auto = AutoEvolution(policy, complete, open_repo=lambda *_: repo,
                         make_verifier=lambda _: verifier, pending=pending,
                         session_id="session-a")
    return auto, repo, verifier


def edit():
    return {"action": "edit", "message": "change behavior", "edits": [
        {"path": "agent-core/behavior.py", "before": "return 1", "after": "return 2"}]}


def accepted():
    return {"decision": "accept", "reason": "comparison accepted"}


def test_experiment_publishes_only_provable_improvement_and_keeps_pending(tmp_path):
    pending = PendingEvolution()
    auto, repo, _ = make_service(tmp_path,
        [{"test_a": "failed", "test_b": "passed"}, {"test_a": "passed", "test_b": "passed"}],
        [edit(), accepted()], pending=pending)
    result = auto.run_experiment("repair behavior")
    assert result.status == "published" and result.commit == "a" * 40
    assert result.stable_commit is None
    assert result.comparison["improvements"] == ["test_a"]
    assert result.comparison["regressions"] == []
    assert pending.get("session-a") == (result.commit, result.detail)
    assert auto.run_experiment("again").status == "busy"
    assert len(repo.publishes) == 1
    json.dumps(result.comparison)


def test_experiment_rejects_regression(tmp_path):
    auto, repo, _ = make_service(tmp_path,
        [{"test_a": "failed", "test_b": "passed"}, {"test_a": "passed", "test_b": "failed"}],
        [edit()])
    result = auto.run_experiment("repair")
    assert result.status == "failed" and result.comparison["regressions"] == ["test_b"]
    assert not repo.publishes


def test_experiment_rejects_no_improvement_and_different_sets(tmp_path):
    auto, repo, _ = make_service(tmp_path,
        [{"test_a": "failed"}, {"test_a": "failed"}], [edit()])
    assert auto.run_experiment("repair").comparison["improvements"] == []
    assert not repo.publishes

    auto, repo, _ = make_service(tmp_path,
        [{"test_a": "failed"}, {"test_b": "passed"}], [edit()])
    result = auto.run_experiment("repair")
    assert result.comparison is None and not repo.publishes


def test_experiment_rejects_missing_baseline_evidence(tmp_path):
    auto, repo, verifier = make_service(tmp_path, [True], [])
    result = auto.run_experiment("repair")
    assert result.status == "blocked" and not repo.publishes
    assert verifier.runs == [b"base"]


def test_experiment_short_circuits_when_baseline_has_no_failures(tmp_path):
    auto, repo, verifier = make_service(tmp_path, [{"test_a": "passed"}], [])
    result = auto.run_experiment("repair")
    assert result.status == "no_change"
    assert result.comparison["reason"] == "baseline_has_no_failures"
    assert len(verifier.runs) == 1 and not repo.publishes


def test_ordinary_run_keeps_legacy_verifier_contract(tmp_path):
    auto, repo, _ = make_service(tmp_path, [True, True], [edit(), accepted()])
    result = auto.run("repair")
    assert result.status == "published" and result.comparison is None
    assert len(repo.publishes) == 1


def test_experiment_obeys_shared_busy_lock_without_touching_pending(tmp_path):
    pending = PendingEvolution()
    pending.record("session-a", "c" * 40, "keep")
    auto, repo, _ = make_service(tmp_path, [], [], pending=pending)
    assert auto._active.acquire(blocking=False)
    try:
        result = auto.run_experiment("repair")
    finally:
        auto._active.release()
    assert result.status == "busy" and pending.get("session-a") == ("c" * 40, "keep")
    assert not repo.publishes


@pytest.mark.parametrize("payload", [
    '{"collection_complete":true,"collection_errors":false,"collected":["a"],"tests":{"a":"passed"}}',
    '{"collection_complete":true,"collection_errors":0,"collected":["a","a"],"tests":{"a":"passed"}}',
    '{"collection_complete":true,"collection_errors":0,"collected":["a","b"],"tests":{"a":"passed"}}',
    '{"collection_complete":true,"collection_errors":0,"collected":["a"],"tests":{"a":"passed","a":"failed"}}',
    '{"collection_complete":true,"collection_errors":0,"collected":["a"],"tests":{"a":"skipped"}}',
    '{"collection_complete":true,"collection_errors":0,"collected":["a"],"tests":{"a":[]}}',
])
def test_runner_evidence_parser_fails_closed(payload):
    result, complete = _parse_evidence([f"CODEX_VERIFY_EVIDENCE:token:0:{payload}"], "token", 0)
    assert not complete
    assert result is None or type(result) is dict


def test_runner_evidence_parser_accepts_exact_complete_payload():
    payload = '{"collection_complete":true,"collection_errors":0,"collected":["a"],"tests":{"a":"failed"}}'
    results, complete = _parse_evidence([f"CODEX_VERIFY_EVIDENCE:token:1:{payload}"], "token", 1)
    assert complete and results == {"a": "failed"}
    assert _parse_evidence([], "token", 0) == (None, False)