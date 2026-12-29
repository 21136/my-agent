from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Event

import pytest

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from multi_project_work_record_authorization import authorize_project_record_sources
from multi_project_work_record_bindings import AuthorizedProjectRecordSource
from multi_project_work_records_overview_api import (
    _MAX_PREVIEW_BLOCKED,
    _MAX_PREVIEW_CANDIDATES,
    _schedule_requirement_projection,
    query_authorized_project_records_overview,
)
from paths import AgentPaths
from project_switch import record_project_session
from session import Session, SessionMeta, create_new
from work_records import WorkRecordStore
from record_flow.work_records_schedule_preview import build_schedule_preview, pick_schedule_batch


def _fixture(root: Path):
    paths = AgentPaths(root, root / "workspace", root / "data", root / "evolve")
    paths.workspace.mkdir(parents=True, exist_ok=True)
    paths.evolve.mkdir(parents=True, exist_ok=True)
    (paths.evolve / "_index.core.toml").write_text("", encoding="utf-8")
    parent = create_new(paths, conversation_id="20261107-11111111")
    projects = []
    for index, project_id in enumerate(("project-alpha", "project-beta"), start=2):
        (paths.workspace / project_id).mkdir(parents=True)
        (paths.workspace / project_id / "PROJECT.md").write_text(f"# {project_id}\n", encoding="utf-8")
        source = Session(
            f"20261107-{index:08x}", paths.data / "sessions" / f"20261107-{index:08x}", "synthetic",
            SessionMeta(project_id=project_id), [], paths,
        )
        source.session_dir.mkdir(parents=True)
        source.save()
        record_project_session(paths, project_id, source.conversation_id)
        store = WorkRecordStore(source)
        item = store.create_item(title=f"item {project_id}", scope={"kind": "project", "project_id": project_id})
        requirement = store.add_requirement(item["item_id"], f"change {project_id}", event_id=f"req-{project_id}")
        store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                    run_id=f"run-{project_id}", expected_current_run_id=None)
        store.record_result_if_current_run(
            item["item_id"], requirement["requirement_id"], run_id=f"run-{project_id}",
            result_id=f"result-{project_id}", status="unknown", summary="host result not verified",
            verification={"status": "not_verified"},
        )
        projects.append((project_id, source, item, requirement))
    return parent, projects


def test_structured_multi_project_overview_requires_host_receipts_and_filters_exact_scope(tmp_path):
    parent, projects = _fixture(tmp_path)
    confirmations = []
    sources = authorize_project_record_sources(
        parent, [row[0] for row in projects],
        confirm_fn=lambda preview, allow_all: confirmations.append((preview, allow_all)) or "y",
        cancel_event=Event(),
    )
    source_snapshots_before = {
        project_id: sources[project_id].store.snapshot() for project_id, *_rest in projects
    }
    result = query_authorized_project_records_overview(
        parent, [row[0] for row in projects], sources, cancel_event=Event(),
    )
    assert result["state"] == "visible"
    assert [group["id"] for group in result["groups"]] == ["project-alpha", "project-beta"]
    assert result["visibility_counts"]["visible_items"] == 2
    assert result["unread_status"] == "unknown"
    assert "project-alpha" in confirmations[0][0] and confirmations[0][1] is False
    assert {
        project_id: sources[project_id].store.snapshot() for project_id, *_rest in projects
    } == source_snapshots_before
    for group, (project_id, source, _item, requirement) in zip(result["groups"], projects):
        assert group["source_session_id"] == source.conversation_id
        assert group["source_revision"] > 0
        assert group["items"][0]["requirements"][0]["requirement_id"] == requirement["requirement_id"]
        assert group["items"][0]["current_results"][0]["read_status"] == "unknown"
        assert group["items"][0]["requirements"][0]["text"] == f"change {project_id}"


def test_schedule_preview_respects_cross_item_dependencies_from_source(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, _item, _requirement = projects[0]
    store = WorkRecordStore(source_session)
    scope = {"kind": "project", "project_id": project_id}
    prerequisite = store.create_item(title="prerequisite", scope=scope)
    target = store.create_item(title="target", scope=scope)
    prereq = store.add_requirement(prerequisite["item_id"], "finish prerequisite", event_id="prereq")
    dependent = store.add_requirement(target["item_id"], "change target", event_id="dependent")
    store.set_requirement_control(target["item_id"], dependent["requirement_id"],
        action="set_dependencies", expected_status="pending", event_id="deps", idempotency_key="deps",
        depends_on_refs=[{"item_id": prerequisite["item_id"], "requirement_id": prereq["requirement_id"]}])
    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())
    preview = result["schedule_preview"]
    assert dependent["requirement_id"] not in [row["requirement_id"] for row in preview["candidates"]]
    blocked = next(row for row in preview["blocked"] if row["requirement_id"] == dependent["requirement_id"])
    assert any("跨事项依赖" in reason for reason in blocked["reasons"])


def test_authorized_requirement_history_pages_are_bounded_and_revision_bound(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, item, requirement = projects[0]
    store = WorkRecordStore(source_session)
    current_run = f"run-{project_id}"
    for index in range(12):
        next_run = f"history-run-{index:02d}"
        store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                    run_id=next_run, expected_current_run_id=current_run)
        store.record_result_if_current_run(
            item["item_id"], requirement["requirement_id"], run_id=next_run,
            result_id=f"history-result-{index:02d}", status="unknown", summary=f"synthetic {index}",
            verification={"status": "not_verified"},
        )
        current_run = next_run

    def query(cursor=None):
        sources = authorize_project_record_sources(
            parent, [project_id], confirm_fn=lambda _preview, _all: "y", cancel_event=Event(),
        )
        return query_authorized_project_records_overview(
            parent, [project_id], sources, cancel_event=Event(), history_project_id=project_id,
            history_item_id=item["item_id"], history_requirement_id=requirement["requirement_id"],
            history_cursor=cursor, history_page_size=5,
        )

    first = query()
    assert first["state"] == "visible"
    assert len(first["history"]) == 5
    assert first["history_page"]["has_more"] is True
    second = query(first["history_page"]["next_cursor"])
    assert len(second["history"]) == 5
    assert set(row["result_id"] for row in first["history"]).isdisjoint(
        row["result_id"] for row in second["history"])
    assert second["source"]["revision"] == first["source"]["revision"]
    third = query(second["history_page"]["next_cursor"])
    assert len(third["history"]) == 3
    assert third["history_page"]["has_more"] is False
    all_results = [row["result_id"] for page in (first, second, third) for row in page["history"]]
    assert len(all_results) == 13
    assert len(set(all_results)) == 13

    # Cursor contents are visible, but changing its offset beyond the source
    # history must fail closed instead of returning a misleading empty page.
    import base64
    import json
    cursor_payload = json.loads(base64.urlsafe_b64decode(
        second["history_page"]["next_cursor"] + "=" * (-len(second["history_page"]["next_cursor"]) % 4)))
    cursor_payload["offset"] = 10_000
    tampered = base64.urlsafe_b64encode(json.dumps(
        cursor_payload, sort_keys=True, separators=(",", ":")).encode()).decode().rstrip("=")
    rejected = query(tampered)
    assert rejected["state"] == "error"
    assert rejected.get("history", []) == []

    store.create_item(title="revision changes invalidate history cursor",
                      scope={"kind": "project", "project_id": project_id})
    stale = query(second["history_page"]["next_cursor"])
    assert stale["state"] == "error"
    assert stale.get("history", []) == []


def test_websocket_selected_project_history_paging_requires_confirmation_and_forwards_cursor(tmp_path):
    import asyncio
    import uuid
    from types import SimpleNamespace
    from server import WsBridge, WsSessionHandler

    parent, projects = _fixture(tmp_path)
    project_id, source_session, item, requirement = projects[0]
    store = WorkRecordStore(source_session)
    current_run = f"run-{project_id}"
    for index in range(7):
        run_id = f"ws-history-{index}"
        store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                   run_id=run_id, expected_current_run_id=current_run)
        store.record_result_if_current_run(item["item_id"], requirement["requirement_id"],
            run_id=run_id, result_id=f"ws-result-{index}", status="unknown", summary=f"fixture {index}",
            verification={"status": "not_verified"})
        current_run = run_id

    async def exercise():
        events = []
        confirmations = []
        bridge = WsBridge(emit=events.append, paths=parent.paths)
        bridge.confirm_with_receipt = lambda preview, allow_all: (
            confirmations.append((preview, allow_all)) or ("y", "synthetic-receipt"))
        handler = WsSessionHandler(parent.paths)
        repl = SimpleNamespace(session=parent, agent=SimpleNamespace(session=parent))

        async def ask(cursor=None):
            request = {"type": "work-records.overview.query", "session_id": parent.conversation_id,
                "request_id": str(uuid.uuid4()), "project_ids": [project_id],
                "history_project_id": project_id, "history_item_id": item["item_id"],
                "history_requirement_id": requirement["requirement_id"], "history_page_size": 3}
            if cursor is not None:
                request["history_cursor"] = cursor
            await handler._handle_incoming(request, repl, bridge)
            return next(event for event in reversed(events)
                        if event.get("request_id") == request["request_id"])

        first = await ask()
        second = await ask(first["history_page"]["next_cursor"])
        third = await ask(second["history_page"]["next_cursor"])
        assert len(first["history"]) == 3
        assert len(second["history"]) == 3
        assert len(third["history"]) == 2
        assert len({row["result_id"] for result in (first, second, third)
                    for row in result["history"]}) == 8
        assert len(confirmations) == 3
        assert all(allow_all is False for _preview, allow_all in confirmations)

    asyncio.run(exercise())


def test_structured_multi_project_overview_rejects_forged_or_partial_source_receipts(tmp_path):
    parent, projects = _fixture(tmp_path)
    sources = authorize_project_record_sources(
        parent, [row[0] for row in projects], confirm_fn=lambda _preview, _all: "y", cancel_event=Event(),
    )
    partial = query_authorized_project_records_overview(parent, [row[0] for row in projects],
                                                        {projects[0][0]: sources[projects[0][0]]},
                                                        cancel_event=Event())
    forged_sources = dict(sources)
    trusted = sources[projects[0][0]]
    forged_sources[projects[0][0]] = AuthorizedProjectRecordSource(
        trusted.authorization_id, trusted.conversation_id, trusted.project_id, trusted.store,
    )
    forged = query_authorized_project_records_overview(parent, [row[0] for row in projects],
                                                        forged_sources, cancel_event=Event())
    assert partial["state"] == "error" and partial["groups"] == []
    assert forged["state"] == "error" and forged["groups"] == []


def test_structured_multi_project_overview_discards_on_mapping_change(tmp_path):
    parent, projects = _fixture(tmp_path)
    sources = authorize_project_record_sources(
        parent, [row[0] for row in projects], confirm_fn=lambda _preview, _all: "y", cancel_event=Event(),
    )
    # Rebind one mapping after the receipt was issued; the overview must not merge
    # rows from different project sessions under the same displayed project ID.
    record_project_session(parent.paths, projects[0][0], projects[1][1].conversation_id)
    result = query_authorized_project_records_overview(
        parent, [row[0] for row in projects], sources, cancel_event=Event(),
    )
    assert result["state"] == "error"
    assert result["groups"] == []


def test_selected_projects_history_is_one_merged_revision_bound_page(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_ids = [row[0] for row in projects]

    def query(cursor=None):
        sources = authorize_project_record_sources(
            parent, project_ids, confirm_fn=lambda _preview, _all: "y", cancel_event=Event(),
        )
        return query_authorized_project_records_overview(
            parent, project_ids, sources, cancel_event=Event(), history_scope="selected_projects_history",
            history_cursor=cursor, history_page_size=1,
        )

    before = {project_id: WorkRecordStore(source).with_locked_data(lambda data: data)
              for project_id, source, *_ in projects}
    first = query()
    assert first["state"] == "visible"
    assert first["history_scope"] == "selected_projects_history"
    assert first["history_page"]["scope"] == "selected_projects_history"
    assert len(first["history"]) == 1
    assert first["history_page"]["has_more"]
    assert {row["project_id"] for row in first["history_sources"]} == set(project_ids)
    assert first["history_sources"] == [
        {"project_id": pid, "session_id": source.conversation_id,
         "revision": before[pid]["revision"]}
        for pid, source, *_ in projects
    ]
    second = query(first["history_page"]["next_cursor"])
    assert len(second["history"]) == 1
    assert second["history"][0]["project_id"] != first["history"][0]["project_id"]
    assert second["history_page"]["has_more"] is False
    after = {pid: WorkRecordStore(source).with_locked_data(lambda data: data)
             for pid, source, *_ in projects}
    assert after == before

    # Reuse the original receipts after rebinding. Reauthorization itself must
    # fail closed; the API must also reject a cursor against changed mappings.
    original_sources = authorize_project_record_sources(
        parent, project_ids, confirm_fn=lambda _preview, _all: "y", cancel_event=Event(),
    )
    record_project_session(parent.paths, project_ids[0], projects[1][1].conversation_id)
    stale = query_authorized_project_records_overview(
        parent, project_ids, original_sources, cancel_event=Event(),
        history_scope="selected_projects_history", history_cursor=first["history_page"]["next_cursor"],
        history_page_size=1,
    )
    assert stale["state"] == "error" and stale.get("history", []) == []


def _uncertain_item(store: WorkRecordStore, project_id: str, index: int) -> dict:
    scope = {"kind": "project", "project_id": project_id}
    item = store.create_item(title=f"uncertain {index}", scope=scope)
    requirement = store.add_requirement(item["item_id"], f"uncertain {index}", event_id=f"uncertain-{index}")
    store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                run_id=f"uncertain-run-{index}", expected_current_run_id=None)
    store.record_result_if_current_run(
        item["item_id"], requirement["requirement_id"], run_id=f"uncertain-run-{index}",
        result_id=f"uncertain-result-{index}", status="unknown", summary="synthetic uncertainty",
        verification={"status": "not_verified"},
    )
    return item


def test_truncated_display_still_previews_hidden_high_priority_item_from_full_snapshot(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, _item, _requirement = projects[0]
    store = WorkRecordStore(source_session)
    scope = {"kind": "project", "project_id": project_id}
    # The fixture already has one uncertain item; four more fill the visible
    # five-item page so the pending high-priority item is display-truncated.
    for index in range(4):
        _uncertain_item(store, project_id, index)
    hidden_item = store.create_item(title="hidden high priority", scope=scope)
    store.set_item_priority(hidden_item["item_id"], 5, event_id="hidden-priority", idempotency_key="hidden-priority")
    hidden = store.add_requirement(hidden_item["item_id"], "hidden high priority task", event_id="hidden-priority-task")
    # A ready item in an unselected project must never enter this preview.
    _other_id, other_source, _other_item, _other_requirement = projects[1]
    other_store = WorkRecordStore(other_source)
    other = other_store.create_item(title="unselected ready", scope={"kind": "project", "project_id": _other_id})
    other_store.add_requirement(other["item_id"], "unselected ready task", event_id="unselected-ready")

    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())

    group = next(group for group in result["groups"] if group["id"] == project_id)
    assert group["omitted_item_count"] == 1
    displayed_item_ids = {item["item_id"] for item in group["items"]}
    assert hidden_item["item_id"] not in displayed_item_ids
    preview = result["schedule_preview"]
    assert [row["requirement_id"] for row in preview["candidates"]] == [hidden["requirement_id"]]
    assert preview["candidates"][0]["priority"] == 5
    assert all(row["project_id"] == project_id for row in preview["candidates"])
    assert preview["omissions"] == []
    assert any("仅覆盖本次所选项目" in text for text in preview["limitations"])


def test_truncated_display_resolves_hidden_cross_item_dependency_from_full_snapshot(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, _item, _requirement = projects[0]
    store = WorkRecordStore(source_session)
    scope = {"kind": "project", "project_id": project_id}
    dependency_item = store.create_item(title="dependency item", scope=scope)
    for index in range(5):
        filler = store.add_requirement(dependency_item["item_id"], f"queued filler {index}",
                                       event_id=f"queued-filler-{index}")
        store.set_requirement_control(
            dependency_item["item_id"], filler["requirement_id"], action="queue", expected_status="pending",
            event_id=f"queue-filler-{index}", idempotency_key=f"queue-filler-{index}",
        )
    prerequisite = store.add_requirement(dependency_item["item_id"], "hidden prerequisite", event_id="hidden-prereq")
    dependent = store.add_requirement(dependency_item["item_id"], "hidden dependency target", event_id="hidden-dependent")
    store.set_requirement_control(
        dependency_item["item_id"], dependent["requirement_id"], action="queue", expected_status="pending",
        event_id="queue-dependent", idempotency_key="queue-dependent",
        depends_on_refs=[{"item_id": dependency_item["item_id"], "requirement_id": prerequisite["requirement_id"]}],
    )
    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())

    group = next(group for group in result["groups"] if group["id"] == project_id)
    displayed_item = next(item for item in group["items"] if item["item_id"] == dependency_item["item_id"])
    # Requirement pagination keeps the six queued rows and hides the pending
    # prerequisite, so the display groups no longer contain the dependency.
    assert displayed_item["omitted_requirement_count"] == 1
    displayed_requirement_ids = {row["requirement_id"] for row in displayed_item["requirements"]}
    assert prerequisite["requirement_id"] not in displayed_requirement_ids
    assert dependent["requirement_id"] in displayed_requirement_ids

    preview = result["schedule_preview"]
    assert dependent["requirement_id"] not in [row["requirement_id"] for row in preview["candidates"]]
    blocked = next(row for row in preview["blocked"] if row["requirement_id"] == dependent["requirement_id"])
    assert any("尚未完成" in reason for reason in blocked["reasons"])
    # The full scheduling projection resolves the hidden prerequisite instead of
    # pretending the dependency is outside the authorized preview.
    assert not any("不在已授权预览中" in reason for reason in blocked["reasons"])


def test_hidden_claimed_requirement_never_becomes_a_candidate_or_leaks_claim_identities(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, _item, _requirement = projects[0]
    store = WorkRecordStore(source_session)
    scope = {"kind": "project", "project_id": project_id}
    for index in range(4):
        _uncertain_item(store, project_id, index)
    claimed_item = store.create_item(title="hidden claimed", scope=scope)
    store.set_item_priority(claimed_item["item_id"], 5, event_id="claimed-priority", idempotency_key="claimed-priority")
    claimed = store.add_requirement(claimed_item["item_id"], "hidden claimed task", event_id="claimed-task")
    revision = store.with_locked_data(lambda data: data["revision"])
    store.claim_scheduled_requirement(
        project_id, claimed_item["item_id"], claimed["requirement_id"],
        expected_revision=revision, owner_id="secret-owner-id",
        reservation_id="secret-reservation-id", parent_run_id="secret-parent-run-id",
    )
    revision_after_claim = store.with_locked_data(lambda data: data["revision"])

    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())

    group = next(group for group in result["groups"] if group["id"] == project_id)
    assert claimed_item["item_id"] not in {item["item_id"] for item in group["items"]}
    preview = result["schedule_preview"]
    assert claimed["requirement_id"] not in [row["requirement_id"] for row in preview["candidates"]]
    blocked = next(row for row in preview["blocked"] if row["requirement_id"] == claimed["requirement_id"])
    assert any("claim" in reason for reason in blocked["reasons"])
    serialized = json.dumps({"groups": result["groups"], "schedule_preview": preview}, ensure_ascii=False)
    for secret in ("secret-owner-id", "secret-reservation-id", "secret-parent-run-id"):
        assert secret not in serialized
    # Read-only: the overview must not inspect, release or rewrite the claim.
    assert store.with_locked_data(lambda data: data["revision"]) == revision_after_claim
    read_back = store.with_locked_data(lambda data: [
        requirement for item in data["items"] if item["item_id"] == claimed_item["item_id"]
        for requirement in item["requirements"] if requirement["requirement_id"] == claimed["requirement_id"]
    ])
    assert len(read_back) == 1 and read_back[0]["schedule_claim"]["state"] == "claimed"


def test_schedule_projection_keeps_null_schedule_claim_unclaimed():
    base = {"requirement_id": "requirement-1", "text": "ready task", "status": "pending",
            "depends_on": [], "depends_on_refs": []}
    # Real store rows may carry the field with a JSON null; that must not be
    # mistaken for an unknown persisted claim and block every normal item.
    assert _schedule_requirement_projection({**base, "schedule_claim": None})["schedule_claim"] is None
    assert _schedule_requirement_projection(base)["schedule_claim"] is None
    claimed = _schedule_requirement_projection({
        **base, "schedule_claim": {"state": "claimed", "owner_id": "private-owner",
                                   "reservation_id": "private-reservation"},
    })
    assert claimed["schedule_claim"] == {"state": "claimed"}
    assert "private-owner" not in json.dumps(claimed) and "private-reservation" not in json.dumps(claimed)
    preview = build_schedule_preview([{
        "kind": "project", "id": "project-alpha", "omitted_item_count": 0,
        "items": [{"item_id": "item-1", "priority": 3, "omitted_requirement_count": 0,
                   "requirements": [{**base, "schedule_claim": None}]}],
    }])
    assert [row["requirement_id"] for row in preview["candidates"]] == ["requirement-1"]


def test_schedule_preview_output_is_bounded_and_discloses_candidate_truncation(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, _item, _requirement = projects[0]
    store = WorkRecordStore(source_session)
    scope = {"kind": "project", "project_id": project_id}
    for index in range(_MAX_PREVIEW_CANDIDATES + 3):
        item = store.create_item(title=f"ready {index}", scope=scope)
        store.add_requirement(item["item_id"], f"ready task {index}", event_id=f"ready-{index}")
    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())

    preview = result["schedule_preview"]
    # Large same-project backlogs no longer block the entire selected project:
    # one highest-priority head remains runnable and the rest stay queued.
    assert len(preview["candidates"]) == 1
    assert preview["candidates"][0]["project_id"] == project_id
    assert preview["omissions"] == []
    assert any("每个所选项目的最高优先级候选" in text for text in preview["limitations"])


def test_schedule_preview_blocked_rows_are_bounded_and_disclose_truncation(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, source_session, _item, _requirement = projects[0]
    store = WorkRecordStore(source_session)
    scope = {"kind": "project", "project_id": project_id}
    total = _MAX_PREVIEW_BLOCKED + 7
    for index in range(total):
        item = store.create_item(title=f"oversized {index}", scope=scope)
        store.add_requirement(item["item_id"], "x" * 1300, event_id=f"oversized-{index}")
    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())

    preview = result["schedule_preview"]
    assert preview["candidates"] == []
    assert len(preview["blocked"]) == _MAX_PREVIEW_BLOCKED
    assert any("已截断" in text and "另有 7 行未显示" in text for text in preview["limitations"])


def test_schedule_preview_stays_limited_to_the_selected_projects(tmp_path):
    parent, projects = _fixture(tmp_path)
    for project_id, source_session, _item, _requirement in projects:
        store = WorkRecordStore(source_session)
        item = store.create_item(title=f"ready {project_id}", scope={"kind": "project", "project_id": project_id})
        store.add_requirement(item["item_id"], f"ready task {project_id}", event_id=f"ready-{project_id}")
    selected = projects[0][0]
    sources = authorize_project_record_sources(parent, [selected], confirm_fn=lambda *_: "y", cancel_event=Event())
    result = query_authorized_project_records_overview(parent, [selected], sources, cancel_event=Event())

    assert [group["id"] for group in result["groups"]] == [selected]
    preview = result["schedule_preview"]
    assert preview["candidates"] and all(row["project_id"] == selected for row in preview["candidates"])
    assert all(row["project_id"] == selected for row in preview["blocked"])
    assert any(selected in text and "仅覆盖本次所选项目" in text for text in preview["limitations"])
