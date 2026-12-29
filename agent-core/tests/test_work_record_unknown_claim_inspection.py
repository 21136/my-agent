"""Focused backend tests for unknown schedule-claim human inspection.

These tests exercise the real work-record sidecar (no model, no live worker and no
user data) at two layers:

* ``WorkRecordStore.record_schedule_claim_inspection`` must persist a durable
  audit entry while retaining the unresolved claim and the ``unknown`` status.
* The WebSocket ``work-record.control`` action ``inspect_unknown_claim`` must
  apply only to a confirmed cross-session project source, persist the same
  audit, and never release the claim or re-dispatch the requirement.

Existing coverage already asserts that a persisted claim blocks a second
reservation (``test_work_record_run_cas.py``) and that the overview surfaces
``claim_recovery_needed`` (``test_workbench_crash_reopen_recovery_harness.py``).
This file adds the missing inspection-persistence and post-inspection retention
assertions instead of repeating those cases.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from paths import AgentPaths  # noqa: E402
from project_switch import record_project_session  # noqa: E402
from server import WsBridge, WsSessionHandler  # noqa: E402
from session import Session, SessionMeta  # noqa: E402
from work_records import WorkRecordConflict, WorkRecordStore  # noqa: E402
from record_flow.work_records_schedule_preview import build_schedule_preview  # noqa: E402

_PROJECT_ID = "project-claim-review"
_SIDECAR = "work-records.v1.json"
_REQUIREMENT_TEXT = "synthetic scheduled requirement"
_EVIDENCE = "人工核查：仅核对本地日志与进程清单；未发现存活 worker，停止证据不足。"


def _session(paths: AgentPaths, conversation_id: str, *, project_id: str = "") -> Session:
    session_dir = paths.data / "sessions" / conversation_id
    session_dir.mkdir(parents=True, exist_ok=True)
    return Session(
        conversation_id, session_dir, "",
        SessionMeta(project_id=project_id), [], paths,
    )


def _project_store(tmp_path: Path) -> tuple[Session, WorkRecordStore]:
    paths = AgentPaths(tmp_path, tmp_path / "workspace", tmp_path / "data", tmp_path / "evolve")
    session = _session(paths, "20261204-claim-store", project_id=_PROJECT_ID)
    return session, WorkRecordStore(session)


def _mark_claim_unknown(
    store: WorkRecordStore, item_id: str, requirement_id: str,
    *, owner_id: str = "crashed-owner", reservation_id: str = "reservation-crashed",
    parent_run_id: str = "parent-crashed",
) -> dict:
    """Drive the real crash path: claimed -> in_progress -> unknown + unknown claim."""
    store.claim_scheduled_requirement(
        _PROJECT_ID, item_id, requirement_id,
        expected_revision=store.with_locked_data(lambda data: data["revision"]),
        owner_id=owner_id, reservation_id=reservation_id, parent_run_id=parent_run_id,
    )
    store.begin_claimed_schedule_run(
        _PROJECT_ID, item_id, requirement_id, run_id="worker-crashed",
        owner_id=owner_id, reservation_id=reservation_id, parent_run_id=parent_run_id,
        expected_requirement_text=_REQUIREMENT_TEXT,
    )
    assert store.mark_interrupted_runs_unknown(
        event_id_prefix="synthetic-restart", current_owner_id="different-sidecar-process",
    ) == 1
    return store.mark_schedule_claim_unknown(
        item_id, requirement_id, owner_id=owner_id,
        reservation_id=reservation_id, parent_run_id=parent_run_id,
    )


def _unknown_claim_fixture(tmp_path: Path) -> tuple[Session, WorkRecordStore, str, str, dict]:
    session, store = _project_store(tmp_path)
    item = store.create_item(
        title="synthetic uncertain execution",
        scope={"kind": "project", "project_id": _PROJECT_ID},
    )
    requirement = store.add_requirement(
        item["item_id"], _REQUIREMENT_TEXT, event_id="synthetic-requirement",
    )
    claim = _mark_claim_unknown(store, item["item_id"], requirement["requirement_id"])
    return session, store, item["item_id"], requirement["requirement_id"], claim


def _requirement(store: WorkRecordStore, item_id: str) -> dict:
    item = store.get_item(item_id)
    assert item is not None
    return item["requirements"][0]


def test_inspection_audit_is_durably_persisted_and_keeps_unknown_claim(tmp_path):
    session, store, item_id, requirement_id, claim = _unknown_claim_fixture(tmp_path)
    revision = store.with_locked_data(lambda data: data["revision"])
    event_id = "inspection-durable-event"

    payload = store.record_schedule_claim_inspection(
        item_id, requirement_id, evidence=_EVIDENCE,
        event_id=event_id, idempotency_key=event_id,
    )

    assert payload == {
        "requirement_id": requirement_id,
        "evidence": _EVIDENCE,
        "claim_state": "unknown",
        "disposition": "unresolved_claim_retained",
        "worker_stop_proven": False,
        "claim_released": False,
    }
    # A brand-new store instance has no process cache: this read proves the
    # audit and the retained claim were published to the sidecar file.
    reopened = WorkRecordStore(session)
    item = reopened.get_item(item_id)
    assert item is not None
    requirement = item["requirements"][0]
    assert requirement["status"] == "unknown"
    assert requirement["text"] == _REQUIREMENT_TEXT
    assert item["runs"] == []
    assert requirement["schedule_claim"] == claim
    assert requirement["schedule_claim"]["state"] == "unknown"
    event = item["history"][-1]
    assert event["event_id"] == event_id
    assert event["kind"] == "schedule_claim_inspected"
    assert event["payload"] == payload
    assert reopened.with_locked_data(lambda data: data["revision"]) == revision + 1

    raw = (session.session_dir / _SIDECAR).read_text(encoding="utf-8")
    assert raw.count(_EVIDENCE) == 1
    assert '"claim_released":false' in raw
    assert '"worker_stop_proven":false' in raw


def test_inspection_replay_is_idempotent_and_key_or_event_reuse_is_rejected(tmp_path):
    _, store, item_id, requirement_id, _claim = _unknown_claim_fixture(tmp_path)
    event_id = "inspection-idempotent-event"
    first = store.record_schedule_claim_inspection(
        item_id, requirement_id, evidence=_EVIDENCE,
        event_id=event_id, idempotency_key=event_id,
    )
    revision = store.with_locked_data(lambda data: data["revision"])

    replay = store.record_schedule_claim_inspection(
        item_id, requirement_id, evidence=_EVIDENCE,
        event_id=event_id, idempotency_key=event_id,
    )

    assert replay == first
    assert store.with_locked_data(lambda data: data["revision"]) == revision
    history = store.get_item(item_id)["history"]
    assert sum(1 for event in history if event["kind"] == "schedule_claim_inspected") == 1

    with pytest.raises(WorkRecordConflict, match="idempotency key reused"):
        store.record_schedule_claim_inspection(
            item_id, requirement_id, evidence="不同的人工核查记录",
            event_id=event_id, idempotency_key=event_id,
        )
    with pytest.raises(WorkRecordConflict, match="event_id is already bound"):
        store.record_schedule_claim_inspection(
            item_id, requirement_id, evidence=_EVIDENCE,
            event_id=event_id, idempotency_key="inspection-new-key",
        )
    assert store.with_locked_data(lambda data: data["revision"]) == revision
    assert sum(1 for event in store.get_item(item_id)["history"]
               if event["kind"] == "schedule_claim_inspected") == 1


def test_inspection_requires_unknown_status_and_unknown_persisted_claim(tmp_path):
    _, store = _project_store(tmp_path)

    unclaimed = store.create_item(
        title="synthetic unclaimed", scope={"kind": "project", "project_id": _PROJECT_ID},
    )
    unclaimed_requirement = store.add_requirement(
        unclaimed["item_id"], _REQUIREMENT_TEXT, event_id="unclaimed-requirement",
    )
    with pytest.raises(WorkRecordConflict, match="only an unknown persisted claim"):
        store.record_schedule_claim_inspection(
            unclaimed["item_id"], unclaimed_requirement["requirement_id"],
            evidence=_EVIDENCE, event_id="unclaimed-inspection",
            idempotency_key="unclaimed-inspection",
        )

    claimed = store.create_item(
        title="synthetic claimed", scope={"kind": "project", "project_id": _PROJECT_ID},
    )
    claimed_requirement = store.add_requirement(
        claimed["item_id"], _REQUIREMENT_TEXT, event_id="claimed-requirement",
    )
    store.claim_scheduled_requirement(
        _PROJECT_ID, claimed["item_id"], claimed_requirement["requirement_id"],
        expected_revision=store.with_locked_data(lambda data: data["revision"]),
        owner_id="claimed-owner", reservation_id="claimed-reservation",
        parent_run_id="claimed-parent",
    )
    store.begin_claimed_schedule_run(
        _PROJECT_ID, claimed["item_id"], claimed_requirement["requirement_id"],
        run_id="claimed-worker", owner_id="claimed-owner",
        reservation_id="claimed-reservation", parent_run_id="claimed-parent",
        expected_requirement_text=_REQUIREMENT_TEXT,
    )
    store.mark_interrupted_runs_unknown(
        event_id_prefix="claimed-restart", current_owner_id="different-sidecar-process",
    )
    with pytest.raises(WorkRecordConflict, match="only an unknown persisted claim"):
        store.record_schedule_claim_inspection(
            claimed["item_id"], claimed_requirement["requirement_id"],
            evidence=_EVIDENCE, event_id="claimed-inspection",
            idempotency_key="claimed-inspection",
        )

    pending = store.create_item(
        title="synthetic pending claim", scope={"kind": "project", "project_id": _PROJECT_ID},
    )
    pending_requirement = store.add_requirement(
        pending["item_id"], _REQUIREMENT_TEXT, event_id="pending-requirement",
    )
    store.claim_scheduled_requirement(
        _PROJECT_ID, pending["item_id"], pending_requirement["requirement_id"],
        expected_revision=store.with_locked_data(lambda data: data["revision"]),
        owner_id="pending-owner", reservation_id="pending-reservation",
        parent_run_id="pending-parent",
    )
    store.mark_schedule_claim_unknown(
        pending["item_id"], pending_requirement["requirement_id"],
        owner_id="pending-owner", reservation_id="pending-reservation",
        parent_run_id="pending-parent",
    )
    # The requirement itself is still pending, so an uncertain claim alone must
    # not be enough to record an inspection.
    assert _requirement(store, pending["item_id"])["status"] == "pending"
    with pytest.raises(WorkRecordConflict, match="only an unknown persisted claim"):
        store.record_schedule_claim_inspection(
            pending["item_id"], pending_requirement["requirement_id"],
            evidence=_EVIDENCE, event_id="pending-inspection",
            idempotency_key="pending-inspection",
        )


def test_inspection_requires_bounded_nonempty_evidence(tmp_path):
    _, store, item_id, requirement_id, _claim = _unknown_claim_fixture(tmp_path)
    revision = store.with_locked_data(lambda data: data["revision"])

    for evidence in ("", "   ", "x" * 4001):
        with pytest.raises(ValueError):
            store.record_schedule_claim_inspection(
                item_id, requirement_id, evidence=evidence,
                event_id="invalid-evidence", idempotency_key="invalid-evidence",
            )

    assert store.with_locked_data(lambda data: data["revision"]) == revision
    assert not any(event["kind"] == "schedule_claim_inspected"
                   for event in store.get_item(item_id)["history"])


def test_inspection_rejects_stale_snapshot_without_writing(tmp_path):
    _, store, item_id, requirement_id, _claim = _unknown_claim_fixture(tmp_path)
    stale = store.with_locked_data(lambda data: data)
    store.create_item(title="synthetic concurrent item", scope={"kind": "independent"})
    revision = store.with_locked_data(lambda data: data["revision"])

    with pytest.raises(WorkRecordConflict, match="snapshot changed"):
        store.record_schedule_claim_inspection(
            item_id, requirement_id, evidence=_EVIDENCE,
            event_id="stale-inspection", idempotency_key="stale-inspection",
            expected_snapshot=stale,
        )

    assert store.with_locked_data(lambda data: data["revision"]) == revision
    assert not any(event["kind"] == "schedule_claim_inspected"
                   for event in store.get_item(item_id)["history"])


def test_recorded_inspection_never_releases_claim_or_allows_redispatch(tmp_path):
    session, store, item_id, requirement_id, claim = _unknown_claim_fixture(tmp_path)
    store.record_schedule_claim_inspection(
        item_id, requirement_id, evidence=_EVIDENCE,
        event_id="retained-claim-inspection", idempotency_key="retained-claim-inspection",
    )
    revision = store.with_locked_data(lambda data: data["revision"])
    reopened = WorkRecordStore(session)
    requirement = _requirement(reopened, item_id)
    assert requirement["status"] == "unknown"
    assert requirement["schedule_claim"] == claim

    with pytest.raises(WorkRecordConflict, match="persistent claim"):
        reopened.claim_scheduled_requirement(
            _PROJECT_ID, item_id, requirement_id,
            expected_revision=reopened.with_locked_data(lambda data: data["revision"]),
            owner_id="replacement-owner", reservation_id="replacement-reservation",
            parent_run_id="replacement-parent",
        )
    with pytest.raises(WorkRecordConflict, match="no longer safely startable"):
        reopened.begin_claimed_schedule_run(
            _PROJECT_ID, item_id, requirement_id, run_id="worker-retry",
            owner_id="crashed-owner", reservation_id="reservation-crashed",
            parent_run_id="parent-crashed", expected_requirement_text=_REQUIREMENT_TEXT,
        )
    with pytest.raises(WorkRecordConflict, match="persistent schedule claim must be inspected"):
        reopened.begin_requirement_run(
            item_id, requirement_id, run_id="worker-plain", expected_current_run_id=None,
        )
    assert reopened.mark_schedule_claim_unknown(
        item_id, requirement_id, owner_id="crashed-owner",
        reservation_id="reservation-crashed", parent_run_id="parent-crashed",
    ) == claim
    assert reopened.with_locked_data(lambda data: data["revision"]) == revision

    # Persisted eligibility projection: the unknown row is never offered as a
    # candidate, so a later read-only schedule pick cannot retry it.
    item = reopened.get_item(item_id)
    preview = build_schedule_preview([{
        "kind": "project", "id": _PROJECT_ID, "omitted_item_count": 0,
        "items": [{
            "item_id": item_id, "priority": item.get("priority", 3),
            "requirements": [{
                "requirement_id": requirement.get("requirement_id"),
                "text": requirement.get("text"),
                "status": requirement.get("status"),
                "depends_on": requirement.get("depends_on", []),
                "schedule_claim": {"state": requirement["schedule_claim"]["state"]},
            }],
            "omitted_requirement_count": 0,
        }],
    }])
    assert preview["candidates"] == []


# ---------------------------------------------------------------------------
# WebSocket control path: inspect_unknown_claim on a mapped project source.
# ---------------------------------------------------------------------------


class _ForbiddenWorkerHost:
    def __getattr__(self, name: str):
        raise AssertionError(f"claim inspection must not touch the worker host: {name}")


def _remote_claim_fixture(
    tmp_path: Path, *, claim_unknown: bool = True,
) -> tuple[AgentPaths, Session, Session, WorkRecordStore, str, str]:
    paths = AgentPaths(tmp_path, tmp_path / "workspace", tmp_path / "data", tmp_path / "evolve")
    paths.workspace.mkdir(parents=True, exist_ok=True)
    paths.evolve.mkdir(parents=True, exist_ok=True)
    project_root = paths.workspace / _PROJECT_ID
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "PROJECT.md").write_text("# synthetic project\n", encoding="utf-8")

    parent = _session(paths, "20261204-aaaaaaaa")
    parent.save()
    source = _session(paths, "20261204-bbbbbbbb", project_id=_PROJECT_ID)
    source.save()
    record_project_session(paths, _PROJECT_ID, source.conversation_id)

    store = WorkRecordStore(source)
    item = store.create_item(
        title="synthetic remote claim",
        scope={"kind": "project", "project_id": _PROJECT_ID},
    )
    requirement = store.add_requirement(
        item["item_id"], _REQUIREMENT_TEXT, event_id="remote-claim-requirement",
    )
    store.claim_scheduled_requirement(
        _PROJECT_ID, item["item_id"], requirement["requirement_id"],
        expected_revision=store.with_locked_data(lambda data: data["revision"]),
        owner_id="crashed-owner", reservation_id="reservation-crashed",
        parent_run_id="parent-crashed",
    )
    store.begin_claimed_schedule_run(
        _PROJECT_ID, item["item_id"], requirement["requirement_id"],
        run_id="worker-crashed", owner_id="crashed-owner",
        reservation_id="reservation-crashed", parent_run_id="parent-crashed",
        expected_requirement_text=_REQUIREMENT_TEXT,
    )
    store.mark_interrupted_runs_unknown(
        event_id_prefix="synthetic-restart", current_owner_id="different-sidecar-process",
    )
    if claim_unknown:
        store.mark_schedule_claim_unknown(
            item["item_id"], requirement["requirement_id"], owner_id="crashed-owner",
            reservation_id="reservation-crashed", parent_run_id="parent-crashed",
        )
    return paths, parent, source, store, item["item_id"], requirement["requirement_id"]


def _remote_request(
    parent: Session, source_store: WorkRecordStore, item_id: str, requirement_id: str,
    *, action: str = "inspect_unknown_claim", evidence: str = _EVIDENCE,
    expected_status: str = "unknown", **extra,
) -> dict:
    request_id = str(uuid.uuid4())
    request = {
        "type": "work-record.control", "session_id": parent.conversation_id,
        "request_id": request_id, "item_id": item_id,
        "requirement_id": requirement_id, "project_id": _PROJECT_ID,
        "action": action, "expected_status": expected_status,
        "expected_revision": 0,
        "expected_source_revision": source_store.with_locked_data(lambda data: data["revision"]),
        "event_id": str(uuid.uuid4()), "idempotency_key": request_id,
    }
    if action == "inspect_unknown_claim":
        request["inspection_evidence"] = evidence
    request.update(extra)
    return request


def _control_done(events: list[dict], request: dict) -> dict:
    return next(
        event for event in reversed(events)
        if event.get("type") == "work-record.control.done"
        and event.get("request_id") == request["request_id"]
    )


def test_ws_inspect_unknown_claim_persists_audit_and_keeps_remote_claim(tmp_path):
    async def run() -> None:
        paths, parent, source, source_store, item_id, requirement_id = _remote_claim_fixture(tmp_path)
        revision = source_store.with_locked_data(lambda data: data["revision"])
        claim = _requirement(source_store, item_id)["schedule_claim"]

        events: list[dict] = []
        previews: list[str] = []
        bridge = WsBridge(emit=events.append, paths=paths)

        def confirm(preview: str, _allow_approve_all: bool) -> tuple[str, str]:
            previews.append(preview)
            return "y", "synthetic-receipt"

        bridge.confirm_with_receipt = confirm
        handler = WsSessionHandler(paths)
        repl = SimpleNamespace(
            session=parent,
            agent=SimpleNamespace(session=parent, project_worker_host=_ForbiddenWorkerHost()),
        )
        request = _remote_request(parent, source_store, item_id, requirement_id)

        await handler._handle_incoming(request, repl, bridge)

        done = _control_done(events, request)
        assert done["status"] == "applied", done
        assert "已记录人工核查" in done["message"]
        assert "unknown claim 保留" in done["message"]
        assert [event["type"] for event in events] == ["work-record.control.done"]
        assert any("不会释放 claim 或重派" in preview for preview in previews)
        control_preview = next(preview for preview in previews if "人工核查记录" in preview)
        assert _EVIDENCE in control_preview
        assert "reservation-crashed" in control_preview

        reopened = WorkRecordStore(source)
        item = reopened.get_item(item_id)
        assert item is not None
        requirement = item["requirements"][0]
        assert requirement["status"] == "unknown"
        assert requirement["schedule_claim"] == claim
        assert requirement["schedule_claim"]["state"] == "unknown"
        event = item["history"][-1]
        assert event["kind"] == "schedule_claim_inspected"
        assert event["payload"]["evidence"] == _EVIDENCE
        assert event["payload"]["claim_released"] is False
        assert event["payload"]["worker_stop_proven"] is False
        assert reopened.with_locked_data(lambda data: data["revision"]) == revision + 1

        raw = (source.session_dir / _SIDECAR).read_text(encoding="utf-8")
        assert raw.count(_EVIDENCE) == 1
        assert '"claim_released":false' in raw

        with pytest.raises(WorkRecordConflict, match="persistent claim"):
            reopened.claim_scheduled_requirement(
                _PROJECT_ID, item_id, requirement_id,
                expected_revision=reopened.with_locked_data(lambda data: data["revision"]),
                owner_id="replacement-owner", reservation_id="replacement-reservation",
                parent_run_id="replacement-parent",
            )

    asyncio.run(run())


def test_ws_inspect_unknown_claim_rejects_claim_that_is_not_unknown(tmp_path):
    async def run() -> None:
        paths, parent, source, source_store, item_id, requirement_id = _remote_claim_fixture(
            tmp_path, claim_unknown=False,
        )
        before = source_store.with_locked_data(lambda data: data)
        events: list[dict] = []
        bridge = WsBridge(emit=events.append, paths=paths)
        bridge.confirm_with_receipt = lambda _preview, _allow: ("y", "synthetic-receipt")
        handler = WsSessionHandler(paths)
        repl = SimpleNamespace(
            session=parent,
            agent=SimpleNamespace(session=parent, project_worker_host=_ForbiddenWorkerHost()),
        )
        request = _remote_request(parent, source_store, item_id, requirement_id)

        await handler._handle_incoming(request, repl, bridge)

        done = _control_done(events, request)
        assert done["status"] == "rejected"
        assert "事项记录版本或状态已变化" in done["message"]
        after = WorkRecordStore(source).with_locked_data(lambda data: data)
        assert after == before
        assert not any(event["kind"] == "schedule_claim_inspected"
                       for event in WorkRecordStore(source).get_item(item_id)["history"])

    asyncio.run(run())


def test_ws_inspect_unknown_claim_requires_explicit_confirmation(tmp_path):
    async def run() -> None:
        paths, parent, source, source_store, item_id, requirement_id = _remote_claim_fixture(tmp_path)
        before = source_store.with_locked_data(lambda data: data)
        events: list[dict] = []
        previews: list[str] = []
        bridge = WsBridge(emit=events.append, paths=paths)

        def confirm(preview: str, _allow_approve_all: bool) -> tuple[str, str]:
            previews.append(preview)
            # Allow the source-read authorization; deny only the control write.
            choice = "y" if preview.startswith("是否授权当前对话读取") else "n"
            return choice, "synthetic-receipt"

        bridge.confirm_with_receipt = confirm
        handler = WsSessionHandler(paths)
        repl = SimpleNamespace(
            session=parent,
            agent=SimpleNamespace(session=parent, project_worker_host=_ForbiddenWorkerHost()),
        )
        request = _remote_request(parent, source_store, item_id, requirement_id)

        await handler._handle_incoming(request, repl, bridge)

        done = _control_done(events, request)
        assert done["status"] == "rejected"
        assert any("人工核查记录" in preview for preview in previews)
        after = WorkRecordStore(source).with_locked_data(lambda data: data)
        assert after == before
        assert not any(event["kind"] == "schedule_claim_inspected"
                       for event in WorkRecordStore(source).get_item(item_id)["history"])

    asyncio.run(run())


def test_ws_inspect_unknown_claim_is_remote_only(tmp_path):
    async def run() -> None:
        paths = AgentPaths(tmp_path, tmp_path / "workspace", tmp_path / "data", tmp_path / "evolve")
        session = _session(paths, "20261204-cccccccc")
        session.save()
        store = WorkRecordStore(session)
        item = store.create_item(title="synthetic local", scope={"kind": "independent"})
        requirement = store.add_requirement(
            item["item_id"], _REQUIREMENT_TEXT, event_id="local-requirement",
        )
        before = store.with_locked_data(lambda data: data)
        events: list[dict] = []
        bridge = WsBridge(emit=events.append, paths=paths)
        bridge.confirm_with_receipt = lambda _preview, _allow: ("y", "synthetic-receipt")
        handler = WsSessionHandler(paths)
        repl = SimpleNamespace(
            session=session,
            agent=SimpleNamespace(session=session, project_worker_host=_ForbiddenWorkerHost()),
        )
        request_id = str(uuid.uuid4())
        request = {
            "type": "work-record.control", "session_id": session.conversation_id,
            "request_id": request_id, "item_id": item["item_id"],
            "requirement_id": requirement["requirement_id"],
            "action": "inspect_unknown_claim", "expected_status": "unknown",
            "expected_revision": store.with_locked_data(lambda data: data["revision"]),
            "inspection_evidence": _EVIDENCE,
            "event_id": str(uuid.uuid4()), "idempotency_key": request_id,
        }

        await handler._handle_incoming(request, repl, bridge)

        done = _control_done(events, request)
        assert done["status"] == "rejected"
        assert "请求无效" in done["message"]
        assert WorkRecordStore(session).with_locked_data(lambda data: data) == before

    asyncio.run(run())
