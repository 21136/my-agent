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



def test_external_review_list_and_dismiss_use_rpc_correlation_not_internal_request_id(tmp_path):
    import threading
    from pathlib import Path
    from server import WsBridge
    from session import Session, SessionMeta
    from self_evolution_external_review_store import ExternalHandoffReviewStore

    session = Session("same-session", tmp_path, "", SessionMeta(), [], None)
    store = ExternalHandoffReviewStore(tmp_path / "reviews.sqlite3")
    internal_id = "00000000-0000-4000-8000-000000000011"
    rpc_id = "00000000-0000-4000-8000-000000000012"
    commit = "a" * 40
    store.save_pending(session.conversation_id, internal_id, commit, "Candidate")
    store.mark_pending(session.conversation_id, internal_id, commit)

    handler = object.__new__(__import__("server").WsSessionHandler)
    handler._auto_stable_launcher = True
    handler.self_evolution_auto_token = "b" * 64
    handler._external_handoff_review_store = store
    handler._uses_dedicated_evolution_chat = lambda: True
    events = []
    bridge = WsBridge(emit=events.append, paths=None)
    bridge._session_provider = lambda: session

    handler._dispatch_external_review_inline(
        {"type": "external_handoff.review.list", "session_id": session.conversation_id, "request_id": rpc_id},
        bridge,
    )
    pending = next(event for event in events if event["type"] == "external_handoff.review.pending")
    assert pending == {"type": "external_handoff.review.pending", "session_id": session.conversation_id,
                       "request_id": rpc_id, "items": [{"commit": commit, "title": "Candidate"}]}
    assert internal_id not in repr(pending)

    events.clear()
    handler._dispatch_external_review_inline(
        {"type": "external_handoff.review.dismiss", "session_id": session.conversation_id,
         "request_id": rpc_id, "commit": commit}, bridge,
    )
    result = next(event for event in events if event["type"] == "external_handoff.review.result")
    assert result["request_id"] == rpc_id and result["status"] == "ok"
    assert store.list_pending(session.conversation_id) == ()


def test_external_review_defer_is_bound_to_current_confirm_and_never_grants_y(tmp_path):
    import threading
    from server import WsBridge

    session_id = "same-session"
    confirm_id = "00000000-0000-4000-8000-000000000021"
    bridge = WsBridge(emit=lambda _event: None, paths=None)
    bridge._pending_confirm_id = confirm_id
    bridge._external_handoff_review_confirmation = (session_id, confirm_id)

    assert bridge.defer_external_handoff_review(session_id, confirm_id)
    assert bridge._confirm_queue.get_nowait() == (confirm_id, "defer")
    assert not bridge.defer_external_handoff_review(session_id, "00000000-0000-4000-8000-000000000022")



def test_resume_uses_trusted_stable_root_not_distinct_sandbox(monkeypatch, tmp_path):
    import asyncio
    import server
    from server import WsBridge
    from session import Session, SessionMeta
    from self_evolution_external_review_store import ExternalHandoffReviewStore

    stable = tmp_path / "installed-stable"
    sandbox = tmp_path / "registered-sandbox"
    stable.mkdir()
    sandbox.mkdir()
    monkeypatch.setattr(server, "_AGENT_CORE", stable / "agent-core")
    monkeypatch.setattr(server, "TURN_LOCK", asyncio.Lock())
    session = Session("resume-session", tmp_path, "", SessionMeta(), [], None)
    store = ExternalHandoffReviewStore(tmp_path / "reviews.sqlite3")
    commit = "c" * 40
    internal_id = "00000000-0000-4000-8000-000000000031"
    rpc_id = "00000000-0000-4000-8000-000000000032"
    store.save_pending(session.conversation_id, internal_id, commit, "Exact candidate")
    store.mark_pending(session.conversation_id, internal_id, commit)

    candidate = types.SimpleNamespace(commit=commit, title="Exact candidate")
    roots = []
    monkeypatch.setitem(sys.modules, "self_evolution_external_handoff", types.SimpleNamespace(
        list_external_candidates=lambda root: roots.append(("list", root)) or (candidate,),
        promote_external_candidate=lambda root, _commit, **_kwargs: (
            roots.append(("promote", root)) or types.SimpleNamespace(
                status="no_change", detail="already present", commit=None,
            )
        ),
    ))
    handler = server.WsSessionHandler.__new__(server.WsSessionHandler)
    handler.paths = types.SimpleNamespace(agent_root=sandbox, data=tmp_path)
    handler._auto_stable_launcher = True
    handler.self_evolution_auto_token = "d" * 64
    handler._external_handoff_review_store = store
    handler._uses_dedicated_evolution_chat = lambda: True
    handler._new_self_evolution_auto = lambda *_args, **_kwargs: types.SimpleNamespace(
        policy=types.SimpleNamespace(test_image="sha256:" + "e" * 64),
    )
    monkeypatch.setattr(server, "session_history_event", lambda _session: {"type": "session.history"})
    session.append_message_durable = lambda _message: None
    events = []
    bridge = WsBridge(emit=events.append, paths=None)
    bridge._session_provider = lambda: session
    repl = types.SimpleNamespace(session=session)

    asyncio.run(handler._dispatch_external_review_resume(
        {"type": "external_handoff.review.resume", "session_id": session.conversation_id,
         "request_id": rpc_id, "commit": commit}, repl, bridge,
    ))

    assert roots == [("list", stable), ("promote", stable)]
    result = next(event for event in events if event["type"] == "external_handoff.review.result")
    assert result["request_id"] == rpc_id and result["status"] == "ok"
    assert [row.commit for row in store.list_pending(session.conversation_id)] == [commit]



def test_external_review_timeout_preserves_pending_row_and_uses_specific_notice(tmp_path):
    import json
    from server import WsBridge
    from session import Session, SessionMeta
    from self_evolution_external_handoff import EXTERNAL_HANDOFF_REVIEW_PREFIX
    from self_evolution_external_review_store import ExternalHandoffReviewStore

    session = Session("timeout-session", tmp_path, "", SessionMeta(), [], None)
    events = []
    bridge = WsBridge(emit=events.append, paths=None, confirm_timeout=0.02)
    bridge._session_provider = lambda: session
    bridge.lifecycle_conversation_id = session.conversation_id
    assert bridge.begin_turn(mode="external_handoff_review")
    commit = "f" * 40
    preview = EXTERNAL_HANDOFF_REVIEW_PREFIX + json.dumps({
        "commit": commit, "title": "Candidate", "check": "isolated_syntax_only",
        "files": [{"path": "agent-core/a.py", "operation": "modified", "diff": "--- a\n+++ b\n"}],
    })
    store = ExternalHandoffReviewStore(tmp_path / "reviews.sqlite3")

    assert not bridge.confirm_external_handoff_review(
        preview, session=session, commit=commit, title="Candidate", store=store,
    )
    rows = store.list_pending(session.conversation_id)
    assert len(rows) == 1 and rows[0].commit == commit
    assert any("外部候选确认超时" in event.get("text", "") and "保留" in event.get("text", "")
               for event in events if event.get("type") == "notice")
    assert not any(event.get("type") == "confirm.request" and event.get("allow_approve_all")
                   for event in events)


def test_ordinary_confirmation_timeout_notice_remains_unchanged(tmp_path):
    from server import WsBridge
    from session import Session, SessionMeta

    session = Session("ordinary-timeout", tmp_path, "", SessionMeta(), [], None)
    events = []
    bridge = WsBridge(emit=events.append, paths=None, confirm_timeout=0.02)
    bridge._session_provider = lambda: session
    bridge.lifecycle_conversation_id = session.conversation_id
    assert bridge.begin_turn(mode="ordinary")
    assert bridge.confirm_with_receipt("ordinary preview", False)[0] == "n"
    assert any(event.get("text") == "确认超时，已跳过" for event in events if event.get("type") == "notice")
