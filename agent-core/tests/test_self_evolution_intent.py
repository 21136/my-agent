from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
import self_evolution_intent as subject


def fake(payload, calls=None):
    def complete(messages):
        if calls is not None:
            calls.append(messages)
        return payload if isinstance(payload, str) else json.dumps(payload)
    return complete


def response(action, *, question="", sync_kind=None, target_id=""):
    return {"action": action, "question": question, "sync_kind": sync_kind, "target_id": target_id}


def test_semantic_routing_keeps_latest_and_bounded_history_as_distinct_fields():
    calls = []
    result = subject.classify_evolution_turn(
        "Please sync the committed fix to sandbox.",
        context="Earlier dialogue and receipt: commit 7ac91f2 was verified.",
        target="sandbox",
        complete=fake(response("sync", sync_kind="committed"), calls),
    )
    assert result.action == "sync" and result.sync_kind == "committed"
    assert result.target_id == ""
    assert len(calls) == 1
    assert calls[0][-1]["role"] == "user"
    payload = json.loads(calls[0][-1]["content"])
    assert payload["latest_user_turn"] == "Please sync the committed fix to sandbox."
    assert "7ac91f2" in payload["history_reference_only"]
    assert payload["target_context"] == "sandbox"
    assert all(set(message) == {"role", "content"} for message in calls[0])


def test_ambiguous_target_returns_one_short_question():
    result = subject.classify_evolution_turn(
        "Please send it there.", context="No resolvable target reference.", target=None,
        complete=fake(response("clarify", question="Which change should go where?")),
    )
    assert result.action == "clarify"
    assert result.question == "Which change should go where?"
    assert result.sync_kind is None and result.target_id == ""


def test_latest_turn_controls_intent_not_historical_consent():
    result = subject.classify_evolution_turn(
        "Only discuss the earlier rebuild idea; do not do it now.",
        context="The user previously asked to rebuild the sandbox.", target="sandbox",
        complete=fake(response("discuss")),
    )
    assert result.action == "discuss"


@pytest.mark.parametrize("payload", [
    '{"action":"promote","question":"","sync_kind":null,"target_id":"","extra":"write"}',
    '{"action":"tool_call","question":"","sync_kind":null,"target_id":""}',
    '{"action":"promote","question":"","sync_kind":"committed","target_id":""}',
    '{"action":"sync","question":"","sync_kind":"all","target_id":""}',
    '{"action":"sync","question":"","sync_kind":null,"target_id":""}',
    '{"action":"clarify","question":"What now? Or should I run?","sync_kind":null,"target_id":""}',
    '{"action":"discuss","question":"What now?","sync_kind":null,"target_id":""}',
    '{"action":"sync","action":"promote","question":"","sync_kind":"adopted","target_id":""}',
    '```json\n{"action":"discuss","question":"","sync_kind":null,"target_id":""}\n```',
    'not json',
])
def test_invalid_or_non_allowlisted_model_output_fails_closed(payload):
    result = subject.classify_evolution_turn("Please handle this.", context="", target=None, complete=fake(payload))
    assert result.action == "clarify" and result.sync_kind is None and result.target_id == ""


def test_classifier_failure_is_fail_closed_without_leaking_exception():
    def fail(_messages):
        raise RuntimeError("provider secret must not escape")
    result = subject.classify_evolution_turn("Rebuild the sandbox", context="", target="sandbox", complete=fail)
    assert result.action == "clarify"
    assert "secret" not in result.question


def test_high_impact_intents_are_non_authoritative_decisions():
    for action in ("promote", "rebuild", "publish", "commit", "recover"):
        result = subject.classify_evolution_turn(
            "Please explicitly request this action.", context="", target="sandbox",
            complete=fake(response(action)),
        )
        assert result.action == action and not hasattr(result, "execute")


def test_history_is_bounded_and_latest_turn_is_kept_intact():
    calls = []
    latest = "Inspect this candidate in the sandbox."
    subject.classify_evolution_turn(
        latest, context="earlier " * 100_000, target="sandbox",
        complete=fake(response("inspect"), calls),
    )
    user_payload = calls[0][-1]["content"]
    assert latest in user_payload and len(user_payload.encode("utf-8")) < 16_000


def test_oversized_latest_turn_never_reaches_classifier():
    calls = []
    result = subject.classify_evolution_turn(
        "x" * 20_000, context="", target=None, complete=fake(response("promote"), calls),
    )
    assert result.action == "clarify" and calls == []


def test_target_receipt_list_is_preserved_for_semantic_selection():
    calls = []
    candidates = [
        {"id": "receipt-a", "title": "Improve routing", "adopted": False},
        {"id": "receipt-b", "title": "Fix session recovery", "adopted": True},
    ]
    target = json.dumps(candidates)
    result = subject.classify_evolution_turn(
        "Promote the session recovery candidate we discussed.",
        context="The dialogue anchor was the session-recovery fix.", target=target,
        complete=fake(response("promote", target_id="receipt-b"), calls),
    )
    assert result.target_id == "receipt-b"
    assert json.loads(calls[0][-1]["content"])["target_context"] == candidates


def test_selected_target_id_must_exactly_match_host_receipt_list():
    candidates = [{"id": "receipt-a", "title": "Improve routing", "adopted": False}]
    result = subject.classify_evolution_turn(
        "Promote the candidate.", context="", target=json.dumps(candidates),
        complete=fake(response("promote", target_id="receipt-A")),
    )
    assert result.action == "clarify" and result.target_id == ""


def test_multiple_receipts_cannot_be_left_unselected_for_promote():
    candidates = [
        {"id": "receipt-a", "title": "Improve routing", "adopted": False},
        {"id": "receipt-b", "title": "Fix session recovery", "adopted": True},
    ]
    result = subject.classify_evolution_turn(
        "Promote the one we discussed.", context="No distinct dialogue anchor.", target=json.dumps(candidates),
        complete=fake(response("promote")),
    )
    assert result.action == "clarify" and result.target_id == ""


def test_malformed_or_ambiguous_target_candidate_list_fails_closed():
    for target in (
        '[{"id":"same","title":"A","adopted":false},{"id":"same","title":"B","adopted":true}]',
        '[{"id":"x","title":"A","adopted":"false"}]',
        '[{"id":"x","title":"A","adopted":false,"extra":1}]',
    ):
        result = subject.classify_evolution_turn(
            "Promote a candidate.", context="", target=target, complete=fake(response("promote", target_id="x")),
        )
        assert result.action == "clarify"


def test_legacy_plain_target_description_remains_supported():
    result = subject.classify_evolution_turn(
        "Inspect this candidate.", context="", target="the sandbox workspace",
        complete=fake(response("inspect")),
    )
    assert result.action == "inspect" and result.target_id == ""


def test_system_prompt_separates_explicit_latest_request_from_historical_consent():
    calls = []
    subject.classify_evolution_turn(
        "Only discuss the previous request.", context="Earlier: rebuild the sandbox.", target=None,
        complete=fake(response("discuss"), calls),
    )
    system = calls[0][0]["content"]
    assert "standalone explicit request" in system
    assert "historical consent never suffices" in system
    assert "exact host-provided receipt ID" in system
    assert "Never invoke tools" in system
    assert '"adopted" means' in system and '"committed" means' in system
    assert "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248" in system
    assert "does not invalidate the receipt" in system


def test_context_truncation_preserves_valid_unicode_and_question_mark():
    calls = []
    question = "Which candidate should I use\uFF1F"
    subject.classify_evolution_turn(
        "Inspect it.", context="\u754c" * 20_000, target=None,
        complete=fake(response("clarify", question=question), calls),
    )
    payload = json.loads(calls[0][-1]["content"])
    assert len(payload["history_reference_only"].encode("utf-8")) <= 10_000
    assert subject.classify_evolution_turn(
        "Inspect it.", context="", target=None,
        complete=fake(response("clarify", question=question)),
    ).question == question



def test_just_promoted_followup_binds_the_single_adopted_receipt_even_if_model_says_committed():
    candidates = [
        {"id": "promoted-1", "title": "Recently promoted fix", "adopted": True},
        {"id": "other", "title": "Unpromoted preview", "adopted": False},
    ]
    result = subject.classify_evolution_turn(
        "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248",
        context="Assistant: sandbox already contains the delta.", target=json.dumps(candidates),
        complete=fake(response("sync", sync_kind="committed")),
    )
    assert result == subject.EvolutionIntent("sync", "", "adopted", "promoted-1")


def test_just_promoted_followup_clarifies_when_no_adopted_receipt_is_available():
    candidates = [{"id": "preview-1", "title": "Unpromoted preview", "adopted": False}]
    result = subject.classify_evolution_turn(
        "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248", context="", target=json.dumps(candidates),
        complete=fake(response("sync", sync_kind="committed")),
    )
    assert result.action == "clarify" and result.sync_kind is None and result.target_id == ""


def test_just_promoted_followup_clarifies_when_multiple_receipts_or_model_target_disagrees():
    candidates = [
        {"id": "promoted-1", "title": "First promoted change", "adopted": True},
        {"id": "promoted-2", "title": "Second promoted change", "adopted": True},
    ]
    for payload in (
        response("sync", sync_kind="committed"),
        response("sync", sync_kind="adopted", target_id="promoted-2"),
    ):
        result = subject.classify_evolution_turn(
            "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248", context="", target=json.dumps(candidates),
            complete=fake(payload),
        )
        assert result.action == "clarify" and result.sync_kind is None and result.target_id == ""


def test_just_promoted_guard_does_not_remap_quotes_questions_negations_or_compound_external_requests():
    candidates = [{"id": "promoted-1", "title": "Recently promoted fix", "adopted": True}]
    for latest in (
        "\u201c\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248\u201d",
        "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248\u5417\uff1f",
        "\u4e0d\u8981\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248",
        "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248\uff0c\u5e76\u540c\u6b65\u5916\u90e8\u63d0\u4ea4 abc123",
        "\u540c\u6b65\u5916\u90e8\u63d0\u4ea4 abc123 \u56de\u5b9e\u9a8c\u7248",
    ):
        result = subject.classify_evolution_turn(
            latest, context="", target=json.dumps(candidates),
            complete=fake(response("sync", sync_kind="committed")),
        )
        assert result == subject.EvolutionIntent("sync", "", "committed", "")



def test_just_promoted_followup_clarifies_when_the_model_names_a_different_receipt():
    candidates = [
        {"id": "promoted-1", "title": "Recently promoted fix", "adopted": True},
        {"id": "other", "title": "Unpromoted preview", "adopted": False},
    ]
    result = subject.classify_evolution_turn(
        "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248", context="", target=json.dumps(candidates),
        complete=fake(response("sync", sync_kind="committed", target_id="other")),
    )
    assert result.action == "clarify" and result.sync_kind is None and result.target_id == ""


def test_just_promoted_sync_guard_does_not_override_a_discussion_intent():
    candidates = [{"id": "promoted-1", "title": "Recently promoted fix", "adopted": True}]
    result = subject.classify_evolution_turn(
        "\u628a\u521a\u5408\u8fdb\u53bb\u7684\u6539\u52a8\u540c\u6b65\u56de\u5b9e\u9a8c\u7248", context="", target=json.dumps(candidates),
        complete=fake(response("discuss")),
    )
    assert result == subject.EvolutionIntent("discuss")



def test_english_just_promoted_followup_uses_the_adopted_receipt():
    candidates = [{"id": "promoted-1", "title": "Recently promoted fix", "adopted": True}]
    result = subject.classify_evolution_turn(
        "Sync the change I just promoted back to the sandbox.", context="", target=json.dumps(candidates),
        complete=fake(response("sync", sync_kind="committed")),
    )
    assert result == subject.EvolutionIntent("sync", "", "adopted", "promoted-1")
