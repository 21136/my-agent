from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from context import _truncate_tool_output_semantically
from context_evolution import BASELINE, EVIDENCE, apply_policy, choose_policy, evaluate


def session_at(tmp_path: Path, name: str = "one") -> SimpleNamespace:
    root = tmp_path / "data" / "sessions" / name
    root.mkdir(parents=True)
    return SimpleNamespace(session_dir=root, paths=SimpleNamespace(agent_root=tmp_path, data=tmp_path / "data"))


def evidence_fixture() -> tuple[list[dict[str, str]], str]:
    noise = "routine scan output with no issue\n" * 500
    path = "workspace/project/report.py"
    config_evidence = "CONFIG EVIDENCE: workspace/project/critical_config.py has retry_budget=3\n"
    error = "ERROR: permission denied while writing workspace/project/report.py; exit code 13\n"
    tools = [
        {"role": "tool", "tool_call_id": "call-a", "content": noise + config_evidence + noise + error + noise},
    ]
    user = [{"role": "user", "content": "Fix workspace/project/report.py and inspect workspace/project/critical_config.py retry_budget=3; preserve the permission-denied failure and exit code 13."}]
    digest = "已修复 workspace/project/report.py；critical_config.py 的 retry_budget=3 仍待核对；permission denied，exit code 13。"
    return [*user, *tools], digest


def test_policy_requires_repeated_same_budget_evidence_gain_and_is_session_local(tmp_path: Path) -> None:
    one = session_at(tmp_path, "one")
    two = session_at(tmp_path, "two")
    messages, body = evidence_fixture()
    assert choose_policy(one) == BASELINE
    unchanged = apply_policy(one, messages)
    assert unchanged is messages, "baseline must leave existing trimming inputs untouched"

    first = evaluate(one, messages, body, mechanical=False)
    assert first["ok"] is True
    assert first["metrics"][BASELINE]["chars_used"] == len(_truncate_tool_output_semantically(messages[1]["content"], 4000))
    assert first["metrics"][BASELINE]["chars_budget"] == first["metrics"][EVIDENCE]["chars_budget"] == 4000
    for i in range(6):
        result = evaluate(one, messages, body, mechanical=False)
        assert result["ok"] is True
        assert result["selected_policy"] == BASELINE
    result = evaluate(one, messages, body, mechanical=False)
    assert result["selected_policy"] == EVIDENCE
    assert result["metrics"][EVIDENCE]["coverage"] >= result["metrics"][BASELINE]["coverage"] + 0.10
    assert choose_policy(one) == EVIDENCE
    assert choose_policy(two) == BASELINE

    applied = apply_policy(one, messages)
    assert applied is not messages
    assert applied[0] is messages[0], "non-tool messages are unchanged"
    assert "permission denied" in applied[1]["content"].lower()
    assert len(applied[1]["content"]) <= 4000

    state = json.loads((one.session_dir / "context_evolution.json").read_text(encoding="utf-8"))
    serialized = json.dumps(state, ensure_ascii=False)
    for private in (body, messages[0]["content"], messages[1]["content"][:120]):
        assert private not in serialized, "only metrics and hashes may be persisted"
    assert len(state["history"]) == 8


def test_digest_is_scoring_target_not_evidence_selection_input(tmp_path: Path) -> None:
    session = session_at(tmp_path)
    secret = "TARGET_ONLY_UNIQUE_MARKER_72"
    text = "opening\n" + "noise line\n" * 400 + secret + "\n" + "ending\n" * 400
    messages = [
        {"role": "user", "content": "Please inspect the ordinary output."},
        {"role": "tool", "tool_call_id": "call", "content": text},
    ]
    # The target digest mentions a middle-only token that no user message selected.
    result = evaluate(session, messages, "Summary includes " + secret)
    assert result["ok"]
    assert result["metrics"][EVIDENCE]["evidence_total"] > 0
    assert result["metrics"][EVIDENCE]["evidence_hits"] == 0


def test_mechanical_or_recently_degraded_evaluation_falls_back_to_baseline(tmp_path: Path) -> None:
    session = session_at(tmp_path)
    messages, body = evidence_fixture()
    for _ in range(8):
        evaluate(session, messages, body)
    assert choose_policy(session) == EVIDENCE
    evaluate(session, messages, body, mechanical=True)
    assert choose_policy(session) == BASELINE
    state = json.loads((session.session_dir / "context_evolution.json").read_text(encoding="utf-8"))
    assert state["selection_reason"] == "latest_evaluation_not_applicable"


def test_missing_or_corrupt_state_fails_closed_without_cross_session_write(tmp_path: Path) -> None:
    session = session_at(tmp_path)
    assert choose_policy(session) == BASELINE
    path = session.session_dir / "context_evolution.json"
    path.write_text("not json", encoding="utf-8")
    assert choose_policy(session) == BASELINE
    result = evaluate(session, [], "some body")
    assert result["ok"] is False
    assert path.read_text(encoding="utf-8") == "not json", "corrupt state is not overwritten"
