from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
from self_evolution_support import self_evolution_intent as subject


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


def test_targeted_test_routes_standalone_requests_to_semantically_selected_preview_receipt():
    candidates = [
        {"id": "preview-a", "title": "\u6700\u8fd1\u7f16\u8f91\u7684\u767b\u5f55\u4fee\u590d", "adopted": False},
        {"id": "preview-b", "title": "\u53e6\u4e00\u4e2a\u9884\u89c8", "adopted": False},
    ]
    for latest in ("\u53bb\u6d4b\u8bd5", "\u6d4b\u4e00\u4e0b\u521a\u624d\u6539\u7684", "\u5bf9\u521a\u624d\u7f16\u8f91\u7684\u9884\u89c8\u8dd1\u5b9a\u5411\u56de\u5f52"):
        result = subject.classify_evolution_turn(
            latest, context="Assistant: \u6700\u8fd1\u7f16\u8f91\u7684\u662f\u767b\u5f55\u4fee\u590d\u3002", target=json.dumps(candidates),
            complete=fake(response("test", target_id="preview-a")),
        )
        assert result == subject.EvolutionIntent("test", "", None, "preview-a")


def test_targeted_test_allows_one_unambiguous_preview_to_be_bound_by_host():
    candidates = [{"id": "preview-a", "title": "\u521a\u6539\u7684\u9884\u89c8", "adopted": False}]
    result = subject.classify_evolution_turn(
        "\u6d4b\u4e00\u4e0b\u521a\u624d\u6539\u7684", context="Assistant: \u5df2\u5b8c\u6210\u9884\u89c8\u3002", target=json.dumps(candidates),
        complete=fake(response("test")),
    )
    assert result == subject.EvolutionIntent("test", "", None, "")


def test_targeted_test_requires_unique_unadopted_receipt_and_never_guesses():
    cases = [
        (None, response("test")),
        (json.dumps([
            {"id": "preview-a", "title": "\u5019\u9009 A", "adopted": False},
            {"id": "preview-b", "title": "\u5019\u9009 B", "adopted": False},
        ]), response("test")),
        (json.dumps([{"id": "adopted-a", "title": "\u5df2\u5408\u5165", "adopted": True}]), response("test", target_id="adopted-a")),
        (json.dumps([{"id": "preview-a", "title": "\u9884\u89c8", "adopted": False}]), response("test", target_id="unknown")),
    ]
    for target, payload in cases:
        result = subject.classify_evolution_turn(
            "\u53bb\u6d4b\u8bd5", context="\u521a\u624d\u5bf9\u8bdd\u6709\u591a\u4e2a\u53ef\u80fd\u7684\u6539\u52a8\u3002", target=target, complete=fake(payload),
        )
        assert result.action == "clarify" and result.target_id == ""


def test_targeted_test_obeys_quoted_negated_question_and_discussion_intents():
    candidates = json.dumps([{"id": "preview-a", "title": "\u9884\u89c8", "adopted": False}])
    cases = [
        ("\u4ed6\u8bf4\u2018\u53bb\u6d4b\u8bd5\u2019\uff0c\u6211\u53ea\u662f\u5f15\u7528\u8fd9\u53e5\u8bdd\u3002", response("test", target_id="preview-a")),
        ("\u4e0d\u8981\u53bb\u6d4b\u8bd5\u3002", response("test", target_id="preview-a")),
        ("\u8981\u4e0d\u8981\u53bb\u6d4b\u8bd5\uff1f", response("test", target_id="preview-a")),
    ]
    for latest, payload in cases:
        result = subject.classify_evolution_turn(
            latest, context="", target=candidates, complete=fake(payload),
        )
        assert result.action == "clarify" and result.target_id == ""
    discussion = subject.classify_evolution_turn(
        "\u6211\u4eec\u5148\u8ba8\u8bba\u4e00\u4e0b\u6d4b\u8bd5\u65b9\u6848\u3002", context="", target=candidates, complete=fake(response("discuss")),
    )
    assert discussion == subject.EvolutionIntent("discuss")


def test_live_external_service_only_request_is_not_relabelled_as_local_regression():
    candidates = json.dumps([{"id": "preview-a", "title": "\u9884\u89c8", "adopted": False}])
    calls = []
    latest = "\u53ea\u68c0\u67e5\u7ebf\u4e0a MCP \u670d\u52a1\u662f\u5426\u53ef\u7528\uff0c\u4e0d\u8dd1\u672c\u5730\u56de\u5f52\u3002"
    result = subject.classify_evolution_turn(
        latest, context="", target=candidates,
        complete=fake(response("clarify", question="\u4f60\u8981\u68c0\u67e5\u7ebf\u4e0a\u670d\u52a1\uff0c\u8fd8\u662f\u6d4b\u8bd5\u672c\u5730\u9884\u89c8\uff1f"), calls),
    )
    assert result.action == "clarify" and result.target_id == ""
    assert "test" in calls[0][0]["content"] and "live external service" in calls[0][0]["content"]
    assert json.loads(calls[0][-1]["content"])["latest_user_turn"] == latest


def test_targeted_test_accepts_quoted_receipt_title_and_unrelated_negation():
    candidates = json.dumps([{"id": "calculator-preview", "title": "\u8ba1\u7b97\u5668", "adopted": False}])
    latest = "\u6d4b\u8bd5\u4e00\u4e0b\u300c\u8ba1\u7b97\u5668\u300d\uff0c\u4e0d\u8981\u5408\u5165"
    calls = []
    result = subject.classify_evolution_turn(
        latest, context="\u6700\u8fd1\u5b8c\u6210\u8ba1\u7b97\u5668\u9884\u89c8", target=candidates,
        complete=fake(response("test", target_id="calculator-preview"), calls),
    )
    assert result == subject.EvolutionIntent("test", "", None, "calculator-preview")
    assert "- action: one of" in calls[0][0]["content"]
    assert "test" in calls[0][0]["content"].split("- action: one of", 1)[1].splitlines()[0]


def test_targeted_test_still_rejects_whole_quoted_or_directly_negated_test_instruction():
    candidates = json.dumps([{"id": "preview-a", "title": "\u9884\u89c8", "adopted": False}])
    for latest in ("\u201c\u53bb\u6d4b\u8bd5\u201d", "\u4e0d\u8981\u53bb\u6d4b\u8bd5", "\u522b\u8dd1\u56de\u5f52"):
        result = subject.classify_evolution_turn(
            latest, context="", target=candidates,
            complete=fake(response("test", target_id="preview-a")),
        )
        assert result.action == "clarify" and result.target_id == ""


def test_external_handoff_uses_separate_exact_commit_candidates_and_title_selection():
    candidates = [{"commit": "a" * 40, "title": "\u4fee\u590d\u767b\u5f55\u56de\u8df3"}]
    calls = []
    result = subject.classify_evolution_turn(
        "\u628a\u4fee\u590d\u767b\u5f55\u56de\u8df3\u8fd9\u4e2a\u5916\u90e8\u5019\u9009\u5e26\u8fdb\u7a33\u5b9a\u7248\u3002", context="", target=None,
        external_candidates=candidates,
        complete=fake(response("handoff", target_id="a" * 40), calls),
    )
    assert result == subject.EvolutionIntent("handoff", "", None, "a" * 40)
    payload = json.loads(calls[0][-1]["content"])
    assert payload["target_context"] is None
    assert payload["external_candidates"] == candidates


@pytest.mark.parametrize("latest", ['不要把登录回跳带进稳定版。', '要把登录回跳带进稳定版吗？', '他说‘把登录回跳带进稳定版’，我只是在引用。', '把登录回跳带进稳定版，并重建实验区。'])
def test_external_handoff_rejects_negated_quoted_question_or_mixed_intents(latest):
    candidates = [{"commit": "a" * 40, "title": "\u4fee\u590d\u767b\u5f55\u56de\u8df3"}]
    result = subject.classify_evolution_turn(
        latest, context="", target=None, external_candidates=candidates,
        complete=fake(response("handoff", target_id="a" * 40)),
    )
    assert result.action == "clarify" and result.target_id == ""


def test_external_handoff_requires_exact_known_full_commit_and_separate_context():
    candidates = [{"commit": "a" * 40, "title": "\u4fee\u590d\u767b\u5f55\u56de\u8df3"}]
    for target_id in ("a" * 12, "b" * 40, ""):
        result = subject.classify_evolution_turn(
            "\u628a\u4fee\u590d\u767b\u5f55\u56de\u8df3\u8fd9\u4e2a\u5916\u90e8\u5019\u9009\u5e26\u8fdb\u7a33\u5b9a\u7248\u3002", context="", target=None,
            external_candidates=candidates,
            complete=fake(response("handoff", target_id=target_id)),
        )
        assert result.action == "clarify" and result.target_id == ""


def test_external_handoff_allows_quotes_around_a_listed_title_only():
    candidates = [{"commit": "a" * 40, "title": "\u64a4\u56de\u673a\u5236\u4fee\u590d"}]
    accepted = subject.classify_evolution_turn(
        "\u628a\u5916\u90e8\u5019\u9009\u300c\u64a4\u56de\u673a\u5236\u4fee\u590d\u300d\u5408\u5165\u7a33\u5b9a\u7248",
        context="", target=None, external_candidates=candidates,
        complete=fake(response("handoff", target_id="a" * 40)),
    )
    assert accepted.action == "handoff"
    quoted_request = subject.classify_evolution_turn(
        "\u201c\u628a\u5916\u90e8\u5019\u9009\u64a4\u56de\u673a\u5236\u4fee\u590d\u5408\u5165\u7a33\u5b9a\u7248\u201d",
        context="", target=None, external_candidates=candidates,
        complete=fake(response("handoff", target_id="a" * 40)),
    )
    assert quoted_request.action == "clarify"


def test_external_handoff_rejects_duplicate_candidate_titles_as_ambiguous():
    candidates = [
        {"commit": "a" * 40, "title": "\u91cd\u590d\u6807\u9898"},
        {"commit": "b" * 40, "title": "\u91cd\u590d\u6807\u9898"},
    ]
    result = subject.classify_evolution_turn(
        "\u628a\u5916\u90e8\u5019\u9009\u91cd\u590d\u6807\u9898\u5408\u5165\u7a33\u5b9a\u7248",
        context="", target=None, external_candidates=candidates,
        complete=fake(response("handoff", target_id="a" * 40)),
    )
    assert result.action == "clarify" and result.target_id == ""


def test_canonical_external_handoff_is_deterministic_and_does_not_wait_for_model():
    candidates = [{"commit": "a" * 40, "title": "\u64a4\u56de\u673a\u5236\u4fee\u590d"}]
    def unavailable(_messages):
        raise AssertionError("canonical handoff must not depend on model availability")
    result = subject.classify_evolution_turn(
        "\u628a\u5916\u90e8\u5019\u9009\u300c\u64a4\u56de\u673a\u5236\u4fee\u590d\u300d\u5408\u5165\u7a33\u5b9a\u7248",
        context="", target=None, external_candidates=candidates, complete=unavailable,
    )
    assert result == subject.EvolutionIntent("handoff", "", None, "a" * 40)


def test_explicit_external_handoff_cannot_fall_through_to_preview_or_expose_list_without_match():
    candidates = [{"commit": "a" * 40, "title": "\u64a4\u56de\u673a\u5236\u4fee\u590d"}]
    calls = []
    result = subject.classify_evolution_turn(
        "\u8bf7\u628a\u5916\u90e8\u5019\u9009\u64a4\u56de\u673a\u5236\u4fee\u590d\u653e\u5230\u7a33\u5b9a\u7248",
        context="", target=None, external_candidates=candidates,
        complete=fake(response("preview"), calls),
    )
    assert result.action == "clarify" and result.target_id == ""
    ordinary_calls = []
    ordinary = subject.classify_evolution_turn(
        "\u4fee\u590d\u4e00\u4e2a\u666e\u901a\u95ee\u9898", context="", target=None,
        external_candidates=candidates, complete=fake(response("preview"), ordinary_calls),
    )
    assert ordinary.action == "preview"
    assert json.loads(ordinary_calls[0][-1]["content"])["external_candidates"] == []


def test_missing_explicit_external_target_never_routes_to_preview_and_fallback_is_chinese():
    calls = []
    result = subject.classify_evolution_turn(
        "\u628a\u5916\u90e8\u5019\u9009\u5408\u5165\u7a33\u5b9a\u7248", context="", target=None,
        external_candidates=(), complete=fake(response("preview"), calls),
    )
    assert result.action == "clarify" and calls == []
    failed = subject.classify_evolution_turn(
        "\u4fee\u590d\u666e\u901a\u95ee\u9898", context="", target=None,
        complete=lambda _messages: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
    )
    assert failed.action == "clarify" and "\u8bf7" in failed.question


def test_large_host_candidate_list_only_sends_exact_latest_title_matches():
    candidates = [{"commit": f"{index:040x}", "title": f"candidate-{index}"} for index in range(40)]
    calls = []
    result = subject.classify_evolution_turn(
        "\u628a\u5916\u90e8\u5019\u9009 candidate-39 merge stable", context="", target=None,
        external_candidates=candidates, complete=fake(response("handoff", target_id=f"{39:040x}"), calls),
    )
    assert result.action == "handoff"
    payload = json.loads(calls[0][-1]["content"])
    assert payload["external_candidates"] == [candidates[39]]


def test_semantic_external_handoff_also_clarifies_when_same_title_matches_preview_receipt():
    title = "\u64a4\u56de\u673a\u5236\u4fee\u590d"
    receipt = [{"id": "receipt-1", "title": title, "adopted": False}]
    external = [{"commit": "a" * 40, "title": title}]
    result = subject.classify_evolution_turn(
        "\u8bf7\u628a\u5916\u90e8\u5019\u9009\u64a4\u56de\u673a\u5236\u4fee\u590d\u653e\u5230\u7a33\u5b9a\u7248",
        context="", target=json.dumps(receipt), external_candidates=external,
        complete=fake(response("handoff", target_id="a" * 40)),
    )
    assert result.action == "clarify" and result.target_id == ""


def test_unavailable_external_listing_fails_closed_for_stable_merge_but_keeps_ordinary_route():
    calls = []
    blocked = subject.classify_evolution_turn(
        "\u628a\u64a4\u56de\u673a\u5236\u4fee\u590d\u5408\u5165\u7a33\u5b9a\u7248", context="", target=None,
        external_candidates=None, complete=fake(response("preview"), calls),
    )
    assert blocked.action == "clarify" and calls == []
    ordinary = subject.classify_evolution_turn(
        "\u4fee\u590d\u666e\u901a\u95ee\u9898", context="", target=None,
        external_candidates=None, complete=fake(response("preview")),
    )
    assert ordinary.action == "preview"


def test_invalid_external_candidate_context_fails_closed():
    for candidates in ([{"commit": "a" * 12, "title": "short"}], [{"commit": "a" * 40, "title": ""}], [{"id": "a" * 40, "title": "wrong shape"}]):
        result = subject.classify_evolution_turn(
            "\u628a\u8fd9\u4e2a\u5916\u90e8\u5019\u9009\u5e26\u8fdb\u7a33\u5b9a\u7248\u3002", context="", target=None,
            external_candidates=candidates, complete=fake(response("handoff", target_id="a" * 40)),
        )
        assert result.action == "clarify"
