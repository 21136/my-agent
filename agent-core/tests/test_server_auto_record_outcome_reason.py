from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


def test_settled_lifecycle_without_frozen_candidate_is_not_a_quiet_skip():
    final_snapshot = SimpleNamespace(state="settled", ok=True, finish_reason="completed", run_id="run")
    assert server._auto_record_fallback_reason(
        dispatch_status="completed", terminal_snapshot=final_snapshot, request_id_valid=True,
    ) == "unknown"


def test_verified_attachment_policy_exclusion_is_not_reported_as_missing_terminal():
    snapshot = SimpleNamespace(state="settled", ok=True, finish_reason="completed", run_id="run")
    assert server._auto_record_fallback_reason(dispatch_status="attachment_excluded", terminal_snapshot=snapshot, request_id_valid=True) == "attachment_excluded"


def test_dispatch_early_return_cannot_be_inferred_as_normal_skip_from_user_text():
    snapshot = SimpleNamespace(state="idle", ok=None, finish_reason=None, run_id=None)
    assert server._auto_record_fallback_reason(dispatch_status="early_return", terminal_snapshot=snapshot, request_id_valid=True) == "unknown"


def test_dispatch_exception_is_uncertain_not_missing_terminal():
    snapshot = SimpleNamespace(state="settled", ok=False, finish_reason="error", run_id="run")
    assert server._auto_record_fallback_reason(dispatch_status="exception", terminal_snapshot=snapshot, request_id_valid=True) == "uncertain"


def test_completed_turn_without_valid_request_id_is_not_silently_skipped():
    snapshot = SimpleNamespace(state="settled", ok=True, finish_reason="completed", run_id="run")
    assert server._auto_record_fallback_reason(dispatch_status="completed", terminal_snapshot=snapshot, request_id_valid=False) == "no_terminal"


def test_new_run_without_successful_terminal_is_not_silently_skipped():
    snapshot = SimpleNamespace(state="settled", ok=False, finish_reason="error", run_id="run")
    assert server._auto_record_fallback_reason(dispatch_status="completed", terminal_snapshot=None, request_id_valid=True) == "no_terminal"


def test_legacy_not_authorized_outcome_is_preserved_with_safe_reason(tmp_path):
    from paths import AgentPaths
    from session import Session, SessionMeta
    root=tmp_path; paths=AgentPaths(root,root/"workspace",root/"data",root/"evolve")
    directory=paths.data/"sessions"/"synthetic"; directory.mkdir(parents=True)
    session=Session("synthetic",directory,"",SessionMeta(),[],paths)
    events=[]; bridge=server.WsBridge(emit=events.append,paths=paths)
    bridge._session_provider=lambda:session
    identity=server._AutoRecognitionResultIdentity(session,"request")
    server._emit_auto_recognition_result(bridge,identity,"not_authorized")
    result=next(e for e in events if e.get("type")=="work-record.auto-recognition.result")
    notice=next(e for e in events if e.get("type")=="work-record.post-turn.result")
    assert notice["outcome"]=="not_recorded"
    assert "".join(map(chr, (0x6388,0x6743,0x672a,0x901a,0x8fc7))) in notice["message"]
    assert "".join(map(chr, (0x5de5,0x4f5c,0x8bb0,0x5f55,0x672a,0x5199,0x5165))) in notice["message"]
    assert "".join(map(chr, (0x672a,0x8c03,0x7528,0x5206,0x7c7b,0x670d,0x52a1))) not in notice["message"]
    assert result["status"]=="not_authorized"
