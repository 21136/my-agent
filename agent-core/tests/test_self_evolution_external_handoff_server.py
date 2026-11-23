from __future__ import annotations

import sys
import types

from server import WsSessionHandler


def test_external_handoff_shows_exact_diff_and_uses_host_image(monkeypatch):
    candidate = types.SimpleNamespace(commit="a" * 40, title="\u64a4\u56de\u673a\u5236\u4fee\u590d")
    seen = {}

    def promote(root, commit, *, image, approve, cancelled):
        seen.update(root=root, commit=commit, image=image, cancelled=cancelled)
        approval = "External handoff: \u64a4\u56de\u673a\u5236\u4fee\u590d\nCandidate commit: " + commit + "\nExact projected diff: diff --git ...\n+trusted diff"
        assert approve(approval)
        return types.SimpleNamespace(status="promoted", detail="verified", commit="b" * 40)

    monkeypatch.setitem(sys.modules, "self_evolution_external_handoff", types.SimpleNamespace(
        promote_external_candidate=promote,
    ))
    previews = []
    result = WsSessionHandler._execute_external_candidate_handoff(
        object(), candidate, image="sha256:" + "c" * 64,
        confirmed=lambda preview: previews.append(preview) or True,
        cancelled=lambda: False,
    )
    assert seen["commit"] == candidate.commit
    assert seen["image"] == "sha256:" + "c" * 64
    assert previews == ["External handoff: \u64a4\u56de\u673a\u5236\u4fee\u590d\nCandidate commit: " + candidate.commit + "\nExact projected diff: diff --git ...\n+trusted diff"]
    assert "diff --git" in previews[0] and previews[0].count("External handoff:") == 1
    assert "b" * 12 in result and "\u5df2\u901a\u8fc7\u9694\u79bb\u8bed\u6cd5\u68c0\u67e5\u5e76\u5408\u5165\u7a33\u5b9a\u7248" in result


def test_external_handoff_reports_already_present_without_claiming_a_new_merge(monkeypatch):
    candidate = types.SimpleNamespace(commit="a" * 40, title="already present")
    monkeypatch.setitem(sys.modules, "self_evolution_external_handoff", types.SimpleNamespace(
        promote_external_candidate=lambda *_args, **_kwargs: types.SimpleNamespace(
            status="no_change", detail="already present", commit="a" * 40,
        ),
    ))
    result = WsSessionHandler._execute_external_candidate_handoff(
        object(), candidate, image="sha256:" + "c" * 64,
        confirmed=lambda _preview: True, cancelled=lambda: False,
    )
    assert "\u5df2\u5728\u7a33\u5b9a\u7248" in result
    assert "\u65e0\u9700\u91cd\u590d\u5408\u5165" in result


def test_external_handoff_cancelled_confirmation_does_not_report_success(monkeypatch):
    candidate = types.SimpleNamespace(commit="a" * 40, title="candidate")
    def promote(_root, _commit, *, approve, **_kwargs):
        assert not approve("exact diff")
        return types.SimpleNamespace(status="blocked", detail="exact projected diff was not approved", commit=None)
    monkeypatch.setitem(sys.modules, "self_evolution_external_handoff", types.SimpleNamespace(
        promote_external_candidate=promote,
    ))
    result = WsSessionHandler._execute_external_candidate_handoff(
        object(), candidate, image="sha256:" + "c" * 64,
        confirmed=lambda _preview: False, cancelled=lambda: False,
    )
    assert "\u672a\u5408\u5165" in result
    assert "\u7a33\u5b9a\u7248\u6ca1\u6709\u56e0\u672c\u6b21\u8bf7\u6c42\u5199\u5165" in result



def test_dedicated_session_resolves_title_and_executes_directly_under_shared_host_route(monkeypatch, tmp_path):
    import json
    import threading
    from pathlib import Path

    import server

    stable = tmp_path / "stable"
    stable.mkdir()
    (stable / "agent-core").mkdir()
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    candidate = types.SimpleNamespace(commit="a" * 40, title="\u64a4\u56de\u673a\u5236\u4fee\u590d")
    seen = {}

    def list_candidates(root):
        seen["listed_root"] = root
        return (candidate,)

    def promote(root, commit, *, image, approve, cancelled):
        seen.update(root=root, commit=commit, image=image)
        assert approve("External handoff: candidate\nExact projected diff follows: exact reviewed diff")
        return types.SimpleNamespace(status="promoted", detail="verification passed", commit="b" * 40)

    monkeypatch.setitem(sys.modules, "self_evolution_external_handoff", types.SimpleNamespace(
        list_external_candidates=list_candidates,
        promote_external_candidate=promote,
    ))

    class Store:
        def __init__(self, *_args):
            pass
        def list_recent(self, _session_id):
            return ()
    monkeypatch.setitem(sys.modules, "self_evolution_preview_receipts", types.SimpleNamespace(
        PreviewReceiptStore=Store,
    ))

    class Auto:
        policy = types.SimpleNamespace(test_image="sha256:" + "c" * 64)
        def _complete(self, messages, _model):
            payload = json.loads(messages[-1]["content"])
            assert payload["external_candidates"] == [{"commit": candidate.commit, "title": candidate.title}]
            return json.dumps({"action": "handoff", "question": "", "sync_kind": None,
                               "target_id": candidate.commit})

    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler.paths = types.SimpleNamespace(data=tmp_path, agent_root=stable)
    handler._auto_pending = {}
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: Auto()
    previews = []
    bridge = types.SimpleNamespace(
        cancel_event=threading.Event(), _connection_closed=threading.Event(),
        confirm_fn=lambda preview, _allow_all: previews.append(preview) or "y",
        emit_turn_event=lambda _event: None,
    )
    turn = handler._make_self_evolution_chat_turn(
        bridge, types.SimpleNamespace(conversation_id="external-handoff-session"),
        "\u628a\u5916\u90e8\u5019\u9009\u300c\u64a4\u56de\u673a\u5236\u4fee\u590d\u300d\u5408\u5165\u7a33\u5b9a\u7248",
        allow_tools=True, request_id="external-handoff-request",
    )
    prepared = turn.prepare([{"role": "user", "content": "request"}])
    assert prepared.reply and "\u5df2\u901a\u8fc7\u9694\u79bb\u8bed\u6cd5\u68c0\u67e5\u5e76\u5408\u5165\u7a33\u5b9a\u7248" in prepared.reply
    assert seen["listed_root"] == stable and seen["root"] == stable
    assert seen["commit"] == candidate.commit and seen["image"] == Auto.policy.test_image
    assert previews == ["External handoff: candidate\nExact projected diff follows: exact reviewed diff"]
    assert previews[0].count("External handoff:") == 1
